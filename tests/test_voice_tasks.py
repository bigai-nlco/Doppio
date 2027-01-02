import asyncio
import json
import os
import tempfile
import time
import unittest
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from benchmark.voice_tasks import CASES, browser_outcome
from benchmark.voice_tasks.host import CATALOG, CODE, check_files
from benchmark.voice_tasks.native import NativeScene
from doppio.core.live.agent import snapshot
from doppio.core.live.intent import classify
from doppio.core.live.outcomes import TurnGoal
from doppio.core.live.selection import select
from doppio.core.live.windows import WindowRoute
from doppio.core.workflows.context import Work
from doppio.core.workflows.objects import workspace_effect
from doppio.domain.actions import Click, FileOperation, Plan, Press
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import ExecutionBlocked, InvalidPlan, PolicyDenied, UnverifiedReaction
from doppio.domain.events import Control, WindowEntry
from doppio.providers.live import LiveModels as DesktopModels
from doppio.providers.sequence import PlanDecoder


class SceneTransport(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.scene = NativeScene(None, Path(directory.name))
        fifo = self.scene.directory / "readbacks"
        os.mkfifo(fifo, 0o600)
        self.scene.reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, self.scene.reader)
        self.writer = os.open(fifo, os.O_WRONLY | os.O_NONBLOCK)
        self.addCleanup(os.close, self.writer)
        self.scene.child = SimpleNamespace(returncode=None)

    async def test_readback_larger_than_pipe(self):
        record = b"x" * 250_000 + b"\n"

        async def write():
            offset = 0
            while offset < len(record):
                try:
                    offset += os.write(self.writer, record[offset : offset + 16384])
                except BlockingIOError:
                    await asyncio.sleep(0.001)

        async with asyncio.timeout(4):
            result, _ = await asyncio.gather(self.scene._readback(), write())
        self.assertEqual(result, record)

    async def test_incomplete_and_extra_readbacks_fail_closed(self):
        os.write(self.writer, b"partial")
        self.scene.child.returncode = 1
        with self.assertRaises(EOFError):
            await self.scene._readback()
        os.write(self.writer, b"{}\n{}\n")
        with self.assertRaises(ValueError):
            await self.scene._readback()

    async def test_input_failure_is_distinct_from_unchanged_scene(self):
        self.scene.scene = {}
        self.scene.exchange = AsyncMock(side_effect=[None, EOFError()])
        await self.scene.apply({"op": "click"})
        with self.assertRaises(EOFError):
            await self.scene.apply({"op": "keys"})
        self.assertEqual(
            self.scene.inputs,
            [
                {"op": "click", "readback": True, "changed": []},
                {"op": "keys", "readback": False},
            ],
        )

    async def test_short_command_does_not_wait_or_resend(self):
        self.scene.writer = self.writer
        with patch("benchmark.voice_tasks.native.os.write", return_value=1) as write:
            with self.assertRaises(OSError):
                await self.scene.exchange({"op": "observe"})
        write.assert_called_once()


