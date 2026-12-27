"""Offline observation traces. No desktop input, network or persistent media."""

import asyncio
import unittest
from dataclasses import FrozenInstanceError, fields
from unittest.mock import AsyncMock, Mock

from doppio.adapters.desktop import NativeDesktop
from doppio.core.evidence import Observation as Review
from doppio.core.evidence import intent_evidence
from doppio.core.workflows.checklist import review_checklist
from doppio.core.workflows.evidence import ReviewHistory
from doppio.domain.decisions import Rejected
from doppio.domain.events import Controls, Observation
from doppio.domain.perception import ChangeKind as Kind
from doppio.domain.perception import ModalState, ScanStatus
from doppio.domain.tasks import TaskBook
from doppio.runtime import Session
from doppio.services.perception import PerceptionService
from doppio.services.tasks.monitoring import review_pending
from tests.test_backend import config

BUTTON = dict(id="a" * 16, role="AXButton", label="First", enabled=True)
WINDOW = dict(key="b" * 16, name="App", front=True)


class PerceptionTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        self.scene = self.desktop.perception
        self.frame(1)

    def frame(self, seq, image="one", window="w", **kwargs):
        self.desktop.observe(
            Observation(
                event="frame",
                epoch=1,
                app="test",
                window=window,
                seq=seq,
                image=image,
                captured_at_ns=seq * 100,
                **kwargs,
            )
        )

    def scan(self, seq, *items, **kwargs):
        self.desktop.labels(
            Controls(event="controls", epoch=1, window="w", seq=seq, items=list(items), **kwargs)
        )

    def deadline(self):
        return asyncio.get_running_loop().time() + 1

    def test_snapshots_are_local_immutable_values(self):
        self.frame(2, windows=[WINDOW])
        self.scan(2, BUTTON)
        before = self.scene.snapshot()
        self.assertIs(before.frame, self.desktop.frame)
        with self.assertRaises(FrozenInstanceError):
            before.controls[0].label = "changed"
        with self.assertRaises(FrozenInstanceError):
            before.windows[0].name = "changed"
        self.desktop.controls[0]["label"] = "changed"
        self.desktop.windows[0].name = "changed"
        self.assertEqual(before, self.scene.snapshot())
        self.assertNotIn("First", repr(before))
        self.assertFalse(hasattr(self.scene, "dispatch"))
        self.assertFalse(hasattr(self.scene, "target_window"))

    def test_heartbeat_duplicate_and_scan_order_are_not_new_visual_evidence(self):
        other = dict(BUTTON, id="c" * 16)
        self.scan(1, BUTTON, other)
        before = self.scene.snapshot()
        self.frame(2, "")
        self.scan(2, other, BUTTON)
        self.frame(1, "late")
        after = self.scene.snapshot()
        self.assertEqual(after.frame.captured_at_ns, 100)
        self.assertEqual(after.revision, before.revision)
        self.assertEqual(intent_evidence(before), intent_evidence(after))
        self.assertFalse(self.scene.changes_since(before).changes)
        self.frame(3)
        self.scan(3, other, BUTTON)
        self.assertEqual(self.scene.snapshot().revision.paint, before.revision.paint)

    def test_short_lived_modal_is_retained_until_a_complete_scan(self):
        self.scan(1)
        before = self.scene.snapshot()
        self.scan(1, dict(BUTTON, modal=True, enabled=False))
        self.assertTrue(self.scene.snapshot().modal_active)
        self.frame(2, "repaint")
        self.scan(2, incomplete=True)
        self.assertNotIn(Kind.MODAL_DISMISSED, self.scene.changes_since(before).kinds)
        self.frame(3, "")
        self.scan(3)
        delta = self.scene.changes_since(before)
        self.assertTrue(delta.complete)
        self.assertIn(Kind.MODAL_APPEARED, delta.changes[0].kinds)
        self.assertIn(Kind.MODAL_DISMISSED, delta.changes[-1].kinds)
        self.assertIn(Kind.SCAN_INCOMPLETE, delta.kinds)
        self.assertTrue(self.scene.snapshot().controls_complete)

    def test_scan_absent_empty_incomplete_and_recovered(self):
        self.assertFalse(self.scene.snapshot().controls_complete)
        self.scan(1)
        self.assertTrue(self.scene.snapshot().controls_complete)
        review = Review.capture(self.scene, self.desktop.frame)
        self.scan(1, incomplete=True)
        self.scan(1, BUTTON)
        self.assertFalse(self.scene.snapshot().controls_complete)
        self.assertTrue(self.scene.snapshot().frame.controls_incomplete)
        self.frame(2, "")
        self.scan(2)
        self.assertTrue(self.scene.snapshot().controls_complete)
        self.assertFalse(review.current(self.scene))

    def test_surface_round_trip_and_foreground_changes_retire_reviews(self):
        before = self.scene.snapshot()
        review = Review.capture(self.scene, before.frame)
        self.frame(2, window="other", foreground=False)
        self.frame(3)
        self.assertTrue(before.frame.same_view(self.desktop.frame))
        self.assertFalse(review.current(self.scene, transition=True))
        delta = self.scene.changes_since(before)
        self.assertEqual([e.seq for e in delta.changes], [2, 3])
        self.assertTrue({Kind.SURFACE_CHANGED, Kind.FOREGROUND_CHANGED} <= delta.kinds)

    def test_history_wrap_reports_a_gap_without_retaining_content(self):
        before = self.scene.snapshot()
        for i in range(2, PerceptionService.HISTORY_LIMIT + 2):
            self.frame(i, str(i))
        edge = self.scene.changes_since(before)
        self.assertTrue(edge.complete)
        self.frame(1000, "different")
        delta = self.scene.changes_since(before)
        self.assertEqual(len(delta.changes), PerceptionService.HISTORY_LIMIT)
        self.assertFalse(delta.complete)
        self.assertEqual(
            {f.name for f in fields(delta.changes[0])}, {"seq", "observed_at", "kinds", "serial"}
        )
        self.assertNotIn("different", repr(delta))

    async def test_fanout_cancellation_and_change_before_registration(self):
        before = self.scene.snapshot()

        async def read():
            return await self.scene.wait_for_change(before, deadline=self.deadline())

        a, b, c = [asyncio.create_task(read()) for _ in range(3)]
        await asyncio.sleep(0)
        self.frame(2, "")
        await asyncio.sleep(0)
        self.assertFalse(a.done())
        c.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await c
        self.frame(3, "next")
        self.assertEqual(await a, await b)
        self.assertEqual((await read()).frame.seq, 3)

    async def test_wait_for_a_quiet_view_keeps_the_latest_frame(self):
        pending = asyncio.create_task(self.scene.wait_until_stable(quiet=0.02, deadline=self.deadline()))
        await asyncio.sleep(0)
        self.frame(2, "new")
        self.frame(3, "")
        stable = await pending
        self.assertEqual((stable.frame.seq, stable.revision.paint), (3, 2))
        self.assertEqual(stable.frame.captured_at_ns, 200)

    async def test_deadline_does_not_return_an_old_or_missing_view(self):
        before = self.scene.snapshot()
        with self.assertRaises(TimeoutError):
            await self.scene.wait_for_change(before, deadline=asyncio.get_running_loop().time() + 0.01)
        self.desktop.reset()
        with self.assertRaises(TimeoutError):
            await self.scene.wait_until_stable(
                quiet=0, deadline=asyncio.get_running_loop().time() + 0.01
            )

    async def test_revoke_wakes_all_readers_even_with_immediate_replacement(self):
        before = self.scene.snapshot()
        review = Review.capture(self.scene, before.frame)
        waits = [
            self.scene.wait_for_change(before, deadline=self.deadline()),
            self.scene.wait_until_stable(quiet=10, deadline=self.deadline()),
            self.desktop.next_frame(1),
            self.desktop.visible_controls(budget=1),
        ]
        tasks = [asyncio.create_task(w) for w in waits]
        await asyncio.sleep(0)
        self.desktop.revoke()
        self.assertFalse(review.current(self.scene))
        self.frame(2, "new")
        for task in tasks:
            with self.assertRaises(Rejected):
                await task
        delta = self.scene.changes_since(before)
        self.assertFalse(delta.complete)
        self.assertEqual(delta.kinds, {Kind.OBSERVATION_REVOKED})
        self.desktop.reset()
        self.assertIsNone(self.scene.snapshot())
        self.frame(1)
        self.assertFalse(self.scene.changes_since(before).complete)

    async def test_idle_result_is_discarded_on_transient_window_list_change(self):
        work = Mock(desktop=self.desktop)
        book = Mock()
        book.watches.return_value = [Mock(goal="watch")]

        async def vote(*args):
            self.frame(2, "", windows=[WINDOW])
            self.frame(3, "")
            return {"w0": "yes"}

        work.models.ask = AsyncMock(side_effect=vote)
        await review_pending(work, book, self.desktop.frame, [])
        work.models.ask.assert_awaited_once()
        book.complete_watch.assert_not_called()
        work.ui.reply.assert_not_called()
        self.desktop.emit.assert_not_called()

    def test_retiring_controls_clears_bindings_and_rejects_old_review(self):
        self.scan(1, BUTTON)
        old = self.scene.snapshot()
        self.assertTrue(old.frame.bindings)
        self.desktop.retire_controls()
        self.assertFalse(self.desktop.frame.bindings)
        self.assertFalse(self.scene.snapshot().controls_complete)
        self.assertIn(Kind.CONTROLS_CHANGED, self.scene.changes_since(old).kinds)

    def test_late_scan_after_takeover_cannot_repopulate_inventory(self):
        self.scan(1, BUTTON)
        self.desktop.retire_controls()
        self.desktop.revoke()
        self.frame(2, "")
        self.scan(1, BUTTON)
        self.scan(None, BUTTON)
        self.assertEqual(self.scene.controls, [])
        self.scan(2, BUTTON)
        self.assertEqual(self.scene.controls, [BUTTON])
        self.desktop.reset()
        self.frame(1)
        self.scan(1, BUTTON)
        self.assertTrue(self.scene.snapshot().controls_complete)

    def test_reader_cannot_ingest_or_revoke_and_cache_is_generation_bound(self):
        for name in ("revoke", "retire_controls", "observe", "labels", "reset", "invalidated"):
            self.assertFalse(hasattr(self.scene, name))
        self.frame(2, windows=[WINDOW])
        self.scan(2, BUTTON)
        first = self.scene.snapshot()
        self.assertIs(first, self.scene.snapshot())
        self.frame(3, "", windows=[WINDOW])
        heartbeat = self.scene.snapshot()
        self.assertIsNot(heartbeat, first)
        self.assertIs(first.controls, heartbeat.controls)
        self.assertIs(first.windows, heartbeat.windows)
        self.desktop.revoke()
        self.assertIsNot(heartbeat.revision.generation, self.scene.snapshot().revision.generation)

    async def test_identical_inventory_restores_coverage_and_wakes_all_readers(self):
        self.scan(1, BUTTON)
        before = self.scene.snapshot()
        for seq, image in ((2, "one"), (3, "two")):
            self.frame(seq, image)
            pending = self.scene.snapshot()
            self.assertEqual(pending.scan_status, ScanStatus.PENDING)
            self.assertIn(Kind.SCAN_PENDING, self.scene.changes_since(before).kinds)
            reader = asyncio.create_task(self.scene.wait_for_change(pending, deadline=self.deadline()))
            desktop = asyncio.create_task(self.desktop.visible_controls())
            await asyncio.sleep(0)
            self.scan(seq, BUTTON)
            after = await reader
            await desktop
            self.assertTrue(after.controls_complete)
            self.assertEqual(after.revision.controls, before.revision.controls)
            self.assertGreater(after.revision.scan, pending.revision.scan)
            self.assertEqual(self.scene.changes_since(pending).kinds, {Kind.SCAN_COMPLETED})
            self.scan(seq, BUTTON)
            self.assertEqual(after.revision, self.scene.snapshot().revision)
            before = after

    def test_repeated_invalidation_of_one_scan_is_idempotent(self):
        self.scan(1, incomplete=True)
        failed = self.scene.snapshot()
        self.scan(1, incomplete=True)
        self.assertEqual(self.scene.snapshot().revision, failed.revision)
        self.assertFalse(self.scene.changes_since(failed).changes)

    async def test_idle_checklist_cannot_complete_during_dialog_rescan(self):
        self.scan(1, dict(BUTTON, modal=True))
        self.frame(2, "new")
        book = TaskBook()
        task = book.create("example", self.desktop.frame)
        task.set_subgoals(["example"])
        task.status = "paused"
        work = Mock(desktop=self.desktop)
        work.models.ask = AsyncMock(return_value={"t0_progress": "done", "t0_g1": "visible"})
        await review_pending(work, book, self.desktop.frame, [task])
        self.scan(2, BUTTON, partial=True)
        await review_pending(work, book, self.desktop.frame, [task])
        work.models.ask.assert_not_awaited()
        self.assertEqual(task.status, "paused")
        self.scan(2)
        await review_pending(work, book, self.desktop.frame, [task])
        work.models.ask.assert_awaited_once()
        self.assertEqual(task.status, "finished")

    def test_tab_focus_survives_heartbeat_but_not_takeover_or_partial_hints(self):
        field = dict(id="a" * 16, role="AXEmptyField", label="Address", tab_origin=True)
        self.frame(2, target="b" * 16)
        with self.assertRaises(ValueError):
            self.scan(2, field, partial=True)
        self.scan(2, field)
        reviewed = self.desktop.frame
        self.assertEqual(reviewed.tab_origin, field["id"])
        self.assertEqual(reviewed.control_revision, self.desktop.control_revision)
        self.frame(3, "", target="b" * 16)
        self.assertTrue(self.desktop.frame.same_focus(reviewed, field["id"]))
        self.desktop.retire_controls()
        self.assertIsNone(self.desktop.frame.tab_origin)
        self.assertIsNone(self.desktop.frame.control_revision)
        self.assertFalse(self.desktop.frame.same_focus(reviewed, field["id"]))

    def test_partial_hint_does_not_restore_retired_bindings(self):
        self.scan(1, BUTTON)
        self.scan(1, incomplete=True)
        self.frame(2, "")
        self.scan(2, BUTTON, partial=True)
        self.assertFalse(self.desktop.controls)
        self.assertFalse(self.desktop.frame.bindings)
        self.assertTrue(self.desktop.frame.review_blocked)
        self.scan(2, BUTTON)
        self.assertTrue(self.scene.snapshot().controls_complete)
        self.assertFalse(self.desktop.frame.review_blocked)

    def test_rejected_new_surface_does_not_corrupt_cached_inventory(self):
        self.scan(1, BUTTON)
        before = self.scene.snapshot()
        with self.assertRaises(ValueError):
            self.frame(2, "", window="other")
        self.assertIs(before, self.scene.snapshot())
        self.assertEqual(self.desktop.controls, [BUTTON])
        self.assertEqual(self.desktop.control_revision, before.revision.controls)

    def test_explicit_modal_enablement_is_a_change(self):
        self.scan(1, dict(BUTTON, modal=True, enabled=None))
        before = self.scene.snapshot()
        self.scan(1, dict(BUTTON, modal=True))
        self.assertIn(Kind.CONTROLS_CHANGED, self.scene.changes_since(before).kinds)

    async def test_dialog_repaint_and_partial_route_cannot_prove_completion(self):
        self.scan(1, dict(BUTTON, modal=True))
        before = self.scene.snapshot()
        task = TaskBook().create("example", self.desktop.frame)
        task.set_subgoals(["example"])
        work = Mock(desktop=self.desktop, visual_decisions=True, history=ReviewHistory())
        work.ui.turn = 1
        work.models.ask = AsyncMock(return_value={"progress": "done", "g1": "visible"})
        self.assertEqual(await review_checklist(work, task), "unknown")
        self.frame(2, "changed")
        for state in ("pending", "unsequenced", "partial", "incomplete"):
            if state == "unsequenced":
                self.scan(None)
            elif state == "partial":
                self.scan(2, BUTTON, partial=True)
            elif state == "incomplete":
                self.scan(2, incomplete=True)
            self.assertEqual(self.scene.snapshot().modal_state, ModalState.UNKNOWN)
            self.assertEqual(await review_checklist(work, task), "unknown")
            self.assertNotIn(Kind.MODAL_DISMISSED, self.scene.changes_since(before).kinds)
        work.models.ask.assert_not_awaited()
        self.frame(3, "")
        self.scan(3)
        self.assertEqual(self.scene.snapshot().modal_state, ModalState.ABSENT)
        self.assertIn(Kind.MODAL_DISMISSED, self.scene.changes_since(before).kinds)
        self.assertEqual(await review_checklist(work, task), "done")
        work.models.ask.assert_awaited_once()

    async def test_repaint_with_unchanged_disabled_modal_cannot_revive_review(self):
        disabled = dict(BUTTON, modal=True, enabled=False)
        self.scan(1, disabled)
        before = self.scene.snapshot()
        binding = Review.capture(self.scene, before.frame)
        self.frame(2)
        self.assertFalse(binding.current(self.scene))
        pending = self.scene.snapshot()
        self.scan(2, disabled)
        self.assertIn(Kind.SCAN_COMPLETED, self.scene.changes_since(pending).kinds)
        self.assertNotIn(Kind.MODAL_DISMISSED, self.scene.changes_since(before).kinds)
        self.assertEqual(self.scene.snapshot().modal_state, ModalState.PRESENT)


