"""No live services, host input, screenshots or recorded utterances."""

import asyncio
import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, call, patch

from pydantic import ValidationError

from benchmark.decision_replay import DIALOG, PARENT, SCREENS, picture
from benchmark.desktop_latency import compare, measure, summarize
from benchmark.observation_replay import LocalChoices, generated
from doppio.adapters.desktop import NativeDesktop
from doppio.core.workflows.navigation import next_button
from doppio.core.workflows.outcomes import TurnGoal
from doppio.core.workflows.waiting import ConditionMonitor
from doppio.domain.actions import Wait
from doppio.domain.context import DispatchTiming, Frame
from doppio.domain.decisions import PolicyDenied, Rejected
from doppio.domain.events import Controls, Observation
from doppio.providers.choices import prepare_review
from doppio.providers.desktop import DesktopModels
from doppio.providers.prompts import instructions
from doppio.runtime import Session
from tests.test_backend import config

AVAILABLE = dict(kind="control_available", role="AXButton", label=PARENT["label"])
REGION = dict(kind="region_changed", x=0.1, y=0.1, width=0.65, height=0.7)


class ObservationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.active = True
        self.desk = NativeDesktop(Mock(), Mock(), Mock(), lambda: self.active)
        self.view(1, SCREENS[0])
        self.origin = self.desk.frame

    def view(self, seq, image="", window="w"):
        self.desk.observe(
            Observation(event="frame", epoch=1, window=window, app="test", seq=seq, image=image)
        )

    def scan(self, seq, *items, incomplete=False):
        self.desk.labels(
            Controls(
                event="controls", epoch=1, window="w", seq=seq, items=list(items), incomplete=incomplete
            )
        )

    async def wait(self, condition, ms=500):
        task = asyncio.create_task(
            self.desk.wait_until(self.origin, Wait(op="wait", until=condition).until, ms)
        )
        self.addAsyncCleanup(self.cancel, task)
        await asyncio.sleep(0)
        return task

    async def cancel(self, task):
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    def tearDown(self):
        self.desk.emit.assert_not_called()

    def test_native_elapsed_ignores_legacy_rebound_and_early_evidence(self):
        timing = DispatchTiming(2, 3, 100_000_000)
        frame = replace(self.origin, seq=4, captured_at_ns=150_000_000)
        self.assertEqual(timing.elapsed_ms(frame), 50)
        for change in [
            dict(foreground=False),
            dict(surface_seq=3),
            dict(captured_at_ns=None),
            dict(seq=2),
            dict(captured_at_ns=100_000_000),
        ]:
            self.assertIsNone(timing.elapsed_ms(replace(frame, **change)))
        self.assertIsNone(DispatchTiming(2, 3, None).elapsed_ms(frame))

    def test_wait_only_accepts_bounded_data_and_keeps_legacy_shape(self):
        self.assertEqual(Wait(op="wait").model_dump(), {"op": "wait", "ms": 300})
        for invalid in [
            REGION | dict(x=0.9),
            REGION | dict(height=0),
            REGION | dict(width=float("nan")),
            AVAILABLE | dict(label=""),
            AVAILABLE | dict(script="x"),
            dict(kind="arbitrary"),
        ]:
            with self.subTest(invalid=invalid), self.assertRaises(ValidationError):
                Wait(op="wait", until=invalid)

    async def test_available_needs_current_sequenced_complete_and_enabled(self):
        task = await self.wait(AVAILABLE)
        self.scan(None, PARENT)
        self.scan(1, dict(PARENT, enabled=False))
        self.view(2, SCREENS[1])
        self.scan(1, PARENT)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.scan(2, PARENT)
        self.assertTrue(await task)

    async def test_gone_requires_prior_presence_and_no_modal_or_incomplete_scan(self):
        self.scan(1)
        task = await self.wait(AVAILABLE | dict(kind="control_gone"))
        self.assertFalse(task.done())
        self.view(2)
        self.scan(2, PARENT)
        await asyncio.sleep(0)
        self.view(3)
        self.scan(3, incomplete=True)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.view(4)
        self.scan(4, DIALOG)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.view(5)
        self.scan(5)
        self.assertTrue(await task)

    async def test_focus_and_modal_compare_complete_scans(self):
        field = dict(PARENT, role="AXFocusedField")
        self.scan(1, field)
        focus = await self.wait(dict(kind="focus_changed"))
        self.view(2)
        self.scan(2)
        await asyncio.sleep(0)
        self.assertFalse(focus.done())
        self.view(3)
        self.scan(3, dict(field, id="f" * 16))
        self.assertTrue(await focus)
        modal = await self.wait(dict(kind="modal_changed"))
        self.view(4)
        self.scan(4, DIALOG)
        self.assertTrue(await modal)

    async def test_transitions_during_planning_use_the_original_scan(self):
        field = dict(PARENT, role="AXFocusedField")
        cases = (
            (dict(kind="modal_changed"), [], [DIALOG]),
            (dict(kind="modal_changed"), [DIALOG], [PARENT]),
            (dict(kind="focus_changed"), [field], [dict(field, id="f" * 16)]),
            (AVAILABLE | dict(kind="control_gone"), [PARENT], []),
        )
        for index, (condition, prior, latest) in enumerate(cases):
            with self.subTest(kind=condition["kind"], index=index):
                seq = 2 + 3 * index
                self.view(seq, SCREENS[0])
                self.scan(seq, *prior)
                self.view(seq + 1)
                before = self.desk.frame
                if DIALOG in prior:
                    self.assertEqual(before.bindings, ())
                    self.assertIsNone(before.control_revision)
                self.view(seq + 2, SCREENS[1])
                self.assertIsNone(self.desk.frame.wait_scan)
                self.scan(seq + 2, *latest)
                until = Wait(op="wait", until=condition).until
                self.assertTrue(await self.desk.wait_until(before, until, 40))

    async def test_planning_scan_cannot_supply_a_missing_live_match(self):
        self.scan(1, PARENT)
        before = self.desk.frame
        self.view(2, SCREENS[1])
        self.scan(2, incomplete=True)
        self.assertIsNone(self.desk.frame.wait_scan)
        for kind in ("control_available", "control_gone", "modal_changed"):
            condition = dict(kind=kind) if kind == "modal_changed" else AVAILABLE | dict(kind=kind)
            until = Wait(op="wait", until=condition).until
            self.assertFalse(await ConditionMonitor(until).ready(before, self.desk.frame))
        self.view(3)
        self.scan(3)
        until = Wait(op="wait", until=AVAILABLE).until
        self.assertFalse(await ConditionMonitor(until).ready(before, self.desk.frame))

    async def test_no_event_or_heartbeat_never_proves_change(self):
        task = await self.wait(REGION, 40)
        self.view(2)
        self.assertFalse(await task)

    async def test_resize_unreadable_and_unrelated_changes_do_not_wake_region(self):
        monitor = ConditionMonitor(Wait(op="wait", until=REGION | dict(x=0.8, width=0.15)).until)
        for image in [SCREENS[1], "bad", picture("blue", size=(800, 600))]:
            current = replace(self.origin, seq=2, image=image)
            self.assertFalse(await monitor.ready(self.origin, current))

    async def test_region_stability_requires_movement_then_a_later_observation(self):
        monitor = ConditionMonitor(Wait(op="wait", until=REGION | dict(kind="region_stable")).until)
        changed = replace(self.origin, seq=2, image=SCREENS[1])
        self.assertFalse(await monitor.ready(self.origin, changed))
        self.assertIsNotNone(monitor.moved)
        monitor.moved -= 1
        self.assertFalse(await monitor.ready(self.origin, changed))
        self.assertTrue(await monitor.ready(self.origin, replace(changed, seq=3)))

    async def test_small_progress_increments_restart_the_quiet_interval(self):
        monitor = ConditionMonitor(Wait(op="wait", until=REGION | dict(kind="region_stable")).until)
        changed = replace(self.origin, seq=2, image=SCREENS[1])
        latest = replace(self.origin, seq=3, image=SCREENS[2])
        size = (480, 320)
        samples = [
            (size, bytes(2304)),
            (size, bytes([50]) * 2304),
            (size, bytes([50]) * 2284 + bytes(20)),
        ]
        with patch("doppio.core.workflows.waiting.region_sample", side_effect=samples):
            self.assertFalse(await monitor.ready(self.origin, changed))
            monitor.moved -= 1
            self.assertFalse(await monitor.ready(self.origin, latest))
            monitor.moved -= 1
            self.assertTrue(await monitor.ready(self.origin, replace(latest, seq=4)))

    async def test_late_image_worker_cannot_wake_after_surface_rebound(self):
        task = await self.wait(REGION)
        self.view(2, SCREENS[1])
        await asyncio.sleep(0)
        self.view(3, SCREENS[2], window="other")
        self.view(4, SCREENS[1])
        with self.assertRaises(Rejected):
            await task

    async def test_revocation_and_cancel_retire_the_observer(self):
        task = await self.wait(AVAILABLE)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        task = await self.wait(AVAILABLE)
        self.active = False
        self.desk.revoke()
        with self.assertRaises(Rejected):
            await task


