"""Offline coverage for conditional waits, scene analysis and turn integration."""

import asyncio
import base64
import io
import unittest
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageDraw

from benchmark.perception import replay
from doppio.adapters.desktop import NativeDesktop
from doppio.core.attention import attend, regional_change, speech_attention
from doppio.core.evidence import intent_evidence, same_control
from doppio.domain.decisions import Rejected
from doppio.domain.events import Controls, Observation
from doppio.domain.perception import (
    ControlAvailable,
    HintsReady,
    ModalAppeared,
    ModalState,
    ScanCompleted,
    ScanStatus,
)
from doppio.runtime import Session
from doppio.services.tasks import manager
from doppio.services.tasks.monitoring import ReviewResult
from tests.test_backend import config, plan

FIRST = dict(id="1" * 16, role="AXButton", label="private title", enabled=True)
SECOND = dict(FIRST, id="2" * 16, label="second")
WINDOW = dict(key="3" * 16, name="private window", front=True)


def pixels(*, box=None, size=(180, 90), color="white"):
    image = Image.new("RGB", size, color)
    if box:
        ImageDraw.Draw(image).rectangle(box, fill="black")
    buf = io.BytesIO()
    image.save(buf, "PNG")
    return base64.b64encode(buf.getvalue()).decode("ascii")


