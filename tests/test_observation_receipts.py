"""Replay public evidence only. No live desktop or provider access."""

import asyncio
import time
import unittest
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.adapters.workspace import NativeDesktop
from doppio.core.live.outcomes import TurnGoal
from doppio.core.live.selection import select
from doppio.core.live.windows import InputRecovery
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import ExecutionBlocked, PolicyDenied, Rejected, UnverifiedReaction
from doppio.domain.events import Control, Controls, Observation
from tests.test_backend import plan
from tests.test_window_routing import frame as sample_frame


class NativeRequests(unittest.IsolatedAsyncioTestCase):
    def test_full_directory_preserves_order_and_rejects_ambiguous_extensions(self):
        entries = [dict(key=f"{i:016x}", name="Viewer", front=i == 0) for i in range(20)]
        raw = sample_frame(key=entries[0]["key"]).model_dump() | dict(
            windows=entries[:16], additional_windows=entries[16:]
        )
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.observe(Observation.model_validate(raw))
        self.assertEqual([w.key for w in desktop.windows], [w["key"] for w in entries])
        for invalid in (
            {"windows": entries[:15]},
            {"additional_windows": [entries[1]]},
            {"additional_windows": [entries[-1] | {"front": True}]},
        ):
            with self.assertRaises(ValidationError):
                Observation.model_validate(raw | invalid)

    def test_only_user_named_application_can_leave_the_private_catalog(self):
        apps = [
            dict(name="Studio", bundle="org.example.studio", key="app_" + "a" * 16),
            dict(name="Drawing", bundle="org.example.drawing", key="app_" + "b" * 16),
        ]
        control = Control(
            event="control",
            epoch=1,
            mode="start",
            control=True,
            continuous=True,
            apps=["finder", "unregistered"],
            launchables=apps,
        )
        settings = Settings.start(control)
        self.assertFalse(settings.labels())
        self.assertNotIn("org.example", repr(settings))
        for request in ["Redrawing", "Studio and Drawing", "Open it", "StudioX"]:
            self.assertEqual(settings.for_request(request).applications, {"finder"})
        scoped = settings.for_request("打开ｓｔｕｄｉｏ。")
        self.assertEqual(scoped.labels(), {apps[0]["key"]: "Studio"})
        self.assertEqual(scoped.destination(apps[0]["key"]), apps[0]["bundle"])
        self.assertNotIn(apps[1]["key"], scoped.applications)
        self.assertFalse(Settings.start(control.model_copy(update={"control": False})).launchables)

    async def test_direction_and_scope_require_independent_review(self):
        step = plan("move_folder", target="desktop", name="A", destination="B")
        state = dict(
            source="typed",
            current_request="Move desktop A into desktop B",
            desktop_target=True,
            continuous=True,
            available_ops=["move_folder"],
        )
        model = AsyncMock()
        for patch in (
            dict(current_request="Move A"),
            dict(continuous=False),
            dict(available_ops=[]),
            dict(desktop_target=False),
            dict(background=True),
        ):
            with self.assertRaises(Rejected):
                await select(model, step, state | patch)
        model.ask.assert_not_called()
        model.ask.return_value = {"matches": "no", "safe": "allow"}
        with self.assertRaises(PolicyDenied):
            await select(model, step, state)
        self.assertIsNone(step._routine)
        model.ask.return_value = {"matches": "yes", "safe": "allow"}
        self.assertIs(await select(model, step, state), step._routine)
        for invalid in ["", "A", "../dest", ".hidden", "dir/file", "dir:alias"]:
            with self.assertRaises(ValidationError):
                plan("move_folder", target="desktop", name="A", destination=invalid)

    async def test_close_cannot_expand_to_another_target(self):
        step = plan("close_window")
        state = dict(
            source="speech",
            current_request="Close the current window",
            continuous=True,
            app="example",
            available_ops=["close_window"],
        )
        model = AsyncMock()
        model.ask.return_value = {"matches": "yes", "safe": "deny"}
        with self.assertRaises(PolicyDenied):
            await select(model, step, state, "a")
        with self.assertRaises(Rejected):
            await select(model, step, state | dict(background=True), "a")
        with self.assertRaises(ValidationError):
            plan("close_window", target="other")
        self.assertIsNone(step._routine)