class RegressionGates(unittest.IsolatedAsyncioTestCase):
    async def test_pending_work_uses_stability_before_the_second_plan(self):
        state = {"available_ops": ["wait", "done"]}
        self.assertNotIn("region_stable", instructions("mac", state))
        pending = state | {"recent_operations": [{"action": {"op": "press"}}]}
        self.assertIn('"kind":"region_stable"', instructions("mac", pending))
        self.assertNotIn("region_stable", instructions("mac", pending | {"background": True}))
        result = await measure("progress", 0, 0)
        self.assertTrue(result["passed"], result)
        self.assertEqual((result["plans"], result["decisions"], result["resolutions"]), (2, 0, 0))

    def test_request_categories_cannot_hide_each_other(self):
        row = dict(
            passed=True, elapsed_ms=10, decisions=2, plans=1, resolutions=0, clarifications=0, images=1
        )
        before = summarize([row] * 100)
        self.assertEqual(
            compare(before, before | dict(plans=0, resolutions=1, p95=18), 5), ["resolutions", "p95"]
        )
        with self.assertRaises(ValueError):
            compare(before, before | dict(n=1), 5)

    async def test_modal_menu_preserves_independent_checks_and_outcome(self):
        result = await measure("menu", 0, 0)
        self.assertTrue(result["passed"], result)
        self.assertEqual((result["inputs"], result["changes"], result["unrelated"]), (2, 1, 0))
        self.assertEqual((result["decisions"], result["plans"], result["resolutions"]), (4, 0, 0))


