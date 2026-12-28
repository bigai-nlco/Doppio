"""Task window selection and lifecycle. No providers or live host operations."""

import asyncio
import time
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.adapters.desktop import NativeDesktop
from doppio.core.workflows.windows import WindowRoute
from doppio.domain.actions import Plan
from doppio.domain.context import Frame
from doppio.domain.decisions import MissingTarget, Rejected
from doppio.domain.events import Observation, Receipt, WindowEntry
from doppio.runtime import Session
from tests.test_backend import config, plan

A, B, C = "a" * 16, "b" * 16, "c" * 16
WINDOWS = (
    WindowEntry(key=A, name="TextEdit", front=True),
    WindowEntry(key=B, name="Preview", front=False),
)


def frame(seq=1, key=A, *, foreground=True, windows=WINDOWS):
    return Observation(
        event="frame",
        epoch=1,
        app="example",
        window="window-" + key,
        seq=seq,
        image="image-" + str(seq),
        target=key,
        foreground=foreground,
        windows=list(windows),
    )


class WindowAdapter(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.emitted = []
        self.desktop = NativeDesktop(
            lambda event, **kw: self.emitted.append((event, kw)), Mock(), Mock(), lambda: True
        )
        self.desktop.observe(frame())

    async def request(self, present=False):
        task = asyncio.create_task(self.desktop.target_window(B, present=present))
        await asyncio.sleep(0)
        self.assertEqual(self.emitted[0][0], "target_window")
        action = self.emitted[0][1]
        self.assertEqual(
            (action["key"], action["present"], action["seq"]), (B, present, self.desktop.frame.seq)
        )
        return task, action["id"]

    def receipt(self, token, result="ok"):
        self.desktop.receive(Receipt(event="receipt", epoch=1, id=token, result=result))

    async def test_both_receipt_and_exact_window_image_required_in_either_order(self):
        task, token = await self.request()
        self.desktop.observe(frame(2, B, foreground=False))
        self.receipt("stale")
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.receipt(token)
        self.assertEqual((await task).target, B)
        self.assertFalse(self.desktop.frame.foreground)
        self.emitted.clear()
        back, token = await self.request(True)
        self.receipt(token)
        self.desktop.observe(frame(3, B, foreground=False))
        await asyncio.sleep(0)
        self.assertFalse(back.done())
        self.desktop.observe(
            frame(
                4,
                B,
                windows=(
                    WINDOWS[0].model_copy(update={"front": False}),
                    WINDOWS[1].model_copy(update={"front": True}),
                ),
            )
        )
        self.assertTrue((await back).foreground)

    async def test_wrong_window_after_switch_is_never_reused(self):
        task, token = await self.request()
        self.receipt(token)
        self.desktop.observe(frame(2, C))
        with self.assertRaises(MissingTarget):
            await task
        self.assertFalse(self.desktop.pending)

    async def test_expiry_revocation_and_unknown_target(self):
        with self.assertRaises(MissingTarget):
            await self.desktop.target_window(C, present=True)
        self.assertFalse(self.emitted)
        task, token = await self.request()
        self.desktop.revoke()
        self.receipt(token)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.desktop.pending)

    async def test_background_rejects_raw_input_and_unlisted_controls(self):
        self.desktop.observe(frame(2, B, foreground=False))
        for data in [
            {"op": "type"},
            {"op": "canvas_text"},
            {"op": "click"},
            {"op": "key"},
            {"op": "send"},
            {"op": "open"},
            {"op": "press", "id": A},
        ]:
            with self.assertRaises(Rejected):
                await self.desktop.dispatch(data, self.desktop.frame, routine=True)
        self.assertFalse(self.emitted)

    async def test_returning_to_foreground_cannot_restore_a_stale_window_choice(self):
        route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, None)
        route.choice, route.distinction, route.visibility = "w0", "front", "inspect"
        self.desktop.observe(frame(2, B, foreground=False))
        self.desktop.observe(frame(3))
        with self.assertRaises(MissingTarget):
            await route.bind(Mock(desktop=self.desktop), "command")
        self.assertFalse(self.emitted)

    def test_current_document_is_a_foreground_reference_even_with_duplicate_apps(self):
        windows = WINDOWS + (WindowEntry(key=C, name="TextEdit", front=False),)
        route = WindowRoute.snapshot(self.desktop.frame, windows, C)
        questions = {}
        route.include(questions)
        self.assertIn("this document", questions["distinction"]["criteria"]["front"])
        self.assertIn("foreground window", questions["window"]["instructions"])
        self.assertEqual(route.routing_context()["front_choice"], "w0")
        self.assertEqual(route.routing_context()["last_task_choice"], "w2")
        self.assertNotIn(C, str(route.routing_context()))
        self.assertNotIn("w0", route.routing_context()["unique_choices"])

    def test_present_hint_requires_a_listed_background_task(self):
        for previous, choice in ((None, None), (C, None), (A, "w0"), (B, "w1")):
            with self.subTest(previous=previous):
                route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, previous)
                questions = {}
                route.include(questions)
                self.assertEqual(route.routing_context().get("last_task_choice"), choice)
                self.assertEqual(
                    "present the previous task window" in questions["window"]["instructions"],
                    previous == B,
                )
                self.assertFalse(route.choice)
                self.assertFalse(route.visibility)

    def test_keys_and_roles_are_bounded(self):
        for value in ["../path", "A" * 16, None, "x", "a" * 17]:
            with self.assertRaises(ValidationError):
                WindowEntry(key=value, name="Preview", front=False)
        invalid = WINDOWS + (WINDOWS[0],)
        self.assertIsNone(WindowRoute.snapshot(self.desktop.frame, invalid, None))
        self.assertIsNone(WindowRoute.snapshot(Frame(1, "id", "a", "", time.monotonic()), WINDOWS, None))
        route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, B)
        questions = {}
        route.include(questions)
        self.assertNotIn(A, str(questions))
        self.assertNotIn(B, str(questions))
        self.assertNotIn(self.desktop.frame.image, str(questions))
        self.assertIn("last task", questions["window"]["criteria"]["w1"])

    def test_foreground_hint_is_scoped_to_the_captured_window_and_contains_no_document_data(self):
        duplicate = tuple(WindowEntry(key=k, name="Editor", front=k == A) for k in (A, B))
        for foreground in (True, False):
            target = A if foreground else B
            view = Frame(
                1,
                "private",
                "example",
                "screenshot",
                time.monotonic(),
                target=target,
                foreground=foreground,
            )
            route = WindowRoute.snapshot(view, duplicate, None)
            questions = {}
            route.include(questions, workspace="timeline")
            choices = questions["window"]["criteria"]
            self.assertEqual("active timeline" in choices["w0"], foreground)
            self.assertNotIn("active timeline", choices["w1"])
            self.assertNotIn("private", str(questions))
            self.assertNotIn("screenshot", str(questions))
            self.assertNotIn(target, str(questions))
            route.include(questions, workspace="unverified workspace title")
            self.assertNotIn("unverified workspace title", str(questions))


class WindowSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.ask.return_value = {
            "intent": "command",
            "routing": "general",
            "window": "w1",
            "visibility": "inspect",
        }
        self.models.reason.return_value = plan()
        self.models.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, continuous=True, apps=["preview"])
        self.session.accept(frame())

    def send(self, name, **fields):
        self.session.accept(dict(event=name, epoch=1, **fields))

    def emitted(self, name):
        return [e for e in self.events if e["event"] == name]

    async def drain(self):
        for _ in range(10):
            await asyncio.sleep(0)

    async def test_speculation_cannot_raise_and_interruption_retires_selection(self):
        self.models.ask.return_value["visibility"] = "present"
        self.session.intents.prepare("Circle the icon in Preview")
        await asyncio.wait_for(self.session.jobs["intent"], 1)
        self.assertFalse(self.emitted("target_window"))
        self.session.submit("Circle the icon in Preview", "speech")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.assertTrue(choice["present"])
        self.models.reason.assert_not_called()
        self.send("takeover", serial=7)
        self.send("receipt", id=choice["id"], result="ok")
        self.session.accept(frame(2, B))
        await self.drain()
        self.send("say", text="/resume 1")
        await self.drain()
        self.assertIn("No verified task window", self.emitted("reply")[-1]["text"])
        self.models.reason.assert_not_called()
        self.assertFalse(self.emitted("action"))

    async def test_resume_uses_the_bound_destination_instead_of_the_starting_window(self):
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which page?"}
        )
        self.send("say", text="Review the other document")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.send("receipt", id=choice["id"], result="ok")
        self.session.accept(frame(2, B, foreground=False))
        self.send("controls", seq=2, window="window-" + B, items=[])
        await self.drain()
        self.send("say", text="/pause")
        await self.drain()
        self.session.accept(frame(3, A))
        self.send("say", text="/resume 1")
        await self.drain()
        self.assertIn("foreground window", self.emitted("reply")[-1]["text"])
        windows = (
            WindowEntry(key=A, name="TextEdit", front=False),
            WindowEntry(key=B, name="Preview", front=True),
        )
        self.session.accept(frame(4, B, windows=windows))
        self.send("say", text="/resume 1")
        await self.drain()
        self.assertEqual(self.emitted("reply")[-1]["text"], "Which page?")
        self.assertFalse(self.emitted("action"))

    async def present_for_guidance(self, text):
        self.models.ask.return_value.update(visibility="present")
        self.session.accept(frame(2, B, foreground=False))
        self.session.state.task_window = B
        self.session.submit(text, "speech")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.assertEqual((choice["key"], choice["present"]), (B, True))
        self.models.reason.assert_not_awaited()
        self.send("receipt", id=choice["id"], result="ok")
        windows = tuple(w.model_copy(update={"front": w.key == B}) for w in WINDOWS)
        self.session.accept(frame(3, B, windows=windows))
        self.send(
            "controls",
            seq=3,
            window="window-" + B,
            items=[dict(id=C, role="AXButton", label="Export")],
        )
        await self.drain()

    async def test_background_history_does_not_override_an_explicit_foreground_target(self):
        self.session.accept(frame(2, B, foreground=False))
        self.session.state.task_window = B
        self.models.ask.return_value.update(window="w0", visibility="present")
        self.session.submit("Point to the toolbar in the front window.", "speech")
        await self.drain()
        self.models.ask.assert_awaited_once()
        self.assertEqual(self.models.ask.await_args.args[0]["last_task_choice"], "w1")
        (choice,) = self.emitted("target_window")
        self.assertEqual((choice["key"], choice["present"]), (A, False))
        self.models.reason.assert_not_awaited()
        self.assertFalse(self.emitted("action"))

    async def test_spoken_annotation_after_present_cannot_propose_input(self):
        # A coarse command vote and even an approving selector cannot grant a press.
        self.models.reason.return_value = plan("press", id=C)
        await self.present_for_guidance("请把刚才的窗口切到前台，用箭头标出导出按钮。")
        self.assertFalse(self.emitted("action"))
        self.models.ask.assert_awaited_once()
        questions = self.models.ask.await_args.args[1]
        self.assertEqual(set(questions), {"intent", "window", "visibility"})
        self.assertNotIn("guide", questions["intent"]["criteria"])
        self.models.reason.assert_awaited_once()
        call = self.models.reason.await_args
        self.assertEqual(call.kwargs["mode"], "guide")
        self.assertEqual(call.args[1], "image-3")
        self.assertNotIn("controls", call.args[0])
        self.assertIn("overlay", call.args[0]["available_ops"])
        self.assertFalse({"press", "click", "open", "key", "type"} & set(call.args[0]["available_ops"]))
        self.models.select.assert_not_awaited()

    async def test_spoken_annotation_without_app_routing_rejects_a_keyboard_shortcut(self):
        self.session.intents.route_applications = False
        self.models.ask.return_value.pop("routing")
        self.models.reason.return_value = plan("key", key="e", modifiers=["cmd"])
        await self.present_for_guidance("Bring the previous window forward and circle the Export icon.")
        self.assertFalse(self.emitted("action"))
        self.models.ask.assert_awaited_once()
        self.assertEqual(set(self.models.ask.await_args.args[1]), {"intent", "window", "visibility"})
        self.models.reason.assert_awaited_once()
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()

    async def test_read_only_route_survives_present_and_clears_on_takeover(self):
        self.models.ask.return_value.update(routing="guide")
        self.models.reason.return_value = plan(
            "overlay", marks=[dict(id="cue", shape="ring", x=0.2, y=0.4)]
        )
        await self.present_for_guidance("Trae la ventana al frente y señala el botón de exportar.")
        self.models.ask.assert_awaited_once()
        self.assertIn("guide", self.models.ask.await_args.args[1]["routing"]["criteria"])
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_awaited_once()
        (overlay,) = self.emitted("overlay")
        self.assertEqual(overlay["window"], "window-" + B)
        self.assertEqual(overlay["marks"][0]["id"], "cue")
        self.send("takeover", serial=1)
        self.assertEqual(self.emitted("overlay")[-1]["marks"], [])
        self.assertFalse(self.emitted("action"))

    async def test_guide_uses_existing_voice_vote_without_a_launch_registry(self):
        self.session.intents.route_applications = False

        def vote(state, questions):
            intent = "guide" if "guide" in questions["intent"]["criteria"] else "command"
            return dict(intent=intent, window="w1", visibility="present")

        self.models.ask.side_effect = vote
        self.models.reason.return_value = plan("click", x=0.4, y=0.2)
        await self.present_for_guidance("Zeige mir die Schaltfläche zum Exportieren.")
        self.models.ask.assert_awaited_once()
        self.assertFalse(self.emitted("action"))
        questions = self.models.ask.await_args.args[1]
        self.assertNotIn("routing", questions)
        self.assertIn("guide", questions["intent"]["criteria"])
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()

    async def test_only_target_pixels_reach_planning_and_no_background_raw_actions(self):
        self.send("say", text="Read Preview in the background")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.assertFalse(choice["present"])
        self.models.reason.assert_not_called()
        self.send("receipt", id=choice["id"], result="ok")
        self.session.accept(frame(2, B, foreground=False))
        self.send("controls", seq=2, window="window-" + B, items=[])
        await self.drain()
        state, image = self.models.reason.await_args.args
        self.assertEqual(image, "image-2")
        self.assertTrue(state["background"])
        self.assertFalse(
            set(state["available_ops"]) & {"open", "type", "click", "press", "overlay", "send_visible"}
        )
        self.assertNotIn("windows", state)
        self.assertEqual(self.session.state.task_window, B)
        self.assertFalse(self.emitted("action"))

    async def test_brief_window_command_batches_direction_and_route_before_planning(self):
        self.models.ask.return_value.update(window="w0")
        self.send("say", text="Inspect")
        await self.drain()
        self.models.ask.assert_awaited_once()
        questions = self.models.ask.await_args.args[1]
        self.assertTrue({"window", "intent", "routing"} <= questions.keys())
        self.assertIn("left", questions["intent"]["criteria"])
        self.models.reason.assert_awaited_once()
        self.assertFalse(self.emitted("target_window"))

    async def test_late_scan_can_resolve_one_cold_foreground_ambiguity(self):
        def vote(state, questions, *_):
            if self.models.ask.await_count == 1:
                self.send(
                    "controls",
                    seq=1,
                    window="window-" + A,
                    items=[dict(id="f" * 16, role="AXFocusedField", label="Private text")],
                )
                return dict(intent="command", routing="general", window="ask", visibility="inspect")
            self.assertTrue(state["foreground_editor"])
            return dict(intent="command", routing="general", window="w0", visibility="inspect")

        self.models.ask.side_effect = vote
        self.send("say", text="Select the last word of this paragraph.")
        await self.drain()
        self.assertEqual(self.models.ask.await_count, 2)
        self.assertEqual(self.session.state.task_window, A)
        self.assertFalse(self.emitted("target_window"))

    async def test_late_window_resolution_cannot_widen_guidance_to_a_press(self):
        def vote(state, questions, *_):
            if self.models.ask.await_count == 1:
                self.send(
                    "controls",
                    seq=1,
                    window="window-" + A,
                    items=[dict(id=C, role="AXButton", label="Next")],
                )
                return dict(intent="command", routing="guide", window="ask", visibility="inspect")
            return dict(
                intent="command",
                routing="general",
                window="w0",
                visibility="present",
                direct_target="button",
                direct_scope="single",
                button_goal="gesture",
            )

        self.models.ask.side_effect = vote
        self.models.reason.return_value = plan("press", id=C)
        self.session.submit("Zeig mir die Schaltfläche Next", "speech")
        await self.drain()
        self.assertEqual(self.models.ask.await_count, 2)
        self.assertFalse(self.emitted("action"))
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()

    async def test_identical_app_labels_require_disambiguation(self):
        self.session.accept(
            frame(2, windows=WINDOWS + (WindowEntry(key=C, name="Preview", front=False),))
        )
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which window?"}
        )
        self.send("say", text="Read Preview")
        await self.drain()
        self.assertTrue(self.emitted("question"))
        self.assertFalse(self.emitted("target_window"))
        self.assertEqual(self.models.reason.await_args.args[1], "")

    async def test_cancelled_speech_never_changes_window(self):
        self.models.ask.return_value.update(intent="cancel", visibility="present")
        self.session.submit("Cancel that", "speech")
        await self.drain()
        self.assertFalse(self.emitted("target_window"))
        self.models.reason.assert_not_called()
