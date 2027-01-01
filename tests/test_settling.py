"""Post-input screen evidence. Race cases adapted from Freefall's tests/test_settle_race.py.

See mac/Resources/Freefall-LICENSE.txt. All frames, decisions and receipts are synthetic.
"""

import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.adapters.desktop import NativeDesktop
from doppio.core.workflows.navigation import ready_page
from doppio.core.workflows.observation import Observation as ReviewedView
from doppio.core.workflows.observation import read_current
from doppio.domain.decisions import ButtonNotPosted, Rejected, UnverifiedReaction
from doppio.domain.events import MESSAGES, Controls, Observation, Receipt
from doppio.runtime import Session
from tests.test_backend import config, plan


class TimingContract(unittest.TestCase):
    def test_strict_native_clock(self):
        for payload, field in (
            (dict(event="frame", app="test", window="w", image="x", seq=1), "captured_at_ns"),
            (dict(event="receipt", id="r", result="ok"), "posted_at_ns"),
        ):
            record = dict(payload, epoch=1)
            self.assertIsNone(getattr(MESSAGES.validate_python(record), field))
            value = 2**53 + 1
            self.assertEqual(getattr(MESSAGES.validate_python({**record, field: value}), field), value)
            for invalid in [True, 0, -1, 1.5, "1", 2**63]:
                with self.subTest(field=field, value=invalid), self.assertRaises(ValidationError):
                    MESSAGES.validate_python({**record, field: invalid})