class PreparedReview(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.metric = Mock()
        self.config = config()
        self.config.decision.images = True
        self.local = LocalChoices(None, self.config.decision, 1, self.metric, 0.82)
        self.local.delay = 0

    async def ask(self, image):
        return await self.local.ask({}, {"pick": {"criteria": {"a0": "Match", "none": "None"}}}, image)

    async def test_normalization_only_matches_the_exact_image_once(self):
        with await prepare_review(SCREENS[0]):
            await self.ask(SCREENS[1])
            self.assertNotIn(call("review_image_reused", 1), self.metric.call_args_list)
            await self.ask(SCREENS[0])
            await self.ask(SCREENS[0])
        await self.ask(SCREENS[0])
        self.assertEqual(self.metric.call_args_list.count(call("review_image_reused", 1)), 1)
        self.assertEqual(self.metric.call_args_list.count(call("decision_visual", 1)), 4)

    async def test_child_cannot_keep_a_cancelled_turns_image(self):
        gate = asyncio.Event()

        async def late():
            await gate.wait()
            await self.ask(SCREENS[0])

        with await prepare_review(SCREENS[0]):
            job = asyncio.create_task(late())
        gate.set()
        await job
        self.assertNotIn(call("review_image_reused", 1), self.metric.call_args_list)

    async def test_partial_only_sends_text_then_discards_a_repainted_preview(self):
        policy = DesktopModels(self.config, self.metric)
        policy._decision = self.local
        self.local.delay = 0.04
        output = []
        session = Session(policy, output.append)
        self.addAsyncCleanup(session.close)

        def send(event, **fields):
            session.accept(dict(epoch=1, event=event, **fields))

        send("control", mode="start", control=True, continuous=True, apps=["chrome"])
        send("frame", app="example", window="w", seq=1, image=generated(210))
        send("controls", window="w", seq=1, items=[PARENT])
        session.intents.delay = 0
        session.intents.prepare("Convert the document")
        await asyncio.wait_for(session.jobs["intent"], 2)
        self.metric.assert_any_call("review_image_started", 1)
        self.metric.assert_any_call("decision_structured", 1)
        self.assertNotIn(call("decision_visual", 1), self.metric.call_args_list)
        self.assertFalse(any(event["event"] == "action" for event in output))
        send("frame", app="example", window="w", seq=2, image=SCREENS[0])
        send("controls", window="w", seq=2, items=[PARENT])
        _, _, direct = await session.intents.resolve_turn("Convert the document", "speech")
        self.metric.assert_any_call("intent_invalidated", 1)
        self.assertIsNone(direct.prepared_review)

    async def test_bad_or_unfinished_preview_does_not_delay_or_escalate_intent(self):
        policy = DesktopModels(self.config, self.metric)
        policy._decision = self.local
        session = Session(policy, lambda _: None)
        self.addAsyncCleanup(session.close)
        session.accept(
            dict(event="control", epoch=1, mode="start", control=True, continuous=True, apps=["chrome"])
        )
        session.accept(dict(event="frame", epoch=1, app="example", window="w", seq=1, image="a" * 66000))
        session.accept(dict(event="controls", epoch=1, window="w", seq=1, items=[PARENT]))
        self.local.delay = 0.02

        async def blocked(_):
            await asyncio.Event().wait()

        for prepare in (prepare_review, blocked):
            session.intents.prepare_review = prepare
            intent, _, direct = await asyncio.wait_for(
                session.intents.resolve_turn("Convert the document", "typed"), 1
            )
            self.assertEqual(intent, "command")
            self.assertIsNone(direct.prepared_review)
        self.assertNotIn(call("reasoning_escalation", 1), self.metric.call_args_list)


class ModalChecks(unittest.IsolatedAsyncioTestCase):
    async def test_only_bounded_enabled_modal_menus_share_scope_and_safety(self):
        frame = Frame(1, "w", "example", SCREENS[1], time.monotonic())
        for count, modal, enabled, expected in (
            (5, True, True, True),
            (6, True, True, True),
            (7, True, True, False),
            (5, False, True, False),
            (5, True, None, False),
        ):
            with self.subTest(count=count, modal=modal, enabled=enabled):
                items = [
                    dict(DIALOG, id=str(i + 1) * 16, label=f"Option {i}", enabled=enabled, modal=modal)
                    for i in range(count)
                ]
                desk = Mock(frame=frame, controls=items, visible_controls=AsyncMock())
                work = Mock(desktop=desk, visual_decisions=True, models=AsyncMock())
                state = dict(
                    current_request="Continue",
                    verify_outcome=True,
                    navigation_progress="activated_button",
                    new_buttons=[c["id"] for c in items],
                )
                goal = TurnGoal(attempted=[dict(op="press", id=PARENT["id"])])
                work.models.ask.return_value = {"next_button": "plan"}
                self.assertIsNone(await next_button(work, state, items, goal))
                questions = work.models.ask.await_args.args[1]
                for i in range(count):
                    self.assertEqual(f"check_b{i}" in questions, expected)
                    self.assertEqual(f"scope_b{i}" in questions, expected)
                if expected:
                    work.models.ask.return_value = dict(
                        next_button="b4", after_press="inspect", check_b4="deny", scope_b4="routine"
                    )
                    with self.assertRaises(PolicyDenied):
                        await next_button(work, state, items, goal)
                    desk.dispatch.assert_not_called()
