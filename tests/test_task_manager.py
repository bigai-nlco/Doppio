"""Task decisions in isolation from the session scheduler, desktop writer and ASR."""

import asyncio
import base64
import io
import time
import unittest
from dataclasses import replace
from unittest.mock import Mock

from PIL import Image

from doppio.core.ports import Desktop, Policy, Presenter
from doppio.core.selection import review_reply
from doppio.core.workflows.checklist import (
    StaleChecklist,
    check_plan,
    record_review,
    review_checklist,
    reviewed_remainder,
)
from doppio.core.workflows.context import Work
from doppio.core.workflows.observation import Observation
from doppio.core.workflows.stages import review_phases
from doppio.core.workflows.task_review import reconcile
from doppio.domain.actions import OutcomeOutline, Plan
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import Rejected
from doppio.domain.events import Control
from doppio.services.tasks import Continuation, Request, TaskManager


class TaskManagerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.publish = Mock()
        self.manager = TaskManager(self.publish)
        self.frame = Frame(1, "window", "editor", "first", time.monotonic())
        self.work = Work(
            models=Mock(spec=Policy),
            desktop=Mock(
                spec=Desktop,
                frame=self.frame,
                image_revision=1,
                control_revision=1,
                controls=[],
                modal_active=False,
                service=None,
                shortcut_scope=None,
            ),
            ui=Mock(spec=Presenter, turn=1),
            state=Conversation(),
            settings=Settings.start(Control(event="control", mode="start", epoch=1, control=True)),
            visual_decisions=True,
            instructions="",
            max_steps=4,
        )

    async def admit(self, text, intent="command"):
        request = self.manager.prepare(self.work, Request.parse(text, "typed"))
        return await self.manager.admit(
            self.work, 1, request, request.local[0] if request.local else intent
        )

    def test_acknowledged_manual_moves_do_not_fill_the_task_book(self):
        book = self.manager.book
        for index in range(17):
            item = book.begin("Move right", self.frame)
            if index == 0:
                item.propose({"op": "play", "autonomous": False}, False)
                item.acknowledge(True)
            item.propose({"op": "move", "direction": "right"}, False)
            item.acknowledge(True)
            if index % 2:
                item.observed()
            item.proof = "gesture"
            book.finish(self.work.state, failed=False)
            self.assertEqual(item.status, "finished")
        self.assertEqual(len(book.records), 16)

    def test_open_and_press_receipts_alone_cannot_finish_an_editor_launch(self):
        item = self.manager.book.create("New message", self.frame)
        for op in ("open", "press"):
            item.propose({"op": op}, False)
            item.acknowledge(True)
            item.observed()
        item.proof = "gesture"
        self.assertIsNone(item.completion)

    def test_gesture_proof_requires_one_confirmed_input(self):
        for operations in (
            (("play", True),),
            (("play", False), ("move", True)),
            (("play", True), ("move", False)),
            (("move", True), ("move", True)),
            (("click", True), ("move", True)),
            (("play", True), ("click", True)),
            (("move", None),),
        ):
            with self.subTest(operations=operations):
                item = self.manager.book.create("Move right", self.frame)
                for op, ok in operations:
                    item.propose({"op": op}, False)
                    if ok is not None:
                        item.acknowledge(ok)
                item.proof = "gesture"
                self.assertIsNone(item.completion)

    def test_protected_manual_move_cannot_finish_on_receipt(self):
        item = self.manager.book.create("Move right", self.frame)
        item.propose({"op": "move", "direction": "right"}, True)
        item.acknowledge(True)
        item.observed()
        item.proof = "gesture"
        self.assertIsNone(item.completion)

    async def test_failed_change_requires_explicit_revision_before_resume(self):
        task = (await self.admit("Inspect the draft")).task
        await self.admit("/pause")
        with self.assertRaisesRegex(Rejected, "/revise"):
            self.manager.hold_revision(self.frame)
        self.assertFalse(task.snapshot()["resumable"])
        self.assertIsNone(await self.admit("/resume 1"))
        self.assertIsNone(await self.admit("/detail Supplementary information"))
        self.assertEqual(task.spec.version, 1)
        self.assertIsNone(self.manager.book.current)
        self.assertIsInstance(await self.admit("/revise Inspect the final version"), Continuation)
        self.assertFalse(task.revision_pending)
        self.assertEqual(task.revision, "Inspect the final version")

    async def test_rejected_change_cannot_select_an_unrelated_task(self):
        task = (await self.admit("Inspect the draft")).task
        await self.admit("/pause")
        self.manager.hold_revision(replace(self.frame, window="other"))
        self.assertFalse(task.revision_pending)
        second = (await self.admit("Inspect a chart")).task
        await self.admit("/pause")
        self.manager.hold_revision(self.frame)
        self.assertFalse(task.revision_pending or second.revision_pending)

    def test_style_readback_needs_matching_receipts_and_never_grants_resume(self):
        for confirmed, protected in [(True, False), (True, True), (False, False)]:
            task = self.manager.book.create("Bold heading", self.frame)
            task.set_subgoals(["Bold heading"])
            task.propose({"op": "select_text"}, False)
            task.acknowledge(True)
            task.confirm_text("select_text")
            task.propose({"op": "style_text"}, protected)
            task.acknowledge(confirmed)
            task.confirm_text("select_text")
            self.assertTrue(task.verification_blocked)
            task.confirm_text("style_text")
            self.assertEqual(task.verification_blocked, protected or not confirmed)
            self.assertTrue(task.needs_review)
            self.assertIsNone(task.completion)
            self.assertNotEqual(task.progress[-1].outcome, "observed")

    async def test_review_does_not_grant_automatic_continuation_after_a_revision(self):
        task = (await self.admit("Review the draft")).task
        task.obsolete = True
        self.manager.interrupt(self.work.state, 1, self.frame, manual=False)
        self.assertEqual(task.status, "review")
        self.work.models.ask.return_value = {"task_number": "implicit"}
        self.assertIsNone(await self.admit("Only check references", "revise_task"))
        self.assertEqual(task.changes, [("revision", "Only check references")])
        self.assertIsNone(self.manager.book.current)
        self.assertIsInstance(await self.admit("/resume 1"), Continuation)

    async def test_owner_must_still_be_current_when_admitting_a_classified_request(self):
        request = self.manager.prepare(self.work, Request.parse("Review the draft", "typed"))
        self.assertEqual(self.manager.snapshot()["items"], [])
        self.work.ui.check_current.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.manager.admit(self.work, 1, request, "command")
        self.assertEqual(self.manager.snapshot()["items"], [])
        self.publish.assert_not_called()

    async def test_receipts_stay_with_the_proposing_task_and_are_consumed_once(self):
        first = (await self.admit("Edit the report")).task
        self.manager.record_proposal("a", {"op": "click"}, False)
        self.manager.interrupt(self.work.state, 1, self.frame, manual=False)
        second = (await self.admit("/new Inspect the budget")).task
        self.assertEqual(second.parent, first.id)
        self.manager.record_proposal("b", {"op": "press"}, False)
        self.publish.reset_mock()
        self.manager.record_receipt("a", True)
        self.publish.assert_not_called()
        self.assertEqual((first.receipt, second.receipt), ("unconfirmed", "pending"))
        self.manager.record_receipt("b", True)
        self.manager.record_receipt("b", False)
        self.publish.assert_called_once_with()
        self.manager.record_observation()
        self.assertEqual(
            [row["progress"][-1]["outcome"] for row in self.manager.snapshot()["items"]],
            ["observed", "unconfirmed"],
        )

    async def test_return_passes_only_parent_context_without_dispatching(self):
        await self.admit("/auto on")
        parent = (await self.admit("Draft a report")).task
        child = (await self.admit("/new Check the chart")).task
        child.proof = "response"
        self.work.models.ask.return_value = {"progress": "remaining"}
        continuation = await self.manager.finish(self.work, 1, "typed")
        self.assertIsInstance(continuation, Continuation)
        self.assertIs(continuation.task, parent)
        self.assertEqual(continuation.context["goal"], parent.goal)
        self.assertNotIn(child.goal, continuation.text)
        self.assertEqual((parent.status, child.status), ("running", "finished"))
        self.work.models.reason.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_background_review_loses_authority_when_the_turn_changes(self):
        task = (await self.admit("Show totals")).task
        task.set_subgoals(["Show totals"])
        await self.admit("/pause")
        self.work.ui.reply.reset_mock()
        review = self.manager.background(self.work, 1, self.frame)
        self.assertIsNotNone(review)

        async def supersede(*args):
            self.work.ui.check_current.side_effect = asyncio.CancelledError
            return {"t0_progress": "done", "t0_g1": "visible"}

        self.work.models.ask.side_effect = supersede
        with self.assertRaises(asyncio.CancelledError):
            await review
        self.work.models.ask.assert_awaited_once()
        self.assertEqual((task.status, task.checklist.statuses), ("paused", ("unchecked",)))
        self.work.ui.reply.assert_not_called()

    async def test_a_change_of_goal_is_required_to_replace_the_checklist(self):
        task = (await self.admit("Show totals and hide notes")).task
        task.set_subgoals(["Show totals", "hide notes"])
        with self.assertRaises(Rejected):
            task.set_subgoals(["Show totals"])
        self.assertEqual(task.checklist.titles, ("Show totals", "hide notes"))
        task.amend("Only hide notes", "")
        task.set_subgoals(["hide notes"])
        self.assertEqual(task.checklist.titles, ("hide notes",))

    async def test_multiple_revisions_need_current_scope_and_exact_user_sources(self):
        task = (await self.admit("Set title Red and size Small")).task
        task.amend("Change Red to Blue", "")
        task.amend("Change Small to Large", "Use the preview")
        work = replace(self.work, task=task)
        for titles, verdict in [
            (["Red", "Large"], "obsolete"),
            (["Blue", "Large"], "unknown"),
            (["preview", "Large"], "active"),
        ]:
            plan = Plan(subgoals=titles, alternatives=[{"op": "done"}])
            work.models.ask.return_value = {"scope": verdict}
            with self.assertRaises(Rejected):
                await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, None)
            self.assertIsNone(task.checklist)
        plan = Plan(subgoals=["Blue", "Large"], alternatives=[{"op": "done"}])
        work.models.ask.side_effect = [
            {"scope": "active"},
            {"progress": "done", "g1": "visible", "g2": "visible"},
        ]
        self.assertTrue(
            await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, None)
        )
        self.assertEqual(task.checklist.origins, (2, 3))
        evidence = work.models.ask.await_args_list[-2].args[0]
        self.assertEqual(
            evidence["proposed_outcomes"],
            [
                {"quote": "Blue", "source_version": 2},
                {"quote": "Large", "source_version": 3},
            ],
        )
        self.assertEqual(
            evidence["history"],
            [
                {"version": 1, "original": "Set title Red and size Small"},
                {"version": 2, "revision": "Change Red to Blue"},
                {"version": 3, "revision": "Change Small to Large"},
                {"version": 4, "detail": "Use the preview"},
            ],
        )
        self.assertEqual(task.completion, "checklist")

    async def test_silent_initial_finish_needs_a_visual_vote_and_safety(self):
        plan = Plan(alternatives=[{"op": "done"}])
        state = {
            "source": "typed",
            "allow_subgoals": True,
            "current_request": "Ensure the chart is open",
        }
        model = self.work.models
        for useful, safe in [("no", "allow"), ("yes", "deny")]:
            model.ask.return_value = {"useful": useful, "safe": safe}
            with self.assertRaises(Rejected):
                await review_reply(model, plan, state, "image", "jpg")
            self.assertTrue(model.ask.await_args.args[0].get("verify_outcome"))
        model.ask.return_value = {"useful": "yes", "safe": "allow"}
        await review_reply(model, plan, state, "image", "jpg")
        await review_reply(model, plan, {"source": "typed", "reply_only": True}, "image", "jpg")
        self.assertNotIn("verify_outcome", model.ask.await_args.args[0])

    async def test_order_and_preservation_cannot_be_inferred_from_final_values(self):
        task = (await self.admit("Pin title then lock header. Keep font unchanged")).task
        work = replace(self.work, task=task)
        plan = Plan(
            subgoals=["Pin title", "lock header"],
            ordered=True,
            constraints=["Keep font unchanged"],
            alternatives=[{"op": "click", "x": 0.3, "y": 0.4}],
            more=True,
        )
        await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, None)
        with self.assertRaises(Rejected):
            task.plan.reorder([2, 1])
        with self.assertRaises(Rejected):
            task.choose_focus([2])
        votes = {
            "progress": "done",
            "g1": "visible",
            "g2": "visible",
            "sequence": "valid",
            "c1": "preserved",
        }
        record_review(task, votes, (2, 2, 2))
        self.assertIsNone(task.completion)
        self.assertEqual(task.plan.constraints, ("Keep font unchanged",))

    async def test_manual_final_step_needs_verified_order_and_all_results_in_a_new_view(self):
        task = (await self.admit("Select A then B")).task
        work = replace(self.work, task=task)
        action = {"op": "click", "x": 0.1, "y": 0.2}
        plan = Plan(alternatives=[action], ordered=True, subgoals=["A", "B"], more=True)
        view = Observation.capture(work.desktop, self.frame)
        work.models.ask.return_value = {"next_step": "match"}
        await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, view)
        task.propose(plan.alternatives[0].model_dump(), False)
        task.acknowledge(True)
        self.assertEqual(task.handoff_prefix(self.frame), ())
        task.observed()
        task.interrupt_at(1, self.frame, True)
        final = {"progress": "done", "g1": "visible", "g2": "visible", "sequence": "valid"}
        for n, shift in enumerate(
            [{"sequence": "unknown"}, {"g1": "retained"}, {"g2": "remaining"}, {}], 2
        ):
            work.models.ask.return_value = final | shift
            self.show_view(n)
            self.assertEqual(await review_checklist(work, task), "unknown" if shift else "done")
        self.assertEqual(task.completion, "checklist")
        self.assertEqual(task.evidence[-1].source, "manual")
        self.assertEqual(task.handoff_prefix(replace(work.desktop.frame, surface_seq=5)), ())
        work.desktop.dispatch.assert_not_awaited()

    async def test_singleton_stage_must_cover_exactly_the_only_goal(self):
        task = (await self.admit("Display labels")).task
        for groups in ([[2]], [[1], [1]]):
            with self.assertRaises(Rejected):
                task.set_subgoals(["labels"], groups)
        task.set_subgoals(["labels"], [[1]])
        self.assertEqual(task.checklist.titles, ("labels",))
        self.assertIsNone(task.plan)

    async def test_only_scoped_receipts_or_verified_results_close_a_task(self):
        for op, proof, expected in [
            ("click", None, "review"),
            ("click", "gesture", "finished"),
            ("click", "visual", "review"),
            ("send", "gesture", "review"),
            ("send_visible", "readback", "review"),
            ("insert", "readback", "finished"),
        ]:
            with self.subTest(operation=op, proof=proof):
                task = (await self.admit("Apply change")).task
                self.manager.record_proposal("token", {"op": op}, False)
                self.manager.record_receipt("token", True)
                task.proof = proof
                await self.manager.finish(self.work, 1, "typed")
                self.assertEqual(task.status, expected)
        task = (await self.admit("Review results")).task
        await self.manager.finish(self.work, 1, "typed")
        self.assertEqual(task.status, "review")

    async def test_capacity_is_atomic_and_retains_live_prerequisites(self):
        book = self.manager.book
        parent = (await self.admit("Original")).task
        for i in range(15):
            await self.admit(f"/queue Check {i}")
        await self.admit("/after 3 2")
        await self.admit("/cancel 2")
        for text in ("/queue Overflow", "/new Overflow", "/watch Overflow"):
            request = self.manager.prepare(self.work, Request.parse(text, "typed"))
            if request:
                await self.manager.admit(self.work, 1, request, request.local[0])
            self.assertIs(book.current, parent)
            self.assertEqual(list(book.records), list(range(1, 17)))
        self.assertIn("cancelled", book.blockers(book.records[3]))
        await self.admit("/after 3 none")
        await self.admit("/queue Fits")
        self.assertNotIn(2, book.records)
        self.assertEqual(book.records[17].goal, "Fits")

    async def test_queue_enforces_dependencies_explicit_resume_and_priority(self):
        for text in (
            "/queue First",
            "/queue Second",
            "/queue Third",
            "/priority 3 high",
            "/after 3 2",
            "/after 2 1",
        ):
            await self.admit(text)
        book = self.manager.book
        self.assertIsNone(book.focus())
        self.assertIsNone(book.intent_context())
        await self.admit("/after 1 3")
        self.assertIn("cycle", self.work.ui.reply.call_args.args[0])
        self.assertEqual(book.records[1].dependencies, ())
        self.assertFalse(self.manager.snapshot()["items"][0]["resumable"])
        self.assertIsNone(await self.admit("/resume 3"))
        self.assertIn("#2 paused", self.work.ui.reply.call_args.args[0])
        self.assertIsNone(book.current)
        self.assertEqual((await self.admit("/next")).task.id, 1)
        self.assertFalse(book.current.queued)
        book.current.proof = "response"
        await self.manager.finish(self.work, 1, "typed")
        self.assertIsNone(book.current)
        self.assertEqual((await self.admit("/next")).task.id, 2)
        await self.admit("/cancel 2")
        self.assertIsNone(await self.admit("/next"))
        await self.admit("/after 3 none")
        await self.admit("/queue Fourth")
        self.work.desktop.frame = Frame(2, "another", "editor", "later", time.monotonic())
        self.assertIsNone(await self.admit("/next"))
        self.work.desktop.frame = self.frame
        self.assertEqual((await self.admit("/next")).task.id, 3)
        self.work.models.reason.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_awaited()

    async def test_replanning_links_many_outcomes_without_crediting_manual_edits(self):
        task = (await self.admit("Show A, B and C")).task
        original = task.spec
        for groups in ([[1], [1, 2]], [[1, 2]], [[1], [2], [4]]):
            with self.assertRaises(Rejected):
                task.set_subgoals(["A", "B", "C"], groups)
            self.assertIsNone(task.checklist)
        task.set_subgoals(["A", "B", "C"], [[1, 2], [3]])
        task.choose_focus([1, 2])
        for step in (1, 2):
            task.steps = step
            task.propose({"op": "click", "x": step}, False)
            task.acknowledge(True)
            task.observed()
        votes = {"progress": "remaining", "g1": "visible", "g2": "visible", "g3": "remaining"}
        record_review(task, votes, (1, 3, 1))
        self.assertEqual(task.plan.context()["next"], 2)
        self.assertEqual([e.milestones for e in task.evidence], [(1, 2), (1, 2), ()])
        self.assertEqual(task.progress[1].stage, 1)
        with self.assertRaises(Rejected):
            task.plan.reorder([1])
        with self.assertRaises(Rejected):
            task.choose_focus([1])
        task.interrupt_at(1, self.frame, True)
        record_review(task, votes | {"g1": "remaining"}, (2, 4, 1))
        self.assertEqual(task.plan.reason, "stage reopened")
        self.assertEqual(task.evidence[-3].source, "manual")
        self.assertEqual(task.evidence[-3].milestones, ())
        task.plan.reorder([2, 1])
        self.assertEqual(task.plan.context()["next"], 2)
        task.amend("", "Read only")
        self.assertIsNone(task.completion)
        self.assertFalse(any(stage.visible for stage in task.plan.stages))
        task.amend("Only C", "")
        self.assertEqual((original.version, task.spec.version), (1, 3))
        self.assertEqual(task.spec.original, original.original)
        self.assertIsNone(task.plan)
        self.assertIsNone(task.checklist)
        self.assertEqual(task.evidence[0].version, 1)

    async def test_no_progress_replans_then_stops_before_another_dispatch(self):
        task = (await self.admit("Check A and B")).task
        task.set_subgoals(["A", "B"])
        votes = {"progress": "remaining", "g1": "remaining", "g2": "remaining"}
        record_review(task, votes, (1, 1, 1))
        for i in range(3):
            task.propose({"op": "click", "x": i}, False)
            task.acknowledge(True)
            task.observed()
            record_review(task, votes, (1, i + 2, 1))
        self.assertEqual(task.plan.reason, "stalled")
        plan = Plan(alternatives=[{"op": "click", "x": 0.5, "y": 0.3}])
        with self.assertRaises(StaleChecklist):
            await check_plan(replace(self.work, task=task), plan, plan.alternatives[0], {}, None)
        self.work.desktop.dispatch.assert_not_awaited()

    def show_view(self, seq, *, surface_seq=0):
        data = io.BytesIO()
        Image.new("RGB", (240, 200), (40 * seq, 0, 0)).save(data, "JPEG")
        frame = replace(
            self.frame,
            seq=seq,
            image=base64.b64encode(data.getvalue()).decode(),
            surface_seq=surface_seq,
        )
        self.work.desktop.frame = frame
        self.work.desktop.image_revision = seq
        return frame

    async def test_sequence_missing_outcomes_is_bound_before_the_first_input(self):
        task = (await self.admit("Enable labels then show legend. Keep theme unchanged")).task
        work = replace(self.work, task=task)
        view = Observation.capture(work.desktop, self.show_view(1))
        plan = Plan(alternatives=[{"op": "click", "x": 0.25, "y": 0.25}])
        plan._goal = "sequence"
        work.models.outline.return_value = OutcomeOutline(
            subgoals=["Enable labels", "show legend"], ordered=True, constraints=["Keep theme unchanged"]
        )
        work.models.ask.return_value = {"next_step": "match"}
        await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, view)
        work.models.outline.assert_awaited_once()
        self.assertEqual(task.checklist.titles, ("Enable labels", "show legend"))
        self.assertEqual(task.plan.constraints, ("Keep theme unchanged",))
        self.assertEqual(task.focus, (1,))
        self.assertTrue(task.plan.ordered)
        self.assertEqual(len(work.history.frames), 1)
        self.assertEqual(work.models.ask.await_args.args[0]["focus"], 1)
        self.assertEqual(task.proposals, 0)

    async def test_resumed_revision_can_preserve_several_results_under_one_outcome(self):
        task = (await self.admit("Select blue and display labels")).task
        task.amend("Replace blue with green", "")
        work = replace(self.work, task=task)
        view = Observation.capture(work.desktop, self.show_view(1))
        plan = Plan(alternatives=[{"op": "click", "x": 0.25, "y": 0.25}])
        plan._goal = "outcome"
        state = {"allow_subgoals": True}
        await check_plan(work, plan, plan.alternatives[0], state, view)
        work.models.outline.assert_not_awaited()
        work.models.outline.return_value = OutcomeOutline(subgoals=["green", "display labels"])
        work.models.ask.return_value = {"scope": "active"}
        await check_plan(
            work, plan, plan.alternatives[0], state | {"resumed_task": task.context()}, view
        )
        self.assertEqual(task.plan.origins, (2, 1))
        self.assertEqual(task.checklist.titles, ("green", "display labels"))
        work.models.ask.assert_awaited_once()

    async def test_outline_cannot_outlive_the_reviewed_view_or_invent_an_outcome(self):
        task = (await self.admit("Add labels then open the legend")).task
        work = replace(self.work, task=task)
        for stale in (True, False):
            view = Observation.capture(work.desktop, self.show_view(1))

            async def outline(*args, stale=stale):
                if stale:
                    self.show_view(2)
                return OutcomeOutline(phases=["Add labels", "open the legend" if stale else "save"])

            work.models.outline.side_effect = outline
            plan = Plan(alternatives=[{"op": "click", "x": 0.25, "y": 0.25}])
            plan._goal = "sequence"
            with self.assertRaises(Rejected):
                await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, view)
            self.assertIsNone(task.plan)
            self.assertEqual(task.proposals, 0)

    async def test_cross_view_outline_preserves_verified_phases_and_next_target(self):
        task = (await self.admit("Enable labels then show legend")).task
        work = replace(self.work, task=task)
        view = Observation.capture(work.desktop, self.show_view(1))
        plan = Plan(alternatives=[{"op": "click", "x": 0.25, "y": 0.25}])
        plan._goal = "sequence"
        work.models.outline.return_value = OutcomeOutline(phases=["Enable labels", "show legend"])
        await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, view)
        for seq, first in [(2, "visible"), (3, "retained")]:
            result = await self.compare_step(
                work, seq, dict(progress="remaining", continuity="same", p1=first, p2="remaining")
            )
            self.assertEqual(result, "remaining")
        self.assertEqual(task.plan.context()["next"], 2)
        self.assertEqual(task.plan.last, ("retained", "remaining"))
        self.assertIsNone(task.completion)

    async def begin_comparison(self, *, phases):
        task = (await self.admit("Enable labels then show legend. Keep theme unchanged")).task
        work = replace(self.work, task=task)
        view = Observation.capture(work.desktop, self.show_view(1))
        plan = Plan(
            alternatives=[{"op": "click", "x": 0.25, "y": 0.25}],
            more=True,
            ordered=True,
            constraints=["Keep theme unchanged"],
            **{"phases" if phases else "subgoals": ["Enable labels", "show legend"]},
        )
        work.models.ask.return_value = {"next_step": "match"}
        await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, view)
        return work

    async def compare_step(self, work, seq, votes, *, surface_seq=0):
        task = work.task
        task.propose({"op": "click", "x": seq}, False)
        task.acknowledge(True)
        task.observed()
        self.show_view(seq, surface_seq=surface_seq)
        work.models.ask.return_value = {
            "continuity": "same",
            "c1": "preserved",
            "sequence": "valid",
            **votes,
        }
        review = review_checklist if task.checklist else review_phases
        return await review(work, task)

    async def ordered_pause(self, phases):
        task = (await self.admit("Enable labels then show legend")).task
        task.install_plan(["Enable labels", "show legend"], phases=phases, ordered=True)
        work = replace(self.work, task=task)
        work.history.start(task, work.ui.turn, self.show_view(1))
        task.choose_focus(None)
        first, second = ("p1", "p2") if phases else ("g1", "g2")
        votes = {"progress": "remaining", first: "visible", second: "remaining"}
        self.assertEqual(await self.compare_step(work, 2, votes), "remaining")
        self.manager.interrupt(work.state, 1, work.desktop.frame, manual=False)
        await self.admit("/pause")
        self.show_view(3)
        work.desktop.image_seq = 3
        work.ui.turn += 1
        work.models.ask.return_value = votes | {"sequence": "valid"}
        return work, first, second

    async def test_explicit_resume_rebuilds_order_from_current_image_only(self):
        for phases in (False, True):
            with self.subTest(phases=phases):
                self.setUp()
                work, first, second = await self.ordered_pause(phases)
                resumed = await self.admit("/resume 1")
                self.assertIsInstance(resumed, Continuation)
                self.assertEqual(resumed.history.frames, [work.desktop.frame])
                self.assertEqual(resumed.history.verified, {first})
                self.assertEqual(
                    work.models.ask.await_args.args[0]["reviewed_input_order"],
                    [{"step": 1, "operation": "click", "verified_result": first}],
                )
                self.assertEqual(work.models.ask.await_args.args[2], work.desktop.frame.image)
                work.task.choose_focus(None)
                self.assertEqual(work.task.focus, (2,))
                with self.assertRaises(Rejected):
                    self.manager.check_action({"op": "click", "x": 2}, work.desktop.frame)
                result = await self.compare_step(
                    replace(work, history=resumed.history),
                    4,
                    {"progress": "done", first: "retained", second: "visible"},
                )
                self.assertEqual(result, "done")
                self.assertEqual(work.models.ask.await_args.args[0]["chronology"]["current_view"], 2)
                work.desktop.dispatch.assert_not_awaited()

    async def test_ordered_pause_requires_live_evidence_and_explicit_resume(self):
        for phases in (False, True):
            for case in (
                "hidden",
                "done",
                "sequence",
                "constraint",
                "unlinked",
                "protected",
                "heartbeat",
                "capture",
                "surface",
                "epoch",
                "automatic",
                "stale",
                "uncertain",
            ):
                with self.subTest(phases=phases, case=case):
                    self.setUp()
                    work, first, second = await self.ordered_pause(phases)
                    votes = work.models.ask.return_value
                    if case == "hidden":
                        votes[first] = "retained"
                    elif case == "done":
                        votes.update({"progress": "done", second: "visible"})
                    elif case == "sequence":
                        votes["sequence"] = "unknown"
                    elif case == "constraint":
                        work.task.plan.constraints = ("Keep theme",)
                    elif case == "unlinked":
                        work.task.evidence.clear()
                    elif case == "protected":
                        work.task.progress[0].protected = True
                    elif case == "heartbeat":
                        work.desktop.image_seq = 2
                    elif case == "capture":
                        work.task.fence = (1, 2, 100)
                        work.desktop.frame = replace(work.desktop.frame, captured_at_ns=100)
                    elif case == "surface":
                        self.show_view(3, surface_seq=3)
                    elif case == "uncertain":
                        work.task.progress[0].outcome = "unconfirmed"
                    elif case == "stale":

                        async def change(*args, votes=votes):
                            self.show_view(4)
                            return votes

                        work.models.ask.side_effect = change
                    with self.assertRaises(Rejected):
                        await reconcile(
                            work,
                            work.task,
                            epoch=2 if case == "epoch" else 1,
                            automatic=case == "automatic",
                        )
                    self.assertIsNone(work.task.completion)
                    self.assertFalse(work.task.resumed)
                    work.desktop.dispatch.assert_not_awaited()

    async def test_missing_results_can_be_shown_on_later_explicit_resume(self):
        work, first, _ = await self.ordered_pause(False)
        work.models.ask.return_value[first] = "unknown"
        self.assertIsNone(await self.admit("/resume 1"))
        self.assertIn("/resume 1", work.ui.reply.call_args.args[0])
        self.show_view(4)
        work.desktop.image_seq = 4
        work.ui.turn += 1
        work.models.ask.return_value[first] = "visible"
        self.assertIsInstance(await self.admit("/resume 1"), Continuation)
        work.desktop.dispatch.assert_not_awaited()

    async def test_repeated_failed_resumes_preserve_only_verified_input_order(self):
        for phases in (False, True):
            with self.subTest(phases=phases):
                self.setUp()
                goals = [f"Enable field {i}" for i in range(1, 7)]
                item = (await self.admit(" then ".join(goals))).task
                item.install_plan(goals, phases=phases, ordered=True)
                work = replace(self.work, task=item)
                work.history.start(item, work.ui.turn, self.show_view(1))
                prefix = "p" if phases else "g"
                for step in range(1, 6):
                    item.choose_focus(None)
                    votes = {
                        f"{prefix}{k}": "visible" if k <= step else "remaining" for k in range(1, 7)
                    }
                    votes["progress"] = "remaining"
                    self.assertEqual(await self.compare_step(work, step + 1, votes), "remaining")
                self.manager.interrupt(work.state, 1, work.desktop.frame, manual=False)
                await self.admit("/pause")
                for seq in range(7, 16):
                    self.show_view(seq)
                    work.desktop.image_seq = seq
                    work.ui.turn += 1
                    work.models.ask.return_value = votes | {"sequence": "valid", prefix + "1": "unknown"}
                    self.assertIsNone(await self.admit("/resume 1"))
                    self.assertIsNone(item.completion)
                    self.assertLessEqual(len(item.evidence), 36)
                self.show_view(16)
                work.desktop.image_seq = 16
                work.ui.turn += 1
                work.models.ask.return_value = votes | {"sequence": "valid"}
                resumed = await self.admit("/resume 1")
                self.assertIsInstance(resumed, Continuation)
                self.assertEqual(resumed.history.frames, [work.desktop.frame])
                item.choose_focus(None)
                self.assertEqual(item.focus, (6,))
                work.desktop.dispatch.assert_not_awaited()

    async def phase_takeover(self):
        task = (await self.admit("Enable labels then show legend")).task
        task.install_plan(["Enable labels", "show legend"], phases=True, ordered=True)
        work = replace(self.work, task=task)
        work.history.start(task, work.ui.turn, self.show_view(1))
        task.choose_focus(None)
        await self.compare_step(work, 2, dict(progress="remaining", p1="visible", p2="remaining"))
        self.manager.interrupt(work.state, 1, work.desktop.frame, manual=True)
        self.show_view(3)
        work.desktop.image_seq = 3
        work.ui.turn += 1
        work.models.ask.return_value = dict(
            progress="remaining", sequence="valid", p1="visible", p2="remaining"
        )
        return work

    async def test_handback_restarts_comparison_from_fresh_visible_prefix_only(self):
        work = await self.phase_takeover()
        resumed = await self.admit("/resume 1")
        self.assertIsInstance(resumed, Continuation)
        self.assertEqual(resumed.history.frames, [work.desktop.frame])
        self.assertEqual(resumed.history.verified, {"p1"})
        work = replace(work, history=resumed.history)
        work.task.choose_focus(None)
        self.assertEqual(work.task.focus, (2,))
        verdict = await self.compare_step(work, 4, dict(progress="done", p1="retained", p2="visible"))
        self.assertEqual(verdict, "done")
        chronology = work.models.ask.await_args.args[0]["chronology"]
        self.assertEqual(chronology["steps"], [{"after_view": 1, "operation": "click"}])
        self.assertEqual(chronology["current_view"], 2)
        work.desktop.dispatch.assert_not_awaited()

    async def test_handback_can_finish_a_visible_manual_last_phase_without_input(self):
        work = await self.phase_takeover()
        work.models.ask.return_value.update(progress="done", p2="visible")
        self.assertIsNone(await self.admit("/resume 1"))
        self.assertEqual(work.task.completion, "visual")
        self.assertEqual(work.task.plan.last, ("visible", "visible"))
        work.desktop.dispatch.assert_not_awaited()

    async def test_handback_hidden_or_unsupported_prefix_requests_evidence_without_dispatch(self):
        for case in ("hidden", "unknown", "unlinked", "protected", "surface", "constraint"):
            with self.subTest(case=case):
                self.setUp()
                work = await self.phase_takeover()
                if case == "hidden":
                    work.models.ask.return_value["p1"] = "retained"
                elif case == "unknown":
                    work.models.ask.return_value["sequence"] = "unknown"
                elif case == "unlinked":
                    work.task.evidence.clear()
                elif case == "protected":
                    work.task.progress[0].protected = True
                elif case == "surface":
                    self.show_view(3, surface_seq=3)
                else:
                    work.task.plan.constraints = ("Preserve the theme",)
                self.assertIsNone(await self.admit("/resume 1"))
                self.assertTrue(work.task.handoff)
                self.assertIsNone(work.task.completion)
                self.assertIn("/new", work.ui.reply.call_args.args[0])
                work.desktop.dispatch.assert_not_awaited()

    async def test_cross_view_review_keeps_the_next_target_after_a_panel_switch(self):
        work = await self.begin_comparison(phases=True)
        for seq, first in [(2, "visible"), (3, "retained")]:
            result = await self.compare_step(
                work, seq, dict(progress="remaining", p1=first, p2="remaining")
            )
            self.assertEqual(result, "remaining")
        self.assertEqual(work.task.plan.context()["next"], 2)
        self.assertEqual(work.task.plan.last, ("retained", "remaining"))
        self.assertIsNone(work.task.completion)

    async def test_panel_switch_preserves_only_outstanding_results_for_planning(self):
        work = await self.begin_comparison(phases=True)
        for seq, first in [(2, "visible"), (3, "retained")]:
            work.task.choose_focus(None)
            await self.compare_step(work, seq, dict(progress="remaining", p1=first, p2="remaining"))
        view = Observation.capture(work.desktop, work.desktop.frame)
        self.assertEqual(
            reviewed_remainder(work, view),
            {
                "pending": [{"index": 2, "result": "show legend"}],
                "last_input_for": [2],
                "observed_inputs": 2,
            },
        )
        self.show_view(4)
        self.assertIsNone(reviewed_remainder(work, view))
        self.assertIsNone(
            reviewed_remainder(work, Observation.capture(work.desktop, work.desktop.frame))
        )

    async def test_remainder_excludes_uncertain_protected_or_unreviewed_inputs(self):
        work = await self.begin_comparison(phases=False)
        await self.compare_step(work, 2, dict(progress="remaining", g1="visible", g2="remaining"))
        view = Observation.capture(work.desktop, work.desktop.frame)
        self.assertEqual(
            reviewed_remainder(work, view)["pending"], [{"index": 2, "result": "show legend"}]
        )
        task = work.task
        for changes in (
            dict(resumed=True),
            dict(handoff=True),
            dict(last_reviewed=0),
            dict(external=True),
            dict(revision_pending=True),
            dict(status="paused"),
        ):
            with self.subTest(changes):
                self.assertIsNone(reviewed_remainder(replace(work, task=replace(task, **changes)), view))
        for changes in (
            dict(protected=True),
            dict(operation="send"),
            dict(outcome="acknowledged"),
            dict(version=0),
            dict(outcome="unconfirmed"),
        ):
            with self.subTest(changes):
                item = replace(task, progress=[replace(task.progress[0], **changes)])
                self.assertIsNone(reviewed_remainder(replace(work, task=item), view))

    async def test_ambiguous_phase_evidence_is_not_a_correction_opportunity(self):
        work = await self.begin_comparison(phases=True)
        await self.compare_step(work, 2, dict(progress="remaining", p1="unknown", p2="remaining"))
        view = Observation.capture(work.desktop, work.desktop.frame)
        self.assertIsNone(reviewed_remainder(work, view))

    async def test_retained_phase_needs_independent_prior_and_current_evidence(self):
        work = await self.begin_comparison(phases=True)
        votes = {"progress": "remaining", "p1": "visible", "p2": "remaining"}
        self.assertEqual(await self.compare_step(work, 2, votes), "remaining")
        self.assertNotIn("retained", work.models.ask.await_args.args[1]["p1"]["criteria"])
        work.task.choose_focus(None)
        self.assertEqual(work.task.focus, (2,))
        votes = {"progress": "done", "p1": "retained", "p2": "visible"}
        self.assertEqual(await self.compare_step(work, 3, votes), "done")
        state, questions, image = work.models.ask.await_args.args
        self.assertEqual(state["chronology"]["previously_verified"], ["p1"])
        self.assertIn("retained", questions["p1"]["criteria"])
        self.assertNotEqual(image, work.desktop.frame.image)
        self.assertEqual(work.task.completion, "visual")
        self.assertFalse(work.task.plan.stages[0].visible)
        self.assertTrue(work.task.plan.stages[0].retained)
        self.assertNotIn(work.desktop.frame.image, str(work.task.context()))
        work.task.interrupt_at(1, work.desktop.frame, True)
        self.assertIsNone(work.task.completion)

    async def test_conflict_or_lost_continuity_invalidates_prior_evidence(self):
        for case in (
            "changed",
            "document",
            "surface",
            "manual",
            "turn",
            "order",
            "constraint",
            "unknown",
            "version",
        ):
            with self.subTest(case=case):
                self.setUp()
                work = await self.begin_comparison(phases=False)
                first = {"progress": "remaining", "g1": "visible", "g2": "remaining"}
                self.assertEqual(await self.compare_step(work, 2, first), "remaining")
                votes = {"progress": "done", "g1": "retained", "g2": "visible"}
                match case:
                    case "changed":
                        votes["g1"] = "remaining"
                    case "document":
                        votes["continuity"] = "unknown"
                    case "manual":
                        work.task.interrupt_at(1, work.desktop.frame, True)
                    case "turn":
                        work.ui.turn += 1
                    case "order":
                        votes["sequence"] = "invalid"
                    case "constraint":
                        votes["c1"] = "violated"
                    case "unknown":
                        votes["c1"] = "unknown"
                    case "version":
                        work.task.amend("", "on canvas")
                self.assertEqual(
                    await self.compare_step(work, 3, votes, surface_seq=3 if case == "surface" else 0),
                    "unknown",
                )
                self.assertIsNone(work.task.completion)
                work.desktop.dispatch.assert_not_awaited()

    async def test_multiview_phases_need_an_independent_whole_goal_check(self):
        task = (await self.admit("Show chart then totals")).task
        work = replace(self.work, task=task)
        self.work.models.ask.return_value = {"p1": "visible", "p2": "remaining", "progress": "remaining"}
        plan = Plan(
            phases=["chart", "totals"],
            check_phase=True,
            more=True,
            alternatives=[{"op": "wait", "ms": 200}],
        )
        self.assertTrue(
            await check_plan(work, plan, plan.alternatives[0], {"allow_subgoals": True}, None)
        )
        self.assertIsNone(task.checklist)
        self.assertEqual(task.plan.context()["next"], 2)
        self.assertIsNone(task.completion)
        final = Plan(alternatives=[{"op": "done"}])
        self.assertFalse(await check_plan(work, final, final.alternatives[0], {}, None))
        work.models.ask.assert_awaited_once()
        work.desktop.frame = Frame(2, "window", "editor", "both", time.monotonic())
        work.desktop.image_revision = 2
        work.models.ask.return_value = {"p1": "visible", "p2": "visible", "progress": "done"}
        self.assertTrue(await check_plan(work, final, final.alternatives[0], {}, None))
        await self.manager.finish(work, 1, "typed")
        self.assertEqual(task.status, "finished")
        self.assertEqual(work.models.ask.await_count, 2)

    async def test_phase_review_is_invalidated_when_the_view_changes_mid_vote(self):
        item = (await self.admit("Inspect A then B")).task
        item.set_phases(["A", "B"])

        async def change(*args):
            self.work.desktop.image_revision += 1
            return {"progress": "done", "p1": "visible", "p2": "visible"}

        self.work.models.ask.side_effect = change
        final = Plan(alternatives=[{"op": "done"}])
        with self.assertRaisesRegex(Rejected, "View changed"):
            await check_plan(replace(self.work, task=item), final, final.alternatives[0], {}, None)
        self.assertIsNone(item.completion)
        self.assertFalse(item.evidence)

    async def test_obsolete_goal_cannot_resume_until_revised(self):
        item = (await self.admit("Inspect document")).task
        self.manager.interrupt(self.work.state, 1, self.frame, manual=True)
        self.work.desktop.frame = Frame(2, "window", "editor", "changed", time.monotonic())
        self.work.desktop.image_seq = self.work.desktop.frame.seq
        self.work.models.ask.return_value = {"progress": "obsolete"}
        await self.admit("/resume 1")
        self.assertTrue(item.obsolete)
        self.assertFalse(item.snapshot()["resumable"])
        self.assertIsNone(await self.admit("/resume 1"))
        self.work.models.ask.assert_awaited_once()
        await self.admit("/revise Inspect summary")
        self.assertFalse(item.obsolete)
        self.assertTrue(item.handoff)
        self.assertIsNone(self.manager.book.current)

    async def test_refused_protected_step_preserves_prior_stage_evidence(self):
        item = (await self.admit("Show totals and hide notes")).task
        item.set_subgoals(["Show totals", "hide notes"])
        item.choose_focus([1])
        self.manager.record_proposal("original", {"op": "click", "x": 0.3}, False)
        self.manager.record_receipt("original", True)
        self.manager.record_observation()
        previous = item.progress[0]
        self.manager.record_proposal("refused", {"op": "send"}, True)
        self.assertTrue(item.needs_review)
        self.manager.record_receipt("refused", False, not_delivered=True)
        self.manager.record_receipt("refused", True)
        self.assertFalse(item.needs_review or item.external)
        self.assertEqual(item.proposals, 2)
        self.assertEqual(item.progress, [previous])
        self.assertEqual(previous.outcomes, (1,))
        self.assertEqual(item.receipt, "acknowledged")

    async def test_rejected_revision_never_rebinds_the_native_request(self):
        item = (await self.admit("Inspect the report")).task
        self.manager.interrupt(self.work.state, 1, self.frame, manual=True)
        await self.admit("/revise Inspect the title")
        self.publish.assert_called_with(revised=item.id)
        self.publish.reset_mock()
        self.work.desktop.frame = Frame(2, "other", "editor", "other", time.monotonic())
        await self.admit("/revise Inspect the footer")
        self.publish.assert_not_called()
        self.assertEqual(item.revision, "Inspect the title")
        self.assertTrue(item.handoff)