class BackgroundRetryTests(unittest.IsolatedAsyncioTestCase):
    async def run_watch(self, mode):
        policy = AsyncMock()
        policy.config = config()
        policy.config.runtime.proactive_seconds = 0.02
        policy.metric = Mock()
        events = []
        session = Session(policy, events.append)
        self.addAsyncCleanup(session.close)

        def send(event, **payload):
            session.accept(dict(epoch=1, event=event, **payload))

        def frame(seq, windows=()):
            send(
                "frame",
                app="a",
                window="w",
                seq=seq,
                image="same" if seq == 1 else "",
                windows=list(windows),
            )

        send("control", mode="start", proactive=True)
        frame(1)
        first, second = asyncio.Event(), asyncio.Event()

        async def vote(*args):
            attempt = policy.ask.await_count
            if mode != "negative" and (attempt == 1 or mode == "always_stale"):
                frame(attempt * 2, [WINDOW])
                frame(attempt * 2 + 1)
            (first if attempt == 1 else second).set()
            return {"w0": "no" if mode == "negative" else "yes"}

        policy.ask.side_effect = vote
        send("say", text="/watch example")
        await asyncio.wait_for(first.wait(), 1)
        if mode == "revoke":
            send("takeover", serial=1)
        elif mode == "switch":
            send("frame", app="a", window="other", seq=4, image="other")
            send("frame", app="a", window="w", seq=5, image="same")
        if mode in ("retry", "always_stale"):
            await asyncio.wait_for(second.wait(), 1)
        await asyncio.sleep(0.09)
        self.assertEqual(policy.ask.await_count, 2 if mode in ("retry", "always_stale") else 1)
        self.assertEqual(session.tasks.records[1].status, "finished" if mode == "retry" else "watching")
        self.assertFalse(any(e["event"] == "action" for e in events))
        policy.reason.assert_not_awaited()

    async def test_stale_watch_rechecks_once_after_quiet(self):
        await self.run_watch("retry")

    async def test_another_stale_result_exhausts_the_budget(self):
        await self.run_watch("always_stale")

    async def test_an_unchanged_negative_vote_is_not_retried(self):
        await self.run_watch("negative")

    async def test_switching_away_and_back_cancels_recheck(self):
        await self.run_watch("switch")

    async def test_takeover_cancels_recheck(self):
        await self.run_watch("revoke")