class Acceptance(unittest.TestCase):
    def test_case_matrix(self):
        self.assertEqual(
            set(CASES),
            {
                f"{group}{n:02d}"
                for group, k in (("M", 11), ("B", 6), ("A", 4), ("E", 4))
                for n in range(1, k + 1)
            },
        )
        self.assertTrue(all(not k.startswith("A") for k, c in CASES.items() if c.group == "common"))

    def test_download_does_not_pass_on_click_or_wrong_bytes(self):
        self.assertFalse(browser_outcome("M10", dict(downloaded=1, sameImage=False), 1))

    def test_no_implicit_scroll_or_tab(self):
        state = dict(
            path="/reserve", links=1, displacement=200, offscreen=True, visibleAtClick=True, outer=0
        )
        for key in ("B01", "B02"):
            self.assertTrue(browser_outcome(key, state, 0))
            for change in (
                dict(displacement=0),
                dict(visibleAtClick=False),
                dict(outer=6),
                dict(links=2),
            ):
                self.assertFalse(browser_outcome(key, state | change, 0))
        state = dict(tabs=2, newTabs=1, formIntact=True, query=True, original=False)
        self.assertTrue(browser_outcome("B04", state, 0))
        for k in ("tabs", "newTabs", "formIntact", "query"):
            self.assertFalse(browser_outcome("B04", state | {k: 0}, 0))
        self.assertFalse(browser_outcome("B05", dict(tabs=2, searches=1, query=True), 0))
        self.assertFalse(browser_outcome("M11", dict(tabs=0, closed=1), 0))

    def test_launch_retired_keeps_reacquired_link_evidence(self):
        frame = Frame(2, "window", "com.google.Chrome", "new", time.monotonic(), target="e" * 16)
        controls = [dict(role="AXLink", id="c9", label="Reservation")]
        settings = Settings.start(
            Control(
                event="control", mode="start", epoch=1, control=True, continuous=True, apps=["chrome"]
            )
        )
        work = Work(
            Mock(),
            SimpleNamespace(controls=controls, service="other", windows=[]),
            SimpleNamespace(listening=True),
            Conversation(),
            settings,
            True,
            "",
            10,
        )
        state = snapshot(work, "follow the result", "speech", frame, {"press", "scroll"})
        self.assertNotIn("applications", state)
        self.assertNotIn("open", state["available_ops"])
        self.assertEqual(state["controls"], controls)
        self.assertEqual(state["active_service"], "other")

    def test_drag_needs_real_motion(self):
        s = dict(dropped=True, downs=1, ups=1, motion=0, undos=0)
        self.assertFalse(browser_outcome("M08", s, 0))
        self.assertFalse(browser_outcome("A04", s, 0))

    def test_file_effect_is_not_a_key_receipt(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            (root / "Atlas").mkdir()
            file = root / "Atlas" / "note.txt"
            self.assertFalse(check_files(root, "M03", 1, []))
            file.write_text("Blue\nMoon")
            self.assertTrue(check_files(root, "M03", 1, []))
            file.write_text("Blue\nMoon\nMoon")
            self.assertFalse(check_files(root, "M03", 1, []))

    def test_unique_application_alias_and_competing_versions(self):
        settings = Settings.start(
            Control(
                event="control",
                mode="start",
                control=True,
                continuous=True,
                epoch=1,
                apps=[],
                launchables=CATALOG,
            )
        )
        for name in ("VS Code", "ＶＳＣｏｄｅ", "Visual Studio Code"):
            self.assertEqual(settings.for_request("打开" + name).applications, {CODE})
        for name in ("North Editor", "VSCodec", "Code", "北方", "open"):
            self.assertFalse(settings.for_request(name).applications)

    def test_document_and_folder_never_substitute(self):
        from doppio.domain.actions import FileOperation

        op = FileOperation(op="file", verb="create", kind="file", name="Orbit.txt", base="desktop")
        self.assertTrue(op.matches("create_file"))
        self.assertFalse(op.matches("create_folder"))
        for name in ("../other", "note/other", "~", "..", ".env", "a\nb", "x.app"):
            with self.assertRaises(ValidationError):
                FileOperation.model_validate(op.model_dump() | {"name": name})

    def test_ordered_keyboard_input_has_no_shell_or_modifiers(self):
        Plan.model_validate(dict(alternatives=[dict(op="keys", keys=["a", "x", "1", "enter"])]))
        Plan.model_validate(dict(alternatives=[dict(op="keys", keys=["shift+g", "x", "2", "enter"])]))
        for keys in (
            [],
            ["x", "cmd"],
            ["x", "shift+g"],
            ["cmd+s", "enter"],
            ["delete"],
            ["a"] * 40,
            ["hello"],
            ["q", "super"],
        ):
            with self.assertRaises(ValidationError):
                Plan.model_validate(dict(alternatives=[dict(op="keys", keys=keys)]))


class ObjectAuthority(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        frame = Frame(1, "window", "com.apple.finder", "A", time.monotonic(), target="a" * 16)
        self.work = SimpleNamespace(
            models=SimpleNamespace(
                ask=AsyncMock(return_value={"authorized": "yes"}), reason=AsyncMock()
            ),
            desktop=SimpleNamespace(
                frame=frame, dispatch=AsyncMock(return_value="Verified file operation."), metric=Mock()
            ),
            settings=SimpleNamespace(control=True, file_control=True, tab_control=True, effort="none"),
            state=SimpleNamespace(file_reference=None, close_question=Mock()),
            ui=SimpleNamespace(check_current=Mock()),
        )
        self.work.models.reason.return_value = Plan(
            alternatives=[
                FileOperation(op="file", verb="create", kind="file", name="Frost", base="desktop")
            ]
        )

    async def test_page_goal_is_not_completed_by_focusing_the_only_window(self):
        frame = replace(self.work.desktop.frame, app="com.google.Chrome")
        route = WindowRoute.snapshot(
            frame, (WindowEntry(key=frame.target, name="Browser", front=True),), None
        )
        models = AsyncMock()
        models.ask.return_value = dict(
            intent="command",
            objective="previous_tab",
            window="current",
            distinction="previous",
            visibility="present",
            routing="activate",
        )
        goal = {}
        outcome = await classify(
            models,
            "return to that tab",
            "speech",
            "",
            False,
            [],
            continuous=True,
            windows=route,
            goal=goal,
        )
        self.assertEqual(outcome, "command")
        self.assertEqual(goal["objective"], "previous_tab")
        self.assertEqual(route.choice, "w0")
        models.ask.assert_awaited_once()

    async def test_spatial_content_does_not_inherit_window_layout(self):
        frame = self.work.desktop.frame
        entries = (
            WindowEntry(key=frame.target, name="Browser", front=True),
            WindowEntry(key="b" * 16, name="Browser", front=False, relations=["right"]),
        )
        for scope, expected in (("page", 0), ("window", 1)):
            route = WindowRoute.snapshot(frame, entries, None)
            models = AsyncMock()
            models.ask.side_effect = [
                dict(
                    intent="command",
                    objective="explore",
                    window="app0",
                    distinction="right",
                    visibility="present",
                    routing="general",
                ),
                dict(scope=scope),
            ]
            await classify(
                models, "visit a link", "speech", "", False, [], continuous=True, windows=route, goal={}
            )
            self.assertNotIn("window_positions", models.ask.await_args.args[0])
            self.assertEqual(route.choice, f"w{expected}")

    async def test_image_review_sees_the_evidence_and_loses_authority_on_repaint(self):
        from dataclasses import replace

        frame = replace(self.work.desktop.frame, app="com.google.Chrome")
        self.work.desktop.frame = frame
        self.work.desktop.visible_controls = AsyncMock()
        self.work.desktop.controls = [dict(role="AXLink", id="a" * 16, label="Save")]
        self.work.state.references = Mock(return_value={})

        async def ask(context, questions, image):
            self.assertEqual(image, frame.image)
            if "resource" in questions:
                return dict(resource="r0", base="desktop")
            self.work.desktop.frame = replace(frame, image="other", seq=2)
            return dict(authorized="yes")

        self.work.models.ask.side_effect = ask
        with self.assertRaises(ExecutionBlocked):
            await workspace_effect(self.work, "save that on desktop", "save_image")
        self.assertEqual(self.work.models.ask.await_count, 2)
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_malformed_file_plan_is_reformatted_only_before_dispatch(self):
        valid = self.work.models.reason.return_value
        self.work.models.reason.side_effect = [InvalidPlan("shape"), valid]
        await workspace_effect(self.work, "create file Frost", "create_file")
        self.assertTrue(self.work.models.reason.await_args.args[0]["correct_plan_format"])
        self.work.desktop.dispatch.assert_awaited_once()
        self.work.models.ask.assert_awaited_once()

    async def test_goal_disagreement_rejects_before_dispatch(self):
        with self.assertRaises(ExecutionBlocked):
            await workspace_effect(self.work, "create a folder called Frost", "create_folder")
        self.work.models.ask.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_unknown_effect_is_never_retried_or_remembered(self):
        self.work.desktop.dispatch.return_value = "Input posted."
        with self.assertRaises(ExecutionBlocked):
            await workspace_effect(self.work, "create file Frost", "create_file")
        self.work.desktop.dispatch.assert_awaited_once()
        self.assertIsNone(self.work.state.file_reference)

    async def test_review_cannot_change_object_or_authorize_after_focus_change(self):
        self.work.models.ask.return_value = {"authorized": "no"}
        with self.assertRaises(PolicyDenied):
            await workspace_effect(self.work, "create file Frost", "create_file")

        async def lose(*_):
            self.work.desktop.frame = Frame(
                2, "window", "com.apple.finder", "A", time.monotonic(), target="a" * 16, surface_seq=2
            )
            return {"authorized": "yes"}

        self.work.models.ask.side_effect = lose
        with self.assertRaises(ExecutionBlocked):
            await workspace_effect(self.work, "create file Frost", "create_file")
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_tab_effect_is_bound_and_distinct_from_window_close(self):
        self.work.desktop.frame = Frame(
            1, "window", "com.google.Chrome", "A", time.monotonic(), target="b" * 16
        )
        self.work.desktop.dispatch.return_value = "Verified window closed."
        with self.assertRaises(ExecutionBlocked):
            await workspace_effect(self.work, "close current tab", "close_tab")
        self.assertEqual(
            self.work.desktop.dispatch.await_args.args[0], {"op": "browser_tab", "verb": "close"}
        )

    def test_repaint_after_click_does_not_invent_a_confirmation(self):
        goal = TurnGoal("outcome", surface=self.work.desktop.frame)
        goal.issued(
            Click(op="click", x=0.3, y=0.4),
            self.work.desktop,
            [dict(id="f" * 16, label="Start", role="AXButton")],
        )
        state = {
            "controls": [
                dict(id="b" * 16, label="START", role="AXButton"),
                dict(id="c" * 16, label="Continue", role="AXButton"),
            ]
        }
        goal.constrain(state, {"press"})
        self.assertEqual(state["new_buttons"], ["c" * 16])
        self.assertFalse(goal.consumed_labels)

    async def test_restore_and_review_share_only_verified_trash_identity(self):
        for kind in ("file", "folder"):
            for verb in ("trash", "restore"):
                self.work.models.reason.return_value = Plan(
                    alternatives=[
                        FileOperation(op="file", verb=verb, kind=kind, name="Résumé", base="desktop")
                    ]
                )
                await workspace_effect(self.work, verb + " Résumé", verb + "_" + kind)
            review = self.work.models.ask.await_args.args[0]
            context = self.work.models.reason.await_args.args[0]
            self.assertEqual(review["previous_item"], context["previous_item"])
            self.assertEqual(review["previous_item"]["verb"], "trash")
            with self.assertRaises(ExecutionBlocked):
                await workspace_effect(self.work, "restore Résumé", "restore_" + kind)

    async def test_uncertain_restore_cannot_be_replayed(self):
        for verb in ("trash", "restore"):
            self.work.models.reason.return_value = Plan(
                alternatives=[
                    FileOperation(op="file", verb=verb, kind="file", name="Leaf", base="desktop")
                ]
            )
            if verb == "trash":
                await workspace_effect(self.work, "remove Leaf", "trash_file")
            else:
                self.work.desktop.dispatch.return_value = "uncertain"
                for _ in range(2):
                    with self.assertRaises(ExecutionBlocked):
                        await workspace_effect(self.work, "restore Leaf", "restore_file")
        self.assertEqual(self.work.desktop.dispatch.await_count, 2)
        self.assertIsNone(self.work.state.discarded_item)

    async def test_same_named_item_in_a_different_parent_has_no_restore_authority(self):
        self.work.state.discarded_item = (
            time.monotonic() + 60,
            dict(base="desktop", kind="file", parent="A", name="Leaf", verb="trash"),
        )
        self.work.models.reason.return_value = Plan(
            alternatives=[
                FileOperation(
                    op="file", verb="restore", kind="file", name="Leaf", parent="B", base="desktop"
                )
            ]
        )
        with self.assertRaises(ExecutionBlocked):
            await workspace_effect(self.work, "restore Leaf", "restore_file")
        self.work.models.reason.assert_awaited_once()
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_anaphora_requires_an_exact_unexpired_object(self):
        self.work.models.reason.return_value = Plan(
            alternatives=[
                FileOperation(
                    op="file", verb="rename", base="desktop", kind="file", name="draft", new_name="saved"
                )
            ]
        )
        for age, base in ((-1, "desktop"), (60, "current")):
            self.work.state.file_reference = (
                time.monotonic() + age,
                dict(base=base, kind="file", parent="", name="draft"),
            )
            with self.assertRaises(ExecutionBlocked):
                await workspace_effect(self.work, "rename it to saved", "rename_file")
        self.work.desktop.dispatch.assert_not_awaited()
        self.work.state.file_reference = (
            time.monotonic() + 60,
            dict(base="desktop", kind="file", parent="", name="draft"),
        )
        await workspace_effect(self.work, "rename it to saved", "rename_file")
        self.assertEqual(self.work.state.file_reference[1]["name"], "saved")

    def test_rescan_never_reissues_unique_consumed_button(self):
        goal = TurnGoal("outcome", surface=self.work.desktop.frame)
        goal.consumed_labels.add("Apply")
        state = {"controls": [dict(id="b" * 16, role="AXButton", label="Apply")]}
        goal.constrain(state, {"press"})
        self.assertEqual(state["controls"], [])
        with self.assertRaises(UnverifiedReaction):
            goal.check_replay(Press(op="press", id="b" * 16))

    async def test_remaining_gesture_authority_is_independent_of_predicted_tail(self):
        state = dict(
            continuous=True,
            source="speech",
            native_item_scope=True,
            available_ops=["keys"],
            current_request="adjust the object",
            app="org.example.editor",
        )
        for decision in ("no", "unknown", "yes"):
            plan = Plan.model_validate(
                dict(alternatives=[dict(op="keys", keys=["s", "2", "enter"])], more=True)
            )
            self.work.models.ask.return_value = dict(
                matches="yes", safe="allow", remaining_edit=decision
            )
            await select(self.work.models, plan, state, "current")
            self.assertEqual(plan.more, decision == "yes")
            self.assertEqual(plan._goal, "sequence" if decision == "yes" else "outcome")
        self.work.models.ask.return_value = dict(matches="yes", safe="deny", remaining_edit="yes")
        with self.assertRaises(PolicyDenied):
            await select(self.work.models, plan, state, "current")

    def test_streaming_gestures_require_one_complete_record_and_native_scope(self):
        first = dict(alternatives=[dict(op="keys", keys=["g", "y", "3", "enter"])], more=True)
        second = dict(op="gesture", keys=["s", "2", "enter"])
        rows = []
        prefix = '{"reply":false,"steps":[' + json.dumps(first)
        decoder = PlanDecoder({"available_ops": ["keys"], "native_item_scope": True}, rows.append, 5)
        decoder.feed(prefix)
        self.assertFalse(rows)
        decoder.feed(",")
        self.assertEqual(len(rows), 1)
        decoder.feed(json.dumps(second) + "]}")
        decoder.finish()
        self.assertEqual([r.call for r in rows], [5, 5])
        for state in ({}, {"available_ops": ["keys"]}):
            with self.assertRaises(InvalidPlan):
                PlanDecoder(state, self.fail, 9).feed(prefix + ",")

    async def test_provider_choice_is_per_lease_and_reuses_no_move(self):
        calls = []

        async def decision(state, questions, image, fmt, proposal, *, direct, on_miss):
            calls.append((image, direct))
            if not direct:
                on_miss()
            return {"move": "left"}

        policy = SimpleNamespace(metric=Mock(), _decide=decision)
        lease = DesktopModels.move_controller(policy)
        for n in range(4):
            await lease({}, {"move": {}}, str(n))
        await DesktopModels.move_controller(policy)({}, {"move": {}}, "new")
        self.assertEqual(calls, [("0", False), ("1", False), ("2", True), ("3", True), ("new", False)])

    def test_capability_requires_control_and_continuity(self):
        for active, continuous in [(False, False), (True, False), (False, True)]:
            s = Settings.start(
                Control(
                    event="control",
                    mode="start",
                    epoch=1,
                    continuous=continuous,
                    control=active,
                    file_control=True,
                    key_sequences=True,
                    tab_control=True,
                )
            )
            self.assertFalse(s.file_control or s.key_sequences or s.tab_control)