class SettleRaces(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.policy = AsyncMock()
        self.policy.config = config()
        self.policy.metric = Mock()
        self.policy.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.session = Session(self.policy, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True)
        self.session.settings = replace(self.session.settings, pace=0)
        self.frame(1, "before", 100)

    def send(self, event, **payload):
        self.session.accept(dict(event=event, epoch=1, **payload))

    def frame(self, seq, image, captured=None, app="test", window="w"):
        self.send("frame", seq=seq, image=image, app=app, window=window, captured_at_ns=captured)

    def output(self, event):
        return [e for e in self.events if e["event"] == event]

    async def drain(self):
        for _ in range(8):
            await asyncio.sleep(0)

    async def test_page_ready_wakes_on_current_scan_without_advancing_frame_waiters(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        frame = Observation(
            event="frame", epoch=1, seq=1, window="w", app="com.google.Chrome", image="a"
        )
        desktop.observe(frame)
        work = Mock(desktop=desktop)
        pending = asyncio.create_task(ready_page(work, desktop.frame))
        heartbeat = asyncio.create_task(desktop.next_frame(1, "w"))
        self.addAsyncCleanup(self.cancel_pending, pending, heartbeat)
        await self.drain()
        desktop.observe(frame.model_copy(update=dict(seq=2, image="b")))
        await self.drain()
        self.assertEqual((await heartbeat).seq, 2)
        strict = asyncio.create_task(desktop.next_frame(2, "w"))
        self.addAsyncCleanup(self.cancel_pending, strict)
        button = dict(role="AXButton", label="Start", id="a" * 16)
        for seq, items in [(1, [button]), (2, [])]:
            desktop.labels(Controls(event="controls", epoch=1, window="w", seq=seq, items=items))
            await self.drain()
            self.assertFalse(pending.done())
        desktop.labels(Controls(event="controls", epoch=1, window="w", seq=2, items=[button]))
        await self.drain()
        self.assertTrue(pending.done())
        self.assertEqual((await pending).image, "b")
        self.assertFalse(strict.done())

    @staticmethod
    async def cancel_pending(*tasks):
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    async def test_native_post_intervals_are_per_turn_and_exclude_receipt_delivery_time(self):
        async def post(timestamp):
            work = self.session.start(
                "work", self.session.desktop.dispatch({"op": "key", "key": "left"}, self.session.frame)
            )
            await self.drain()
            self.send("receipt", id=self.output("action")[-1]["id"], result="ok", posted_at_ns=timestamp)
            await work

        await post(1_000_000_000)
        await post(3_125_000_000)
        self.send("cancel")
        await post(7_000_000_000)
        self.assertEqual(
            [
                call.args[1]
                for call in self.policy.metric.call_args_list
                if call.args[0] == "input_gap_ms"
            ],
            [2125],
        )

    async def test_obsolete_reads_cancel_only_on_new_evidence(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        frame = Observation(event="frame", epoch=1, seq=1, window="w", app="test", image="a")
        desktop.observe(frame)
        controls = [dict(id=letter * 16, label=letter, role="AXButton") for letter in "ab"]

        def scan(seq, items):
            desktop.labels(Controls(event="controls", epoch=1, window="w", seq=seq, items=items))

        scan(1, controls)
        changed = desktop.invalidated
        desktop.observe(frame.model_copy(update={"seq": 2, "image": ""}))
        scan(2, controls[::-1])
        self.assertFalse(changed.is_set())
        desktop.observe(frame.model_copy(update={"seq": 3}))
        scan(3, controls)
        self.assertFalse(changed.is_set())
        stopped = asyncio.Event()

        async def read():
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        pending = asyncio.create_task(read_current(desktop, read()))
        await self.drain()
        scan(3, [controls[0], dict(controls[1], enabled=False)])
        self.assertIsNone(await asyncio.wait_for(pending, 1))
        self.assertTrue(stopped.is_set())
        self.assertTrue(changed.is_set())
        desktop.metric.assert_any_call("review_superseded", 1)
        changed = desktop.invalidated
        desktop.observe(frame.model_copy(update={"seq": 4, "image": "b"}))
        self.assertTrue(changed.is_set())
        changed = desktop.invalidated
        desktop.revoke()
        self.assertTrue(changed.is_set())

    async def test_incomplete_scan_retires_review_even_if_identical_controls_return(self):
        desktop = self.session.desktop
        items = [dict(id="a" * 16, role="AXButton", label="Next", modal=True, enabled=True)]
        self.send("controls", window="w", seq=1, items=items)
        revision = desktop.control_revision
        self.assertTrue(desktop.modal_active)
        pending = asyncio.create_task(read_current(desktop, asyncio.sleep(5, result={"safe": "allow"})))
        await self.drain()
        self.frame(2, "")
        self.send("controls", window="w", seq=2, items=[], incomplete=True)
        self.assertFalse(desktop.modal_active)
        self.assertTrue(desktop.frame.controls_incomplete)
        self.assertGreater(desktop.control_revision, revision)
        self.frame(3, "")
        self.send("controls", window="w", seq=3, items=items)
        self.assertTrue(desktop.modal_active)
        self.assertFalse(desktop.frame.controls_incomplete)
        self.assertIsNone(await asyncio.wait_for(pending, 1))

    async def test_concurrent_completed_denial_survives_invalidation(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)

        async def deny():
            desktop.revoke()
            return {"safe": "deny"}

        self.assertEqual(await read_current(desktop, deny()), {"safe": "deny"})
        desktop.metric.assert_not_called()

    async def test_only_explicit_native_negative_button_preflight_is_recoverable(self):
        for result, posted, routine in [
            ("View changed before dispatch", None, True),
            ("View changed before dispatch", 10, True),
            ("View changed before dispatch", None, False),
            ("Text target unavailable before input", None, True),
            ("Control activation unconfirmed", None, True),
        ]:
            sent = []
            desktop = NativeDesktop(
                lambda _, sent=sent, **data: sent.append(data), Mock(), Mock(), lambda: True
            )
            desktop.observe(
                Observation(event="frame", epoch=1, seq=1, window="w", app="test", image="a")
            )
            action = {"op": "press", "id": "a" * 16}
            task = asyncio.create_task(desktop.dispatch(action, desktop.frame, routine=routine))
            await self.drain()
            desktop.receive(
                Receipt(event="receipt", epoch=1, id=sent[0]["id"], result=result, posted_at_ns=posted)
            )
            with self.assertRaises(Rejected) as err:
                await task
            self.assertEqual(
                isinstance(err.exception, ButtonNotPosted),
                result == "View changed before dispatch" and posted is None and routine,
            )

    async def test_result_recheck_shares_one_budget_with_the_latest_scan(self):
        metric = Mock()
        desktop = NativeDesktop(Mock(), metric, Mock(), lambda: True)
        frame = Observation(event="frame", epoch=1, seq=1, window="w", app="test", image="changed")
        desktop.observe(frame)
        labels = Controls(event="controls", epoch=1, window="w", seq=1, items=[])
        desktop.labels(labels)
        with self.assertRaises(UnverifiedReaction):
            await desktop.visible_controls(budget=0.01, quiet=1)
        metric.assert_any_call("goal_unsettled", 1)
        desktop.emit.assert_not_called()

    async def test_new_prompt_waits_for_a_stable_scan_and_ignores_heartbeats(self):
        desk = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        frame = Observation(event="frame", epoch=1, seq=1, window="w", app="test", image="opening")

        def scan(n, label):
            desk.labels(
                Controls(
                    event="controls",
                    epoch=1,
                    window="w",
                    seq=n,
                    items=[dict(role="AXButton", id="d" * 16, label=label, enabled=True, modal=True)],
                )
            )

        desk.observe(frame)
        scan(1, "Initial")
        wait = asyncio.create_task(
            desk.visible_controls(after_buttons={"a" * 16}, quiet=0.04, budget=0.4)
        )
        await asyncio.sleep(0)
        self.assertFalse(wait.done())
        desk.observe(frame.model_copy(update=dict(seq=2, image="ready")))
        await asyncio.sleep(0.06)
        self.assertFalse(wait.done())
        scan(2, "Confirm")
        desk.observe(frame.model_copy(update=dict(seq=3, image="")))
        await wait
        self.assertEqual([c["label"] for c in desk.controls], ["Confirm"])
        desk.metric.assert_not_called()
        desk.emit.assert_not_called()
        desk.observe(frame.model_copy(update=dict(seq=4, image="repainting")))
        scan(4, "Confirm")
        with self.assertRaises(UnverifiedReaction):
            await desk.visible_controls(after_buttons=set(), quiet=1, budget=0.01)
        desk.metric.assert_any_call("goal_unsettled", 1)
        desk.emit.assert_not_called()

    async def test_result_recheck_follows_a_repaint_and_ignores_heartbeats(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        frame = Observation(event="frame", epoch=1, seq=1, window="w", app="test", image="changed")
        desktop.observe(frame)
        waiting = asyncio.create_task(desktop.visible_controls(budget=0.5, quiet=0.02))
        await asyncio.sleep(0)
        desktop.observe(frame.model_copy(update=dict(seq=2, image="final")))
        desktop.labels(Controls(event="controls", epoch=1, window="w", seq=2, items=[]))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        desktop.observe(frame.model_copy(update=dict(seq=3, image="")))
        await waiting
        self.assertEqual(desktop.frame.image, "final")
        self.assertNotIn("scan_timeout", [call.args[0] for call in desktop.metric.call_args_list])
        desktop.emit.assert_not_called()

    async def start(self, first=None, *, more=True):
        first = first or plan("click", x=0.1, y=0.2)
        first.more = more
        self.policy.reason.side_effect = [first, plan()]
        self.send("say", text="Continue")
        await self.drain()
        (action,) = self.output("action")
        self.token = action["id"]

    def ack(self, posted=200, result="ok"):
        self.send("receipt", id=self.token, result=result, posted_at_ns=posted)

    async def assert_waiting(self):
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertIn("work", self.session.jobs)
        self.assertFalse(self.output("error"))

    async def assert_planned_on(self, image):
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(self.policy.reason.await_args.args[1], image)
        self.assertEqual(len(self.output("action")), 1)
        self.assertFalse(self.output("error"))

    async def test_changed_frame_beats_receipt_and_needs_no_heartbeat(self):
        await self.start()
        self.frame(2, "after", 201)
        await self.assert_waiting()
        self.ack()
        await self.assert_planned_on("after")

    async def test_modal_that_arrives_during_planning_does_not_need_another_transition(self):
        self.send("controls", window="w", seq=1, items=[])

        async def reason(state, image, **kwargs):
            if image == "before":
                self.frame(2, "dialog", 200)
                button = dict(id="a" * 16, role="AXButton", label="Next", enabled=True, modal=True)
                self.send("controls", window="w", seq=2, items=[button])
                waiting = plan("wait", ms=5000, until={"kind": "modal_changed"})
                waiting.more = True
                return waiting
            return plan()

        self.policy.reason.side_effect = reason
        self.send("say", text="Wait for the dialog")
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 2)
        state, image = self.policy.reason.await_args.args
        self.assertEqual((state.get("wait_result"), image), ("observed", "dialog"))
        self.assertFalse(self.output("action") or self.output("error"))

    async def test_only_relative_native_capture_time_reaches_the_next_planner(self):
        await self.start()
        self.frame(2, "after", 138_000_300)
        self.frame(3, "")
        self.ack()
        await self.assert_planned_on("after")
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["capture_after_input_ms"], 138)
        self.assertNotIn("posted_at_ns", state)
        self.assertNotIn("captured_at_ns", state)
        self.assertNotIn("capture_after_input_ms", self.policy.reason.await_args_list[0].args[0])

    async def test_heartbeats_preserve_the_capture_that_changed(self):
        await self.start()
        self.frame(2, "after", 201)
        for seq in range(3, 40):
            self.frame(seq, "")
        self.ack()
        await self.assert_planned_on("after")
        self.assertEqual(self.session.frame.captured_at_ns, 201)

    async def test_late_pre_input_equal_time_and_unstamped_frames_never_release(self):
        await self.start(plan("key", key="enter"))
        self.ack()
        await self.assert_waiting()
        self.frame(2, "stale", 199)
        self.frame(3, "", 999)
        self.assertEqual(self.session.frame.captured_at_ns, 199)
        await self.assert_waiting()
        self.frame(4, "tie", 200)
        await self.assert_waiting()
        self.frame(5, "unknown")
        await self.assert_waiting()
        self.frame(6, "after", 201)
        await self.assert_planned_on("after")

    async def test_intermediate_typing_frame_does_not_cover_the_last_key_up(self):
        await self.start(plan("type", text="abcdefghij"))
        self.frame(2, "partial", 150)
        self.ack()
        self.frame(3, "")
        await self.assert_waiting()
        self.frame(4, "complete", 220)
        await self.assert_planned_on("complete")

    async def test_legacy_client_uses_arrival_at_receipt_and_a_distinct_change(self):
        await self.start()
        self.frame(2, "early")
        self.ack(None)
        self.frame(3, "")
        await self.assert_waiting()
        self.frame(4, "early")
        await self.assert_waiting()
        self.frame(5, "later")
        await self.assert_planned_on("later")

    async def test_legacy_frame_after_receipt_in_same_loop_tick_counts(self):
        await self.start()
        self.ack(None)
        self.frame(2, "later")
        await self.assert_planned_on("later")

    async def test_unchanged_or_reverted_view_does_not_count(self):
        await self.start()
        self.frame(2, "temporary", 210)
        self.frame(3, "before", 220)
        self.ack()
        await self.assert_waiting()
        self.frame(4, "after", 230)
        await self.assert_planned_on("after")

    async def test_duplicate_receipt_cannot_move_input_time_backward(self):
        await self.start()
        self.ack()
        self.ack(101)
        self.frame(2, "old", 160)
        await self.assert_waiting()
        self.frame(3, "new", 250)
        await self.assert_planned_on("new")

    async def test_post_cannot_precede_the_reviewed_image(self):
        await self.start()
        self.frame(2, "after", 250)
        self.ack(99)
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertIn("Inconsistent", self.output("error")[0]["message"])

    async def test_failed_receipt_overrides_early_change(self):
        await self.start()
        self.frame(2, "after", 250)
        self.ack(result="Declined or expired")
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertFalse(self.session.history)
        self.assertTrue(self.output("error"))

    async def test_review_pixel_rejection_is_diagnosed_and_never_retried(self):
        await self.start()
        self.ack(posted=None, result="Review image changed")
        await self.drain()
        self.policy.metric.assert_any_call("review_image", 1)
        self.policy.metric.assert_any_call("receipt_stale", 1)
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertTrue(self.output("error"))

    async def test_text_binding_reason_preserves_aggregate_and_stops(self):
        await self.start()
        self.ack(posted=None, result="Text focus unavailable")
        await self.drain()
        self.policy.metric.assert_any_call("text_focus", 1)
        self.policy.metric.assert_any_call("text_unavailable", 1)
        self.assertEqual(len(self.output("action")), 1)
        self.assertTrue(self.output("error"))

    async def test_style_failure_is_distinct_from_editor_focus_and_never_repeats(self):
        await self.start()
        self.ack(posted=None, result="Style state unavailable")
        await self.drain()
        self.policy.metric.assert_any_call("style_unavailable", 1)
        self.policy.metric.assert_any_call("text_unavailable", 1)
        self.assertEqual(len(self.output("action")), 1)

    async def test_focus_detail_preserves_aggregate_and_does_not_replay(self):
        await self.start()
        self.ack(posted=None, result="Text focus other application")
        await self.drain()
        for metric in (
            "text_focus_foreign",
            "text_focus_conflict",
            "text_unavailable",
            "receipt_failed",
        ):
            self.policy.metric.assert_any_call(metric, 1)
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertTrue(self.output("error"))

    async def test_modal_scan_can_wake_settling_only_on_fresh_enabled_controls(self):
        sent = []
        desktop = NativeDesktop(lambda _, **data: sent.append(data), Mock(), Mock(), lambda: True)
        first = Observation(
            event="frame", epoch=1, seq=1, window="w", app="test", image="a", captured_at_ns=100
        )
        desktop.observe(first)
        before = desktop.frame
        task = asyncio.create_task(desktop.dispatch({"op": "click", "x": 0.4, "y": 0.5}, before))
        await self.drain()
        desktop.receive(
            Receipt(event="receipt", id=sent[0]["id"], epoch=1, result="ok", posted_at_ns=200)
        )
        await task
        desktop.observe(first.model_copy(update=dict(seq=2, image="prompt", captured_at_ns=220)))
        waiting = asyncio.create_task(
            desktop.settle(before, quiet=3, watch_dialog=True, response_budget=1)
        )
        await self.drain()
        for seq, enabled, modal in [
            (1, True, True),
            (None, True, True),
            (2, False, True),
            (2, True, False),
            (2, True, True),
        ]:
            self.assertFalse(waiting.done())
            desktop.labels(
                Controls(
                    event="controls",
                    epoch=1,
                    window="w",
                    seq=seq,
                    items=[
                        dict(role="AXButton", label="Accept", id="e" * 16, enabled=enabled, modal=modal)
                    ],
                )
            )
            await self.drain()
        self.assertEqual((await waiting).image, "prompt")
        desktop.metric.assert_any_call("dialog_ready", 1)
        self.assertEqual(len(sent), 1)

    async def test_observation_ignores_heartbeat_but_expires_after_reverted_controls_or_pixels(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        first = Observation(
            event="frame", epoch=1, seq=1, window="w", app="test", image="a", captured_at_ns=100
        )
        desktop.observe(first)
        button = dict(role="AXButton", label="Export", id="e" * 16)

        def labels(seq, items):
            desktop.labels(Controls(event="controls", epoch=1, window="w", seq=seq, items=items))

        labels(1, [button])
        binding = ReviewedView.capture(desktop, desktop.frame)
        desktop.observe(first.model_copy(update=dict(seq=2, image="")))
        labels(2, [button])
        self.assertTrue(binding.current(desktop))
        labels(2, [button | {"modal": True}])
        labels(2, [button])
        self.assertFalse(binding.current(desktop))
        latest = ReviewedView.capture(desktop, desktop.frame)
        for n, image in ((3, "b"), (4, "a")):
            desktop.observe(first.model_copy(update=dict(seq=n, image=image, captured_at_ns=n * 100)))
            labels(n, [button])
        self.assertFalse(latest.current(desktop))
        self.assertTrue(latest.current(desktop, transition=True))
        desktop.reset()
        self.assertFalse(latest.current(desktop, transition=True))

    async def test_outcome_wait_tracks_the_last_distinct_paint_and_rechecks_ownership(self):
        for mode in ("stable", "return", "revoked"):
            sent = []
            desktop = NativeDesktop(
                lambda _, sent=sent, **data: sent.append(data), Mock(), Mock(), lambda: True
            )
            first = Observation(
                event="frame", epoch=1, seq=1, app="test", window="w", image="before", captured_at_ns=100
            )
            desktop.observe(first)
            before = desktop.frame
            task = asyncio.create_task(desktop.dispatch({"op": "key", "key": "v"}, before))
            await self.drain()
            desktop.receive(
                Receipt(event="receipt", id=sent[0]["id"], epoch=1, result="ok", posted_at_ns=200)
            )
            await task
            desktop.observe(first.model_copy(update=dict(seq=2, image="transition", captured_at_ns=210)))
            waiting = asyncio.create_task(desktop.settle(before, quiet=0.035, response_budget=0.25))
            await self.drain()
            self.assertFalse(waiting.done())
            if mode == "return":
                desktop.observe(first.model_copy(update=dict(seq=3, window="other", image="different")))
            if mode == "revoked":
                desktop.revoke()
            desktop.observe(first.model_copy(update=dict(seq=4, image="finished", captured_at_ns=250)))
            desktop.observe(first.model_copy(update=dict(seq=5, image="", captured_at_ns=300)))
            if mode == "stable":
                frame = await waiting
                self.assertEqual((frame.image, frame.captured_at_ns), ("finished", 250))
            else:
                with self.assertRaises(Rejected):
                    await waiting
            self.assertEqual(len(sent), 1)

    async def test_window_switch_and_back_invalidates_ordinary_click(self):
        await self.start()
        self.frame(2, "other", 210, window="other")
        self.frame(3, "after", 230)
        self.ack()
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertEqual(len(self.output("action")), 1)
        self.assertTrue(self.output("reply"))
        self.assertFalse(self.output("question") or self.output("error"))

    async def test_takeover_while_waiting_does_not_resume(self):
        await self.start()
        self.ack()
        await self.assert_waiting()
        self.send("takeover", serial=1)
        self.frame(2, "late", 230)
        await self.drain()
        self.assertNotIn("work", self.session.jobs)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertFalse(self.session.desktop.timed_input)
        self.assertTrue(self.session.spans[-1]["unconfirmed_operation"])
        self.assertFalse(self.output("error"))

    async def test_speech_during_pacing_preserves_uncertainty_and_cancels(self):
        self.session.settings = replace(self.session.settings, pace=0.55)
        await self.start()
        self.frame(2, "after", 230)
        self.ack()
        await self.assert_waiting()
        self.session.heard("start", "")
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertNotIn("work", self.session.jobs)
        self.assertTrue(self.session.spans[-1]["unconfirmed_operation"])
        self.assertFalse(self.session.desktop.awaiting_evidence)
        self.assertNotIn("settle_ms", [c.args[0] for c in self.policy.metric.call_args_list])

    async def test_typed_correction_supersedes_settling(self):
        await self.start()
        self.ack()
        await self.assert_waiting()
        self.send("say", text="Stop here")
        await self.drain()
        self.assertTrue(self.session.spans[-2]["unconfirmed_operation"])
        self.assertEqual(len(self.output("action")), 1)
        self.assertFalse(self.session.desktop.awaiting_evidence)

    async def test_new_epoch_drops_timing_and_waiters(self):
        await self.start()
        self.ack()
        await self.assert_waiting()
        self.session.accept(dict(event="control", epoch=2, mode="start", control=True))
        self.frame(3, "prior epoch", 300)
        await self.drain()
        self.assertIsNone(self.session.frame)
        self.assertFalse(self.session.desktop.timed_input)
        self.assertEqual(self.policy.reason.await_count, 1)

    async def test_open_requires_registered_app_and_chrome_requires_changed_pixels(self):
        await self.start(plan("open", target="excalidraw"))
        self.ack()
        self.frame(2, "other app", 210)
        await self.assert_waiting()
        self.frame(3, "before", 220, app="com.google.Chrome")
        await self.assert_waiting()
        self.frame(4, "canvas", 240, app="com.google.Chrome")
        await self.assert_planned_on("canvas")

    async def test_application_launch_can_change_windows_but_not_destinations(self):
        await self.start(plan("open", target="notes"))
        self.frame(2, "wrong", 240, app="other", window="other")
        self.ack()
        await self.assert_waiting()
        self.frame(3, "notes", 280, app="com.apple.Notes", window="new")
        await self.assert_planned_on("notes")

    async def test_delegated_move_cannot_use_a_stale_board(self):
        await self.start(plan("play", directions=["up", "left"], interval_ms=60), more=False)
        self.ack(None)  # Only the lease has been granted.
        self.frame(2, "board", 120)
        await self.drain()
        self.token = self.output("action")[1]["id"]
        self.ack()
        self.frame(3, "old board", 190)
        await asyncio.sleep(0.09)
        self.assertEqual(len(self.output("action")), 2)
        self.frame(4, "new board", 260)
        await self.drain()
        self.assertEqual(self.output("action")[2]["seq"], 4)

    async def test_terminal_click_checks_reaction_without_another_decision(self):
        await self.start(more=False)
        self.ack()
        self.frame(2, "before", 230)
        await self.assert_waiting()
        self.frame(3, "new", 240)
        await self.drain()
        self.assertNotIn("work", self.session.jobs)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertFalse(self.output("error"))

    async def test_verified_field_focus_needs_live_same_window_but_no_pixel_change(self):
        self.frame(2, "before", 120, app="com.google.Chrome")
        await self.start(more=False)
        self.send("receipt", id=self.token, result="ok", posted_at_ns=200, focus_verified=True)
        await self.assert_waiting()
        self.frame(3, "", app="com.google.Chrome")
        await self.drain()
        self.assertNotIn("work", self.session.jobs)
        self.assertFalse(self.output("error"))

    async def test_only_an_already_verified_range_can_skip_a_repaint_for_styling(self):
        for posted, info, require_change, eligible in [
            (None, "Exact selection verified.", False, True),
            (200, "Exact selection verified.", False, False),
            (None, "Exact selection verified.", True, False),
            (None, "Text selected", False, False),
        ]:
            sent = []
            desktop = NativeDesktop(
                lambda _, sent=sent, **data: sent.append(data), Mock(), Mock(), lambda: True
            )
            frame = Observation(
                event="frame", epoch=1, seq=1, app="editor", window="a", image="reviewed"
            )
            desktop.observe(frame)
            before = desktop.frame
            task = asyncio.create_task(desktop.dispatch({"op": "select_text", "text": "Orbit"}, before))
            await self.drain()
            desktop.receive(
                Receipt(
                    event="receipt",
                    id=sent[0]["id"],
                    epoch=1,
                    result="ok",
                    posted_at_ns=posted,
                    info=info,
                )
            )
            await task
            desktop.observe(frame.model_copy(update={"seq": 2, "image": ""}))
            settle = desktop.settle(before, require_change=require_change, response_budget=0.01)
            if eligible:
                self.assertTrue(before.same_view(await settle))
            else:
                with self.assertRaises(Rejected):
                    await settle

    async def test_focus_readback_cannot_confirm_typing_or_another_application(self):
        for action, app in [
            ({"op": "type", "text": "test"}, "com.google.Chrome"),
            ({"op": "click", "button": "left"}, "sample.other"),
            ({"op": "click", "button": "double"}, "com.google.Chrome"),
        ]:
            sent = []
            desktop = NativeDesktop(
                lambda _, sent=sent, **data: sent.append(data), Mock(), Mock(), lambda: True
            )
            frame = Observation(event="frame", epoch=1, seq=1, app=app, window="a", image="before")
            desktop.observe(frame)
            task = asyncio.create_task(desktop.dispatch(action, desktop.frame))
            await self.drain()
            desktop.receive(
                Receipt(
                    event="receipt",
                    id=sent[0]["id"],
                    epoch=1,
                    result="ok",
                    posted_at_ns=200,
                    focus_verified=True,
                )
            )
            await task
            before = desktop.frame
            desktop.observe(frame.model_copy(update={"seq": 2, "image": ""}))
            with self.assertRaises(Rejected):
                await desktop.settle(before, response_budget=0.01)

    async def test_send_receipt_does_not_wait_for_or_claim_delivery(self):
        self.frame(2, "draft", 110, app="com.google.Chrome")
        await self.start(
            plan("send_visible", x=0.4, y=0.6, recipient="Test", subject="Test"), more=False
        )
        self.send("receipt", id=self.token, result="ok", posted_at_ns=200, info="Delivery unknown")
        await self.drain()
        self.assertNotIn("work", self.session.jobs)
        self.assertEqual(self.session.history[-1]["receipt"], "Delivery unknown")
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual(self.policy.reason.await_count, 1)

    async def test_pacing_is_respected_with_an_early_change(self):
        self.session.settings = replace(self.session.settings, pace=0.07)
        await self.start()
        self.frame(2, "after", 240)
        self.ack()
        await self.assert_waiting()
        await asyncio.wait_for(self.session.jobs["work"], 1)
        await self.assert_planned_on("after")
        timings = [c.args[1] for c in self.policy.metric.call_args_list if c.args[0] == "settle_ms"]
        self.assertGreaterEqual(timings[0], 65)

    async def test_timeout_is_bounded_and_never_replays_an_input(self):
        events = []
        metric = Mock()
        desktop = NativeDesktop(lambda event, **kw: events.append(kw), metric, Mock(), lambda: True)
        desktop.observe(Observation(event="frame", epoch=1, seq=1, app="x", window="a", image="one"))
        before = desktop.frame
        pending = asyncio.create_task(desktop.dispatch({"op": "key", "key": "enter"}, before))
        await asyncio.sleep(0)
        desktop.receive(
            Receipt(event="receipt", epoch=1, id=events[0]["id"], result="ok", posted_at_ns=200)
        )
        await pending
        with self.assertRaisesRegex(Rejected, "screen stream stalled"):
            await desktop.settle(before, response_budget=0.01)
        metric.assert_any_call("settle_no_frames", 1)
        metric.assert_any_call("settle_timeout", 1)
        self.assertFalse(desktop.timed_input)
        self.assertEqual(len(events), 1)