class Trace(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        self.reader = self.desktop.perception
        self.frame(1, pixels())

    def frame(self, seq, image="", window="w", **kwargs):
        self.desktop.observe(
            Observation(
                event="frame", epoch=1, app="test", window=window, image=image, seq=seq, **kwargs
            )
        )

    def scan(self, seq, *items, **kwargs):
        self.desktop.labels(
            Controls(event="controls", epoch=1, window="w", seq=seq, items=list(items), **kwargs)
        )

    def wait(self, condition, after=None):
        return asyncio.create_task(
            self.reader.wait_for(condition, after=after, deadline=asyncio.get_running_loop().time() + 1)
        )

    async def test_offline_replay(self):
        report = await replay(3)
        self.assertTrue(report["passed"], report)
        self.assertEqual(report["scan_samples"], 3)

    def test_diff_tracks_ids_and_updates_without_exposing_labels_in_repr(self):
        self.scan(1, FIRST, SECOND)
        before = self.reader.snapshot()
        third = dict(SECOND, id="4" * 16)
        self.frame(2, windows=[WINDOW])
        self.scan(2, third, dict(FIRST, label="updated"))
        diff = self.reader.diff(before, self.reader.snapshot())
        self.assertTrue(diff.same_surface and diff.windows_changed and diff.focus_changed)
        self.assertFalse(diff.image_changed)
        self.assertEqual([c.id for c in diff.controls_added], [third["id"]])
        self.assertEqual([c.id for c in diff.controls_removed], [SECOND["id"]])
        self.assertEqual(
            [(a.label, b.label) for a, b in diff.controls_updated], [(FIRST["label"], "updated")]
        )
        self.assertNotIn("private", repr(diff))

    def test_incomparable_scans_never_invent_removals(self):
        self.scan(1, FIRST)
        before = self.reader.snapshot()
        for items, options in (
            ([], dict(partial=True)),
            ([FIRST, FIRST], {}),
            ([dict(FIRST, modal=True)], {}),
            ([], dict(incomplete=True)),
        ):
            self.scan(1, *items, **options)
            diff = self.reader.diff(before, self.reader.snapshot())
            self.assertFalse(diff.controls_comparable)
            self.assertFalse(diff.controls_removed)
        self.assertEqual(diff.scan_transition, (ScanStatus.COMPLETE, ScanStatus.INCOMPLETE))
        self.assertEqual(diff.modal_transition, (ModalState.ABSENT, ModalState.UNKNOWN))

    async def test_waits_ignore_heartbeats_duplicates_and_partial_controls(self):
        self.scan(1, FIRST)
        start = self.reader.snapshot()
        complete = self.wait(ScanCompleted(), start)
        target = self.wait(ControlAvailable(SECOND["id"]))
        await asyncio.sleep(0)
        self.frame(2)
        self.scan(2, FIRST)
        await asyncio.sleep(0)
        self.assertFalse(complete.done())
        self.scan(2, SECOND, partial=True)
        await self.wait(HintsReady())
        self.assertFalse(target.done())
        self.scan(2, SECOND, SECOND)
        self.assertTrue((await complete).controls_complete)
        self.assertFalse(target.done())
        self.scan(2, SECOND)
        self.assertEqual((await target).controls[0].id, SECOND["id"])

    async def test_modal_condition_requires_current_complete_evidence(self):
        task = self.wait(ModalAppeared())
        await asyncio.sleep(0)
        self.scan(1, dict(FIRST, modal=True))
        self.scan(1)
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.scan(1, dict(FIRST, modal=True, enabled=False))
        self.assertTrue((await task).modal_active)

    async def test_surface_round_trip_and_revoke_reject_waiters(self):
        start = self.reader.snapshot()
        wait = self.wait(ScanCompleted(), start)
        self.frame(2, "two", "other")
        self.frame(3, "one")
        self.scan(3, FIRST)
        with self.assertRaises(Rejected):
            await wait
        self.assertFalse(self.reader.diff(start, self.reader.snapshot()).same_surface)
        pending = self.wait(ModalAppeared())
        await asyncio.sleep(0)
        self.desktop.revoke()
        with self.assertRaises(Rejected):
            await pending

    async def test_deadline_and_cancellation_do_not_consume_other_waiters(self):
        with self.assertRaises(TimeoutError):
            await self.reader.wait_for(
                ScanCompleted(), deadline=asyncio.get_running_loop().time() + 0.01
            )
        a, b = self.wait(ScanCompleted()), self.wait(ScanCompleted())
        await asyncio.sleep(0)
        a.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await a
        self.scan(1)
        self.assertTrue((await b).controls_complete)

    def test_repaint_revalidation_cannot_use_partial_or_ambiguous_target(self):
        self.scan(1, FIRST)
        view = self.desktop.frame
        self.frame(2, "other")
        action = dict(op="press", id=FIRST["id"])
        self.scan(2, FIRST, partial=True)
        self.assertFalse(same_control(action, view, self.desktop.frame))
        self.scan(2, FIRST, dict(SECOND, label=FIRST["label"]))
        self.assertFalse(same_control(action, view, self.desktop.frame))
        self.scan(2, FIRST, SECOND)
        self.assertTrue(same_control(action, view, self.desktop.frame))

    def test_transient_workspace_change_invalidates_prefetch_even_after_commit(self):
        before = intent_evidence(self.reader.snapshot())
        self.frame(2, windows=[WINDOW])
        self.frame(3)
        self.desktop.revoke()
        self.assertNotEqual(before, intent_evidence(self.reader.snapshot()))

    async def test_fused_attention_contains_only_counts_and_regions(self):
        self.scan(1, FIRST)
        before = self.reader.snapshot()
        self.frame(2, pixels(box=(130, 4, 151, 19)), windows=[WINDOW])
        self.scan(2, FIRST, SECOND)
        item = await attend(self.reader, before, self.reader.snapshot())
        self.assertEqual(item.focus, "controls")
        hint = item.hint()
        self.assertEqual(hint["changed_regions"], ["top-right"])
        self.assertEqual(hint["visible_controls"], dict(added=1, removed=0, updated=0))
        for raw in ["private", FIRST["id"], self.desktop.frame.image]:
            self.assertNotIn(raw, str(hint))
        self.frame(3, windows=[WINDOW])
        self.assertTrue(item.current(self.reader))
        self.frame(4)
        self.frame(5, windows=[WINDOW])
        self.assertFalse(item.current(self.reader))

    def test_unknown_or_unaligned_images_have_no_location(self):
        original = pixels()
        for other in ("invalid", pixels(size=(10, 10)), pixels(size=(2100, 12)), "x" * 3_000_001):
            self.assertIsNone(regional_change(original, other))
        self.assertTrue(regional_change(original, pixels(color="black")).widespread)
        self.assertFalse(regional_change(original, original).regions)

    async def test_modal_and_history_gap_skip_image_processing(self):
        before = self.reader.snapshot()
        self.frame(2, "second")
        self.scan(2, dict(FIRST, modal=True))
        with patch("doppio.core.attention.regional_change") as decoder:
            item = await attend(self.reader, before, self.reader.snapshot())
            self.assertEqual(item.focus, "dialog")
            for seq in range(3, 72):
                self.frame(seq, str(seq))
                self.scan(seq)
            item = await attend(self.reader, before, self.reader.snapshot())
            self.assertFalse(item.changes)
            self.assertIsNone(speech_attention(self.reader, before.revision))
            decoder.assert_not_called()

    async def test_late_visual_analysis_is_discarded(self):
        before = self.reader.snapshot()
        self.frame(2, "two")

        async def late(*args):
            self.desktop.revoke()

        with patch("doppio.core.attention.asyncio.to_thread", side_effect=late):
            with self.assertRaises(Rejected):
                await attend(self.reader, before, self.reader.snapshot())

    def test_speech_does_not_join_unrelated_surfaces(self):
        before = self.reader.snapshot()
        self.frame(2, "other", "other")
        self.frame(3, "back")
        self.assertIsNone(speech_attention(self.reader, before.revision))


class Integration(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.policy = AsyncMock()
        self.policy.ask.return_value = {"intent": "command"}
        self.policy.reason.return_value = plan()
        self.policy.select.side_effect = lambda p, *_: p.alternatives[0]
        self.policy.metric = Mock()
        self.policy.config = config()
        self.policy.config.runtime.proactive_seconds = 0.025
        self.events = []
        self.session = Session(self.policy, self.events.append)
        self.addAsyncCleanup(self.session.close)

    def send(self, event, **fields):
        self.session.accept(dict(event=event, epoch=1, **fields))

    def frame(self, seq, image, **fields):
        self.send("frame", seq=seq, image=image, app="test", window="w", **fields)

    async def test_committed_speech_gets_current_categories_only_once(self):
        self.send("control", mode="start")
        self.frame(1, "first")
        self.session.heard("start", "")
        self.frame(2, "second")
        self.session.heard("final", "Explain this view")
        await self.session.jobs["work"]
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["scene_attention"]["during_speech"], ["image_changed"])
        self.assertEqual(self.policy.reason.await_args.args[1], "second")
        self.send("say", text="Explain this view")
        await self.session.jobs["work"]
        self.assertNotIn("scene_attention", self.policy.reason.await_args.args[0])
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_second_planning_step_uses_current_image_and_local_change(self):
        self.send("control", mode="start", control=True)
        self.frame(1, pixels())
        second = pixels(box=(70, 35, 90, 52))
        first_plan = plan("wait", ms=40).model_copy(update={"more": True})
        self.policy.reason.side_effect = [first_plan, plan()]

        def choose(proposal, *args):
            if proposal is first_plan:
                asyncio.get_running_loop().call_soon(self.frame, 2, second)
            return proposal.alternatives[0]

        self.policy.select.side_effect = choose
        self.send("say", text="Check again after the view updates")
        await self.session.jobs["work"]
        self.assertEqual(self.policy.reason.await_count, 2)
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, second)
        self.assertEqual(state["scene_attention"]["changed_regions"], ["middle-center"])
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_late_scan_refreshes_planning_without_stale_attention(self):
        self.send("control", mode="start", control=True)
        self.frame(1, pixels())
        second = pixels(box=(70, 35, 90, 52))
        wait = plan("wait", ms=40).model_copy(update={"more": True})
        self.policy.reason.side_effect = [wait, plan()]

        def choose(proposal, *args):
            if proposal is wait:
                asyncio.get_running_loop().call_soon(self.frame, 2, second)
            return proposal.alternatives[0]

        async def scan(*args):
            self.send("controls", seq=2, window="w", items=[FIRST])
            return None

        self.policy.select.side_effect = choose
        with patch("doppio.core.attention.asyncio") as worker:
            worker.to_thread = AsyncMock(side_effect=scan)
            self.send("say", text="Check again after the view updates")
            await self.session.jobs["work"]
        worker.to_thread.assert_awaited_once()
        self.assertEqual(self.policy.reason.await_count, 2)
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, second)
        self.assertNotIn("scene_attention", state)
        self.assertEqual(state["controls"][0]["id"], FIRST["id"])
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_proactive_result_cannot_outlive_transient_workspace_change(self):
        self.send("control", mode="start", proactive=True)
        self.frame(1, pixels())
        started = asyncio.Event()

        async def stale(*args, **kwargs):
            self.frame(2, "", windows=[WINDOW])
            self.frame(3, "")
            started.set()
            return plan().model_copy(update={"say": "expired"})

        self.policy.reason.side_effect = stale
        await asyncio.wait_for(started.wait(), 1)
        await asyncio.sleep(0.07)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertFalse(any(e["event"] in {"reply", "action"} for e in self.events))

    async def test_stale_retry_preserves_scan_deferred_checklist(self):
        await self.check_stale_deferral()

    async def test_scan_recovery_does_not_replenish_stale_retry(self):
        await self.check_stale_deferral(stale_again=True)

    async def test_takeover_retires_deferred_retry(self):
        await self.check_stale_deferral(interrupt="takeover")

    async def test_surface_round_trip_retires_deferred_retry(self):
        await self.check_stale_deferral(interrupt="switch")

    async def test_watch_voted_during_stale_retry_is_not_repeated(self):
        await self.check_stale_deferral(watch=True)

    async def check_stale_deferral(self, *, interrupt=None, stale_again=False, watch=False):
        self.send("control", mode="start", proactive=True, control=True)
        self.frame(1, "result")
        self.send("controls", window="w", seq=1, items=[FIRST])
        task = self.session.tasks.create("Check the result", self.session.frame)
        task.set_subgoals(["Check the result"])
        task.status = "paused"
        if watch:
            self.session.tasks.create("Monitor a notice", self.session.frame, watch=True)

        results = asyncio.Queue()
        original = manager.review_pending

        async def record(*args, **kwargs):
            result = await original(*args, **kwargs)
            results.put_nowait(result)
            return result

        async def vote(state, questions, image):
            if self.policy.ask.await_count == 1:
                # Retire an in-flight answer without changing the pixels.
                self.frame(2, "")
                self.send("controls", window="w", seq=2, items=[], incomplete=True)
            elif "w0" in questions:
                self.assertNotIn("pending_goals", state)
                return {"w0": "no"}
            elif stale_again:
                self.frame(6, "", windows=[WINDOW])
                self.frame(7, "")
            return {"t0_progress": "done", "t0_g1": "visible", "w0": "no"}

        self.policy.ask.side_effect = vote
        with patch.object(manager, "review_pending", side_effect=record):
            self.assertIs(await asyncio.wait_for(results.get(), 1), ReviewResult.STALE)
            self.assertIs(await asyncio.wait_for(results.get(), 1), ReviewResult.DEFERRED)
            if interrupt == "takeover":
                self.send("takeover", serial=1)
            elif interrupt == "switch":
                self.send("frame", app="test", window="other", seq=3, image="other")
                self.frame(4, "result")
            self.frame(5, "")
            self.send("controls", window="w", seq=5, items=[FIRST])
            if not interrupt:
                expected = ReviewResult.STALE if stale_again else ReviewResult.APPLIED
                self.assertIs(await asyncio.wait_for(results.get(), 1), expected)
                self.assertNotIn("w0", self.policy.ask.await_args.args[1])
            await asyncio.sleep(0.13)
            self.assertTrue(results.empty())
            self.assertEqual(task.status, "paused" if interrupt or stale_again else "finished")
            self.assertEqual(self.policy.ask.await_count, 1 + int(watch) + int(not interrupt))
            self.policy.reason.assert_not_awaited()
            self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_idle_goal_waits_for_complete_scan_without_another_repaint(self):
        await self.check_deferred_goal()

    async def test_deferred_goal_does_not_repeat_a_negative_watch(self):
        await self.check_deferred_goal("no")

    async def test_deferred_goal_survives_a_completed_watch(self):
        await self.check_deferred_goal("yes")

    async def test_scan_deferral_keeps_one_stale_retry_for_goals_only(self):
        await self.check_deferred_goal("no", stale_once=True)

    async def check_deferred_goal(self, watch_vote=None, *, stale_once=False):
        self.send("control", mode="start", proactive=True, control=True)
        self.frame(1, "dialog")
        self.send("controls", window="w", seq=1, items=[dict(FIRST, modal=True)])
        self.frame(2, "result")
        task = self.session.tasks.create("Check the result", self.session.frame)
        task.set_subgoals(["Check the result"])
        task.status = "paused"
        if watch_vote:
            watch = self.session.tasks.create("Monitor a notice", self.session.frame, watch=True)
        reviewed = asyncio.Event()
        watched = asyncio.Event()

        async def vote(state, questions, image):
            if "w0" in questions:
                self.assertNotIn("pending_goals", state)
                watched.set()
                return {"w0": watch_vote}
            if stale_once and self.policy.ask.await_count == 2:
                self.frame(3, "", windows=[WINDOW])
                self.frame(4, "")
            else:
                reviewed.set()
            return {"t0_progress": "done", "t0_g1": "visible"}

        self.policy.ask.side_effect = vote
        self.send("controls", window="w", seq=2, items=[FIRST], partial=True)
        if watch_vote:
            await asyncio.wait_for(watched.wait(), 1)
            self.assertEqual(watch.status, "finished" if watch_vote == "yes" else "watching")
        await asyncio.sleep(0.15)
        self.assertEqual(self.policy.ask.await_count, int(bool(watch_vote)))
        self.assertEqual(task.status, "paused")
        self.send("controls", window="w", seq=2, items=[])
        await asyncio.wait_for(reviewed.wait(), 1)
        await asyncio.sleep(0.08)
        self.assertEqual(self.policy.ask.await_count, 1 + int(bool(watch_vote)) + int(stale_once))
        self.assertEqual(task.status, "finished")
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_idle_observer_prioritizes_local_change_without_extra_calls(self):
        self.send("control", mode="start", proactive=True)
        self.frame(1, pixels())

        calls = asyncio.Queue()

        async def report(*args, **kwargs):
            calls.put_nowait(None)
            return plan()

        self.policy.reason.side_effect = report
        await asyncio.wait_for(calls.get(), 1)
        second = pixels(box=(4, 70, 29, 79))
        self.frame(2, second)
        await asyncio.wait_for(calls.get(), 1)
        self.frame(3, "")
        await asyncio.sleep(0.08)
        self.assertEqual(self.policy.reason.await_count, 2)
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(state["scene_attention"]["changed_regions"], ["bottom-left"])
        self.assertEqual(image, second)
        self.assertFalse(any(e["event"] == "action" for e in self.events))