class Freshness(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.before = Frame(
            4,
            "win",
            "com.google.Chrome",
            "image",
            time.monotonic(),
            target="a" * 16,
            surface_seq=1,
            document="1" * 16,
            scan_start=3,
        )
        self.current = replace(self.before, seq=6)
        self.desktop = SimpleNamespace(
            frame=self.current, metric=Mock(), windows=[], visible_controls=AsyncMock()
        )
        self.work = SimpleNamespace(
            desktop=self.desktop,
            ui=SimpleNamespace(check_current=Mock(), turn=1),
            visibility="present",
            state=Conversation(),
        )

    def frames(self, *frames):
        events = iter(frames)

        async def advance(seq):
            self.assertEqual(seq, self.desktop.frame.seq)
            self.desktop.frame = next(events)
            return self.desktop.frame

        self.desktop.next_frame = AsyncMock(side_effect=advance)

    async def test_same_seq_scan_wakes_real_desktop_recovery(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        self.work.desktop = desktop

        def update(n):
            desktop.observe(sample_frame(n).model_copy(update={"app": "com.google.Chrome"}))

        def scan(n):
            desktop.labels(
                Controls(
                    event="controls",
                    epoch=1,
                    window=desktop.frame.window,
                    seq=n,
                    scan_start=n,
                    document="1" * 16,
                    service="other",
                    items=[],
                )
            )

        update(5)
        scan(5)
        task = asyncio.create_task(InputRecovery().refresh(self.work, desktop.frame, reason="obscured"))
        await asyncio.sleep(0)
        update(6)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        scan(6)
        self.assertEqual((await asyncio.wait_for(task, 0.5)).scan_start, 6)

    async def test_heartbeat_and_in_flight_scan_do_not_rearm_a_refused_action(self):
        fresh = replace(self.current, seq=9, scan_start=8)
        self.frames(replace(self.current, seq=7), replace(self.current, seq=8, scan_start=6), fresh)
        recovery = InputRecovery()
        self.assertIs(await recovery.refresh(self.work, self.before, reason="obscured"), fresh)
        self.assertEqual(self.desktop.next_frame.await_count, 3)
        with self.assertRaises(Rejected):
            await recovery.refresh(self.work, self.before, reason="obscured")

    async def test_same_pixels_on_another_document_or_surface_do_not_rebind(self):
        for change in (
            dict(document="2" * 16),
            dict(document=None),
            dict(surface_seq=7),
            dict(foreground=False),
        ):
            self.desktop.frame = self.current
            self.frames(replace(self.current, seq=7, scan_start=7, **change))
            with self.assertRaises(ExecutionBlocked):
                await InputRecovery().refresh(self.work, self.before, reason="obscured")
        with self.assertRaises(ValidationError):
            Controls(event="controls", epoch=1, window="w", seq=6, scan_start=7, items=[])

    async def test_preview_cannot_override_commitment_vote(self):
        from unittest.mock import patch

        from doppio.core.live.selection import review_answer

        self.desktop.controls = []
        self.desktop.service = None
        self.desktop.shortcut_scope = None
        self.desktop.frame = replace(self.current, image="different")
        self.work.models = AsyncMock()
        goal = TurnGoal(scope="outcome", attempted=[dict(op="key", key="2")])
        goal.observed(self.before, self.desktop.frame)
        state = dict(
            current_request="Change the selected object's width",
            continuous=True,
            source="typed",
            visual_reference="Width equals twice height.",
            task_goal="Reproduce the proportions.",
            amendments=["Adjust width"],
        )
        goal.constrain(state, {"done", "key"})
        self.work.models.ask.return_value = {
            "completion": "complete",
            "safe": "allow",
            "commitment": "pending",
        }
        with patch("doppio.core.live.outcomes.outcome_comparison", return_value="pair"):
            self.assertFalse(await goal.complete(self.work, state, self.desktop.frame))
        evidence = self.work.models.ask.await_args.args[0]
        for key in ("visual_reference", "task_goal", "amendments"):
            self.assertEqual(evidence[key], state[key])
        self.assertTrue(state["pending_input"])
        self.desktop.metric.assert_any_call("goal_pending_input", 1)
        for vote in ("pending", "unknown", None):
            self.work.models.ask.return_value = {"safe": "allow", "useful": "yes", "commitment": vote}
            with self.assertRaises(Rejected):
                await review_answer(self.work.models, "", state, "pair")
        self.work.models.ask.return_value = {"safe": "allow", "useful": "yes", "commitment": "committed"}
        await review_answer(self.work.models, "", state, "pair")

    def test_field_focus_is_progress_never_completion(self):
        goal = TurnGoal(scope="outcome")
        click = plan("click", x=0.5, y=0.6, button="left")
        goal.issued(click.alternatives[0], self.desktop, [])
        with self.assertRaises(UnverifiedReaction):
            goal.observed(self.before, self.current)
        goal.observed(self.before, self.current, focused=True)
        goal.check(self.current)
        with self.assertRaises(UnverifiedReaction):
            goal.check_replay(click.alternatives[0])
        with self.assertRaises(UnverifiedReaction):
            done = plan("done")
            goal.review(done, done.alternatives[0], self.current, self.desktop)
        with self.assertRaises(UnverifiedReaction):
            goal.observed(self.before, replace(self.current, window="other"), focused=True)
