"""Session-level semantic decisions with local model doubles and no native writer."""

import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from doppio.domain.actions import Plan
from doppio.domain.decisions import InvalidPlan, Rejected
from doppio.domain.intents import Interpretation
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session
from tests.test_backend import config, plan


class SemanticSessions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.policy = DesktopModels(config(), Mock())
        self.policy.ask = AsyncMock(return_value={"intent": "semantic"})
        self.policy._reasoning = AsyncMock()
        self.parse = self.policy._reasoning.interpret_turn
        self.policy.reason = AsyncMock(
            return_value=Plan.model_validate({"alternatives": [{"op": "done"}], "say": "Done"})
        )
        self.policy.select = AsyncMock(side_effect=lambda p, *_: p.alternatives[0])
        self.s = Session(self.policy, self.events.append)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True, proactive=True)
        self.send("frame", app="editor", window="one", image="image", seq=1)
        self.s.scheduler.cancel("observe")

    def send(self, kind, **kw):
        self.s.accept(dict(event=kind, epoch=1, **kw))

    def replies(self):
        return [e["text"] for e in self.events if e["event"] == "reply"]

    def paused(self, name, queued=False):
        item = self.s.tasks.create(name, self.s.frame)
        item.status = "paused"
        item.queued = queued
        return item

    async def settle(self):
        for _ in range(12):
            await asyncio.sleep(0)

    async def say(self, *items, error=False):
        self.parse.return_value = json.dumps(dict(intents=items))
        self.events.clear()
        self.send("say", text="".join(i["text"] for i in items))
        await self.settle()
        errors = [e for e in self.events if e["event"] == "error"]
        self.assertEqual(bool(errors), error, self.events)
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    def test_single_operation_requires_exclusive_form_and_original_evidence(self):
        text = "Please cancel #12"
        one = dict(kind="cancel_task", reference="number", mention="#12")
        draft = Interpretation.parse(json.dumps(dict(single=one)), text)
        self.assertEqual([i.text for i in draft.intents], [text])
        for payload in (
            dict(intents=[one]),
            dict(single=one, intents=[]),
            dict(single=one, resolution="no_request"),
            dict(single=one | dict(text="cancel #12")),
            dict(single=one | dict(mention="#1")),
            dict(single=one | dict(target=12)),
            dict(single=[one]),
        ):
            with self.subTest(payload=payload), self.assertRaises(Rejected):
                Interpretation.parse(json.dumps(payload), text)

    async def test_empty_intent_can_be_reissued_once_before_admission(self):
        self.parse.side_effect = ["{}", '{"single":{"kind":"create_task","schedule":"now"}}']
        self.send("say", text="Show the legend")
        await self.settle()
        self.assertEqual(self.parse.await_count, 2)
        self.assertTrue(self.parse.await_args.args[0]["correct_intent_format"])
        self.assertEqual(len(self.s.tasks.records), 1)
        self.policy.reason.assert_awaited_once()

    async def test_intent_repair_has_a_limit_and_cannot_change_a_quote(self):
        for raw, calls in (("invalid", 2), ('{"intents":[{"kind":"create_task","text":"other"}]}', 1)):
            self.parse.reset_mock()
            self.parse.return_value = raw
            self.send("say", text="Show the legend")
            await self.settle()
            self.assertEqual(self.parse.await_count, calls)
            self.assertFalse(self.s.tasks.records)
            self.policy.reason.assert_not_awaited()

    async def test_intent_repair_discards_a_changed_window(self):
        async def interpret(state):
            if not state.get("correct_intent_format"):
                return "{}"
            self.send("frame", app="editor", window="two", image="new", seq=2)
            return '{"single":{"kind":"create_task","schedule":"now"}}'

        self.parse.side_effect = interpret
        self.send("say", text="Show the legend")
        await self.settle()
        self.assertEqual(self.parse.await_count, 2)
        self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_awaited()

    async def test_listed_single_operation_accepts_an_exact_ordinal_with_classifier(self):
        first, second = self.paused("Calendar"), self.paused("Trip")
        self.send("say", text="/tasks")
        self.parse.return_value = json.dumps(
            dict(single=dict(kind="cancel_task", reference="listed", mention="第一项"))
        )
        self.send("say", text="取消第一项")
        await self.settle()
        self.assertEqual((first.status, second.status), ("paused", "cancelled"))

    async def test_explicit_task_number_does_not_end_the_session(self):
        item = self.paused("Calendar")
        self.policy.ask.return_value = dict(intent="stop", composition="single")
        self.parse.return_value = json.dumps(dict(single=dict(kind="stop_session")))
        self.s.heard("final", "Stop #1")
        await self.settle()
        self.parse.assert_awaited_once()
        self.assertTrue(self.s.active)
        self.assertEqual(item.status, "paused")
        self.assertTrue(any(e["event"] == "question" for e in self.events))

    async def test_mode_and_focused_constraint_use_local_admission_without_replanning(self):
        for route, value in (("mute_session", True), ("unmute_session", False)):
            self.policy.ask.return_value = dict(intent=route, composition="single")
            self.send("say", text="Change the narration setting")
            await self.settle()
            self.assertEqual(self.s.turns.muted, value)
        item = self.paused("Calendar")
        self.s.tasks.interrupted = item
        self.policy.ask.return_value = dict(intent="update_constraint", composition="single")
        self.send("say", text="Preserve all attachments")
        await self.settle()
        self.assertEqual(item.changes, [("constraint", "Preserve all attachments")])
        self.assertEqual(item.status, "paused")
        self.parse.assert_not_awaited()
        self.policy.reason.assert_not_awaited()

    async def test_single_response_does_not_override_compound_or_queue_votes(self):
        for shape in ("compound", "queue", "queue_many"):
            self.policy.ask.return_value = dict(intent="command", composition=shape)
            self.parse.return_value = json.dumps(dict(single=dict(kind="create_task", schedule="now")))
            self.events.clear()
            self.send("say", text="Review the calendar")
            await self.settle()
            self.assertTrue(any(e["event"] == "question" for e in self.events))
            self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_awaited()

    async def test_progress_detour_and_explicit_return_require_current_parent_view(self):
        started = asyncio.Event()

        async def plan_step(state, image, **kwargs):
            if not started.is_set():
                started.set()
                await asyncio.Event().wait()
            return Plan(alternatives=[{"op": "done"}], say="Reviewed")

        self.policy.reason.side_effect = plan_step
        self.policy.ask.return_value = dict(intent="command", composition="single")
        self.send("say", text="Review the draft")
        await asyncio.wait_for(started.wait(), 1)
        parent = self.s.tasks.current
        original = self.s.jobs["work"]
        self.policy.ask.return_value = dict(interruption="progress")
        self.send("say", text="Progress?")
        await self.settle()
        self.assertIs(self.s.jobs["work"], original)
        self.assertIs(self.s.tasks.current, parent)
        self.assertIn(parent.goal, self.replies()[-1])
        self.assertFalse(any(e["event"] == "action" for e in self.events))

        self.policy.ask.side_effect = [
            dict(interruption="interrupt"),
            dict(intent="semantic", composition="compound"),
        ]
        await self.say(
            dict(kind="pause_task", reference="focus", text="Pause that, "),
            dict(kind="create_task", text="review the outline first", schedule="insert"),
        )
        self.assertTrue(original.cancelled())
        child = self.s.tasks.records[2]
        self.assertEqual((parent.status, child.parent, child.status), ("paused", parent.id, "finished"))
        self.assertEqual(self.s.tasks.offered, parent.id)

        self.send("frame", app="editor", window="two", image="unrelated", seq=2)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(parent.status, "paused")
        self.assertEqual(self.policy.reason.await_count, 2)
        self.send("frame", app="editor", window="one", image="updated", seq=3)
        self.send("controls", window="one", seq=3, items=[], incomplete=True)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertFalse(parent.resumed)
        self.assertEqual(self.policy.reason.await_count, 2)

        self.send("frame", app="editor", window="one", image="current", seq=4)
        self.send("controls", window="one", seq=4, items=[])
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(self.policy.reason.await_count, 3)
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "current")
        self.assertIn(parent.goal, state["current_request"])
        self.assertNotIn(child.goal, state["current_request"])
        self.assertTrue(parent.resumed)
        self.assertEqual([t.status for t in self.s.tasks.records.values()], ["finished", "finished"])
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_explicit_pause_insert_preserves_parent_and_return_reference(self):
        other = self.paused("Calendar")
        parent = self.paused("Draft")
        self.s.tasks.interrupted = parent
        await self.say(
            dict(kind="pause_task", text="Set that aside, ", reference="focus"),
            dict(kind="create_task", text="check the forecast first", schedule="insert"),
        )
        child = self.s.tasks.records[3]
        self.assertEqual((child.parent, child.status), (parent.id, "finished"))
        self.assertEqual(self.s.tasks.offered, parent.id)
        self.assertEqual(self.s.turns.capture().recent, parent.id)
        self.assertIn("/resume 2", self.replies()[-1])
        self.send("frame", app="editor", window="one", image="fresh", seq=2)
        await self.say(dict(kind="resume_task", text="Go back to that one", reference="recent"))
        self.assertTrue(self.parse.await_args.args[0]["return_offer"])
        self.assertEqual((parent.status, other.status), ("finished", "paused"))
        self.assertTrue(parent.resumed)

    async def test_pause_insert_and_queue_still_offers_return_without_auto_execution(self):
        parent = self.paused("Slides")
        self.s.tasks.interrupted = parent
        self.s.tasks.automatic = True
        await self.say(
            dict(kind="pause_task", text="暂停，", reference="focus"),
            dict(kind="create_task", text="先查日历，", schedule="insert"),
            dict(kind="create_task", text="再排队整理表格", schedule="queue"),
        )
        self.assertEqual(self.s.tasks.records[2].parent, parent.id)
        self.assertTrue(self.s.tasks.records[3].queued)
        self.assertEqual(self.s.tasks.offered, parent.id)
        self.assertEqual(self.s.turns.capture().recent, parent.id)
        self.assertFalse(parent.resumed)
        self.policy.reason.assert_awaited_once()

    async def test_pause_does_not_parent_an_independent_goal(self):
        parent = self.paused("Calendar")
        self.s.tasks.interrupted = parent
        await self.say(
            dict(kind="pause_task", reference="focus", text="Pause this. "),
            dict(kind="create_task", schedule="now", text="Start a separate document."),
        )
        self.assertIsNone(self.s.tasks.records[2].parent)
        self.assertIsNone(self.s.tasks.offered)
        self.assertEqual(parent.status, "paused")

    async def test_nonadjacent_insert_does_not_inherit_a_detached_parent(self):
        parent = self.paused("Calendar")
        self.s.tasks.interrupted = parent
        await self.say(
            dict(kind="pause_task", reference="focus", text="Pause this. "),
            dict(kind="create_task", schedule="queue", text="Queue a summary. "),
            dict(kind="create_task", schedule="insert", text="Check the menu first."),
        )
        self.assertIsNone(self.s.tasks.records[3].parent)
        self.assertIsNone(self.s.tasks.offered)

    async def test_confirmed_plain_queue_only_saves_the_committed_text(self):
        self.policy.ask.return_value = dict(intent="queue_only", composition="plain_queue")
        self.send("say", text="Queue a review for later")
        await self.settle()
        item = self.s.tasks.records[1]
        self.assertTrue(item.queued)
        self.assertEqual(item.goal, "Queue a review for later")
        self.assertEqual(item.status, "paused")
        self.policy.reason.assert_not_awaited()
        self.parse.assert_not_awaited()

    async def test_plain_spoken_reference_cannot_silently_accept_an_offer(self):
        first, second = self.paused("Calendar"), self.paused("Trip")
        self.s.tasks.offered = first.id
        self.policy.ask.side_effect = [
            dict(intent="resume_task", composition="single"),
            dict(task_number="t2"),
        ]
        self.s.heard("final", "Resume task two")
        await self.settle()
        self.assertTrue(second.resumed)
        self.assertFalse(first.resumed)
        self.parse.assert_not_awaited()
        self.assertEqual(self.policy.ask.await_count, 2)

    async def test_single_number_route_verifies_evidence_and_never_retargets(self):
        first, second = self.paused("A"), self.paused("B")
        self.policy.ask.return_value = dict(intent="cancel", composition="by_number")
        self.s.heard("final", "Stop task #12.")
        await self.settle()
        self.assertEqual((first.status, second.status), ("paused", "paused"))
        self.assertTrue(any(e["event"] == "question" for e in self.events))
        self.s.heard("final", "Cancel job #2.")
        await self.settle()
        self.assertEqual((first.status, second.status), ("paused", "cancelled"))
        self.parse.assert_not_awaited()
        self.policy.reason.assert_not_awaited()

    async def test_question_first_waits_without_planning_and_keeps_one_task(self):
        await self.say(
            dict(
                kind="create_task",
                schedule="now",
                ask_first="Which region?",
                text="Change region, ask me which one before starting",
            )
        )
        item = self.s.tasks.records[1]
        self.assertEqual(item.status, "waiting")
        self.assertEqual(item.question["question"], "Which region?")
        self.policy.reason.assert_not_awaited()
        self.assertTrue(any(e["event"] == "question" for e in self.events))
        self.policy.ask.return_value = dict(intent="command", composition="single")
        self.send("say", text="West")
        await self.settle()
        self.assertEqual(len(self.s.tasks.records), 1)
        self.assertEqual(item.status, "finished")
        self.policy.reason.assert_awaited_once()

    async def test_question_first_cannot_mix_with_another_effect(self):
        await self.say(
            dict(kind="create_task", text="Do this, ", schedule="now"),
            dict(kind="create_task", text="ask before doing that", schedule="now", ask_first="Which?"),
            error=True,
        )
        self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_awaited()

    async def test_failed_detour_never_offers_parent_or_runs_a_deferred_step(self):
        original = self.paused("Project")
        self.s.tasks.interrupted = original
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "fail"}], "say": "Cannot verify the new task"}
        )
        await self.say(
            dict(kind="pause_task", reference="focus", text="Hold that, "),
            dict(kind="create_task", schedule="insert", text="check the calendar first, "),
            dict(kind="create_task", schedule="queue", text="queue minutes afterwards"),
        )
        self.assertEqual(len(self.s.tasks.records), 2)
        self.assertNotEqual(self.s.tasks.records[2].status, "finished")
        self.assertIsNone(self.s.tasks.offered)
        self.assertIsNone(self.s.turns.capture().recent)
        self.assertEqual(original.status, "paused")

    async def test_recent_parent_is_invalidated_by_a_new_revision(self):
        original = self.paused("Project")
        self.s.tasks.interrupted = original
        await self.say(dict(kind="create_task", schedule="insert", text="Read the chart first"))
        self.assertEqual(self.s.turns.capture().recent, original.id)
        original.amend("Use another document", "")
        await self.say(dict(kind="cancel_task", text="Cancel it", reference="recent"))
        self.assertNotIn("return_offer", self.parse.await_args.args[0])
        self.assertEqual(original.status, "paused")
        self.assertTrue(self.s.turns.pending)

    async def test_queue_metadata_requires_structured_parsing(self):
        self.policy.ask.return_value = dict(intent="queue_only", composition="queue")
        await self.say(
            dict(kind="create_task", schedule="queue", priority="high", text="Queue it at high priority")
        )
        self.parse.assert_awaited_once()
        self.assertEqual(self.s.tasks.records[1].priority, "high")
        self.policy.reason.assert_not_awaited()

    async def test_two_numbers_never_offer_single_number_routing(self):
        first = self.paused("March")
        second = self.paused("April")
        self.policy.ask.return_value = dict(intent="cancel", composition="reference")
        await self.say(
            dict(kind="cancel_task", text="Cancel #1 or #2", reference="number", mention="#1")
        )
        self.assertNotIn("by_number", self.policy.ask.await_args.args[1]["composition"]["criteria"])
        self.assertEqual((first.status, second.status), ("paused", "paused"))
        self.assertTrue(self.s.turns.pending)

    async def test_ask_first_must_be_a_standalone_immediate_question(self):
        for op in (
            dict(kind="create_task", schedule="queue"),
            dict(kind="reply"),
            dict(kind="resume_task"),
        ):
            with self.subTest(op=op), self.assertRaises(Rejected):
                Interpretation.parse(
                    json.dumps({"single": dict(op, ask_first="Which?")}), "Choose something"
                )

    async def test_fresh_managed_goal_can_correct_one_malformed_plan_before_selection(self):
        self.policy.reason.side_effect = [InvalidPlan(), plan("done")]
        await self.say(dict(kind="create_task", schedule="now", text="Check the report"))
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertTrue(self.policy.reason.await_args.args[0]["correct_plan_format"])
        self.policy.select.assert_awaited_once()

    async def test_managed_goal_cannot_keep_retrying_bad_plans(self):
        self.policy.reason.side_effect = InvalidPlan()
        await self.say(dict(kind="create_task", schedule="now", text="Check the report"), error=True)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.policy.select.assert_not_awaited()

    async def test_malformed_plan_for_a_resumed_task_cannot_trigger_a_new_attempt(self):
        item = self.paused("Report")
        self.policy.reason.side_effect = InvalidPlan()
        await self.say(dict(kind="resume_task", reference="focus", text="Continue"), error=True)
        self.assertTrue(item.resumed)
        self.policy.reason.assert_awaited_once()
        self.policy.select.assert_not_awaited()

    async def test_lossless_ordered_resolution_and_constraint_after_aside(self):
        a = self.paused("周报")
        b = self.paused("三月发票")
        c = self.paused("五月发票")
        await self.say(
            dict(kind="cancel_task", reference="name", mention="周报", text="取消周报，"),
            dict(
                kind="resume_task",
                reference="name",
                mention="发票",
                text="恢复发票，不删原件",
                constraint="不删原件",
            ),
        )
        self.assertEqual(a.status, "paused")
        self.assertIn("#3", self.replies()[-1])
        self.assertNotIn("#1", self.replies()[-1])
        self.assertIsNotNone(self.s.turns.pending)
        await self.say(dict(kind="query_tasks", view="list", text="还有哪些任务？"))
        self.assertIsNotNone(self.s.turns.pending)
        await self.say(dict(kind="answer", answer_type="select", choice=c.id, text="五月的"))
        self.assertEqual((a.status, b.status, c.status), ("cancelled", "paused", "finished"))
        self.assertIn(("constraint", "不删原件"), c.changes)
        self.assertIsNone(self.s.turns.pending)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertNotIn("取消周报", str(self.policy.reason.await_args))

    async def test_number_selection_does_not_survive_revision_or_takeover(self):
        a = self.paused("March")
        self.paused("May")
        q = dict(kind="cancel_task", reference="unknown", text="Cancel the first one we mentioned")
        await self.say(q)
        a.amend("June", "")
        self.send("say", text="#1")
        await self.settle()
        self.assertIsNone(self.s.turns.pending)
        self.assertEqual(a.status, "paused")
        await self.say(q)
        self.send("takeover", serial=1)
        self.assertIsNone(self.s.turns.pending)
        self.assertEqual(a.status, "paused")
        await self.say(q)
        self.send("say", text="#1")
        await self.settle()
        self.assertEqual(a.status, "cancelled")

    async def test_invalid_later_reference_never_partially_cancels(self):
        a = self.paused("draft")
        b = self.paused("budget")
        b.blocked = True
        await self.say(
            dict(kind="cancel_task", reference="number", mention="#1", text="cancel #1 "),
            dict(kind="resume_task", reference="number", mention="#2", text="then resume #2"),
            error=True,
        )
        self.assertEqual((a.status, b.status), ("paused", "paused"))
        self.policy.reason.assert_not_called()

    async def test_queued_watch_orders_work_without_authorizing_input(self):
        await self.say(
            dict(kind="watch_task", text="When the download finishes, "),
            dict(kind="create_task", schedule="queue", after_watch=True, text="install it"),
        )
        watch, dependent = self.s.tasks.records.values()
        self.assertEqual(
            (watch.status, dependent.queued, dependent.dependencies), ("watching", True, (watch.id,))
        )
        self.assertTrue(self.s.tasks.blockers(dependent))
        self.s.tasks.complete_watch(watch)
        self.assertFalse(self.s.tasks.blockers(dependent))
        self.assertEqual(dependent.status, "paused")
        self.policy.reason.assert_not_called()

    async def test_reprioritize_dependency_and_cycle_check(self):
        a = self.paused("invoices", True)
        b = self.paused("budget", True)
        await self.say(
            dict(
                kind="reschedule_task",
                text="Prioritize invoices after budget",
                reference="name",
                mention="invoices",
                priority="high",
                after="budget",
            )
        )
        self.assertEqual((a.priority, a.dependencies), ("high", (b.id,)))
        await self.say(
            dict(
                kind="reschedule_task",
                text="Queue budget after invoices",
                reference="name",
                mention="budget",
                after="invoices",
                priority="low",
            ),
            error=True,
        )
        self.assertEqual((b.priority, b.dependencies), ("normal", ()))
        self.assertEqual(len(self.s.tasks.records), 2)

    async def test_interrupted_corrections_replan_once_on_both_routes(self):
        for kind, field in (("revise_task", "revision"), ("supplement_task", "detail")):
            for route in (kind, "semantic"):
                with self.subTest(route=route, kind=kind):
                    item = self.s.tasks.begin("Check the report", self.s.frame)
                    self.policy.ask.return_value = {"intent": route}
                    self.policy.reason.reset_mock()
                    await self.say(dict(kind=kind, text="Only the summary", reference="focus"))
                    self.assertEqual(item.changes, [(field, "Only the summary")])
                    self.assertTrue(item.resumed)
                    self.assertEqual(item.status, "finished")
                    self.policy.reason.assert_awaited_once()

    async def test_handoff_and_detached_edits_never_reclaim_control(self):
        item = self.paused("Check the report")
        for manual in (False, True):
            if manual:
                item.handoff = True
                self.s.tasks.interrupted = item
            for route in ("semantic", "revise_task"):
                with self.subTest(manual=manual, route=route):
                    self.policy.ask.return_value = {"intent": route}
                    await self.say(dict(kind="revise_task", text="Only the title", reference="focus"))
                    self.assertEqual(item.status, "paused")
                    self.assertEqual(item.handoff, manual)
                    self.policy.reason.assert_not_called()
        self.assertEqual(len(item.changes), 4)

    async def test_grouped_edits_without_control_restrict_only_the_edited_tasks(self):
        budget = self.paused("budget")
        report = self.paused("report")
        chart = self.paused("chart")
        untouched = self.paused("notes")
        self.s.settings = replace(self.s.settings, control=False)
        await self.say(
            dict(kind="revise_task", text="Update the budget. ", reference="name", mention="budget"),
            dict(
                kind="supplement_task", text="Use the final report. ", reference="name", mention="report"
            ),
            dict(
                kind="update_constraint",
                text="Keep the chart intact.",
                reference="name",
                mention="chart",
            ),
        )
        for item in (budget, report, chart):
            self.assertTrue(item.guidance_only)
            self.assertEqual(item.status, "paused")
        self.assertFalse(untouched.guidance_only)
        self.policy.reason.assert_not_awaited()

    async def test_constrained_resume_without_control_stays_guidance_only_if_review_must_wait(self):
        item = self.paused("budget")
        item.interrupt_at(self.s.epoch, self.s.frame, True)
        self.s.settings = replace(self.s.settings, control=False)
        await self.say(
            dict(
                kind="resume_task",
                text="Resume the budget without sharing.",
                reference="name",
                mention="budget",
                constraint="without sharing",
            )
        )
        self.assertEqual(item.changes, [("constraint", "without sharing")])
        self.assertTrue(item.guidance_only)
        self.assertTrue(item.handoff)
        self.assertFalse(item.resumed)
        self.policy.reason.assert_not_awaited()

    async def test_grouped_edits_apply_before_explicit_resume(self):
        item = self.s.tasks.begin("Check the report", self.s.frame)
        await self.say(
            dict(kind="revise_task", text="Only the summary, ", reference="focus"),
            dict(kind="supplement_task", text="in French, ", reference="previous"),
            dict(kind="resume_task", text="then continue.", reference="previous"),
        )
        self.assertEqual(item.status, "finished")
        self.policy.reason.assert_awaited_once()
        self.assertEqual(len(self.policy.reason.await_args.args[0]["resumed_task"]["changes"]), 2)

    async def test_edits_keep_identity_and_invalidate_only_current_requirements(self):
        a = self.paused("budget")
        await self.say(
            dict(kind="revise_task", text="Change budget to June. ", reference="name", mention="budget"),
            dict(kind="supplement_task", text="Add sources. ", reference="previous"),
            dict(kind="update_constraint", text="Do not overwrite it.", reference="previous"),
        )
        self.assertEqual([k for k, _ in a.changes], ["revision", "detail", "constraint"])
        self.assertEqual(a.spec.version, 4)
        self.assertEqual(a.status, "paused")
        self.assertEqual(len(self.s.tasks.records), 1)

    async def test_stale_answer_during_parse_cannot_become_a_new_task(self):
        self.s.state.ask("Draft a letter", "To whom?", None)

        async def replace_question(_):
            self.s.state.ask("New letter", "To whom?", None)
            return json.dumps({"intents": [{"kind": "answer", "text": "Mary", "answer_type": "value"}]})

        self.parse.side_effect = replace_question
        await self.say(dict(kind="answer", text="Mary"), error=True)
        self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_called()

    async def test_question_about_current_selection_gets_a_view_not_a_task_goal(self):
        task = self.paused("Select italics")
        other = self.paused("An unrelated private task")
        self.policy.ask.side_effect = [{"intent": "semantic"}, {"evidence_source": "visible"}]
        await self.say(dict(kind="reply", text="Which font style is selected? No edits."))
        check = self.policy.ask.await_args
        self.assertEqual(set(check.args[0]), {"current_request"})
        self.assertNotIn(other.goal, str(check))
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "image")
        self.assertTrue(state["reply_only"])
        self.assertEqual(set(state["available_ops"]), {"done", "fail"})
        self.assertEqual((task.status, other.status), ("paused", "paused"))

    async def test_pending_order_survives_visible_and_text_questions(self):
        self.paused("Review the title")
        await self.say(dict(kind="create_task", text="Review the footer too"))
        draft = self.s.turns.pending
        self.assertIsNotNone(draft)
        self.policy.ask.side_effect = [{"evidence_source": "visible"}, {"evidence_source": "text"}]
        await self.say(dict(kind="reply", text="Which style is selected?"))
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "image")
        self.assertEqual(set(state["available_ops"]), {"done", "fail"})
        self.assertEqual(set(self.policy.ask.await_args.args[0]), {"current_request"})
        self.assertIs(self.s.turns.pending, draft)
        await self.say(dict(kind="reply", text="What did I ask you to review?"))
        self.assertFalse(self.policy.reason.await_args.args[1])
        self.assertIs(self.s.turns.pending, draft)
        self.send("say", text="#2")
        await self.settle()
        self.assertTrue(self.s.tasks.records[2].queued)
        self.assertIsNone(self.s.turns.pending)

    async def test_pending_order_without_live_tasks_still_requires_current_evidence(self):
        await self.say(dict(kind="create_task", text="Prepare an outline"))
        draft = self.s.turns.pending
        self.assertIsNotNone(draft)
        self.policy.ask.return_value = {"evidence_source": "unclear"}
        await self.say(dict(kind="reply", text="Which one is selected?"), error=True)
        self.policy.reason.assert_not_awaited()
        self.assertIs(self.s.turns.pending, draft)

    async def test_pending_reference_survives_a_stale_screen_answer(self):
        first = self.paused("First report")
        other = self.paused("Second report")
        await self.say(
            dict(kind="pause_task", text="Pause the report", reference="name", mention="report")
        )
        draft = self.s.turns.pending
        self.assertIsNotNone(draft)

        async def repaint(state, questions):
            self.send("frame", app="editor", window="one", image="changed", seq=2)
            return {"evidence_source": "visible"}

        self.policy.ask.side_effect = repaint
        await self.say(dict(kind="reply", text="Which title is highlighted?"), error=True)
        self.assertIs(self.s.turns.pending, draft)
        self.assertEqual((first.status, other.status), ("paused", "paused"))
        self.policy.reason.assert_not_awaited()

    async def test_earlier_requirement_does_not_request_pixels(self):
        self.paused("Choose a font")
        self.policy.ask.side_effect = [{"intent": "semantic"}, {"evidence_source": "text"}]
        await self.say(dict(kind="reply", text="Which font did I request?"))
        self.assertFalse(self.policy.reason.await_args.args[1])

    async def test_changed_view_during_evidence_choice_never_reaches_the_planner(self):
        self.paused("Choose a font")

        async def decide(state, questions):
            if "evidence_source" in questions:
                self.send("frame", app="editor", window="two", image="different", seq=2)
                return {"evidence_source": "visible"}
            return {"intent": "semantic"}

        self.policy.ask.side_effect = decide
        await self.say(dict(kind="reply", text="What is currently selected?"), error=True)
        self.policy.reason.assert_not_awaited()

    async def test_lost_constraint_cannot_resume_a_numbered_task(self):
        one = self.paused("Format the title")
        other = self.paused("Review the table")
        self.policy.ask.return_value = {"intent": "update_constraint", "composition": "reference"}
        await self.say(
            dict(
                kind="pause_task",
                text="Preserve the text in #1 and keep it paused.",
                reference="number",
                mention="#1",
            ),
            error=True,
        )
        self.assertTrue(one.revision_pending)
        self.assertFalse(other.revision_pending)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertFalse(one.snapshot()["resumable"])
        self.policy.reason.assert_not_awaited()

    async def test_restriction_only_vote_cannot_gain_a_resume(self):
        for shape in ("reference", "by_number"):
            with self.subTest(shape=shape):
                item = self.paused("Format the title")
                number = f"#{item.id}"
                self.policy.ask.return_value = {"intent": "update_constraint", "composition": shape}
                await self.say(
                    dict(
                        kind="update_constraint",
                        text=f"Preserve the text in {number}, ",
                        reference="number",
                        mention=number,
                    ),
                    dict(kind="resume_task", text="keep it paused.", reference="previous"),
                    error=True,
                )
                self.assertTrue(item.revision_pending)
                self.assertFalse(item.changes)
                self.assertEqual(item.status, "paused")
                self.policy.reason.assert_not_awaited()

    async def test_compound_vote_can_apply_a_restriction_then_resume(self):
        item = self.paused("Review the title")
        self.policy.ask.return_value = {"intent": "update_constraint", "composition": "compound"}
        await self.say(
            dict(
                kind="update_constraint",
                text="Preserve the text in #1, ",
                reference="number",
                mention="#1",
            ),
            dict(kind="resume_task", text="then continue.", reference="previous"),
        )
        self.assertFalse(item.revision_pending)
        self.assertEqual(item.changes, [("constraint", "Preserve the text in #1, ")])
        self.policy.reason.assert_awaited_once()

    async def test_malformed_change_uses_local_id_for_hold_only(self):
        first = self.paused("Task one")
        second = self.paused("Task two")
        await self.say(
            dict(kind="update_constraint", text="Do not edit #2", reference="number", mention="#1"),
            error=True,
        )
        self.assertFalse(first.revision_pending)
        self.assertTrue(second.revision_pending)
        self.assertFalse(first.changes or second.changes)

    async def test_missing_reference_does_not_offer_a_different_task(self):
        first = self.paused("Task one")
        second = self.paused("Task two")
        await self.say(
            dict(kind="update_constraint", text="Do not edit #2", reference="unknown"), error=True
        )
        self.assertIsNone(self.s.turns.pending)
        self.assertFalse(first.revision_pending)
        self.assertTrue(second.revision_pending)

    async def test_foreign_window_never_owns_a_failed_constraint(self):
        first = self.paused("Task one")
        first.target = ("other", "other", None)
        second = self.paused("Task two")
        await self.say(
            dict(kind="update_constraint", text="Do not edit #1", reference="number", mention="#2"),
            error=True,
        )
        self.assertFalse(first.revision_pending or second.revision_pending)

    async def test_visible_screen_answer_has_no_task_or_scroll_authority(self):
        self.parse.return_value = '{"single":{"kind":"ask_screen","scope":"visible"}}'
        self.send("say", text="Which heading is visible?")
        await self.settle()
        self.assertFalse(self.s.tasks.records)
        self.assertNotIn("scroll", self.policy.reason.await_args.args[0]["available_ops"])
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_refreshed_window_cannot_turn_guidance_into_a_structured_edit(self):
        self.s.settings = replace(self.s.settings, continuous=True)
        self.s.intents.route_applications = True
        key = "a" * 16
        self.send(
            "frame",
            app="editor",
            window="one",
            image="image",
            seq=2,
            target=key,
            windows=[
                dict(key=key, name="Editor", front=True),
                dict(key="b" * 16, name="Preview", front=False),
            ],
        )

        async def vote(state, questions):
            if self.policy.ask.await_count == 1:
                self.send(
                    "controls",
                    window="one",
                    seq=2,
                    items=[dict(id="c" * 16, role="AXButton", label="Next")],
                )
                return dict(
                    intent="command",
                    composition="single",
                    routing="guide",
                    window="ask",
                    visibility="inspect",
                )
            return dict(intent="semantic", composition="single")

        self.policy.ask.side_effect = vote
        await self.say(
            dict(kind="create_task", text="Zeig mir die Schaltfläche Next", schedule="now"), error=True
        )
        self.assertEqual(self.policy.ask.await_count, 2)
        self.parse.assert_not_awaited()
        self.policy.reason.assert_not_awaited()
        self.assertFalse(self.s.tasks.records)

    async def test_structured_annotation_cannot_start_a_writable_task(self):
        self.policy.ask.return_value = {"intent": "command", "composition": "compound"}
        self.policy.reason.return_value = plan("click", x=0.5, y=0.5)
        await self.say(
            dict(kind="create_task", schedule="now", text="Point to the Save button. "),
            dict(kind="create_task", schedule="queue", text="Queue the next draft."),
            error=True,
        )
        self.assertEqual(self.policy.reason.await_args.kwargs["mode"], "guide")
        self.assertTrue(self.s.tasks.records[1].guidance_only)
        self.assertEqual(len(self.s.tasks.records), 1)
        self.policy.select.assert_not_awaited()

    async def test_structured_resume_preserves_guidance_even_when_the_goal_was_writable(self):
        item = self.paused("Export the page")
        self.policy.reason.return_value = plan("click", x=0.5, y=0.5)
        await self.say(
            dict(
                kind="resume_task",
                reference="number",
                mention="#1",
                text="Resume #1 and only point to the Export button.",
                constraint="only point to the Export button",
            ),
            error=True,
        )
        self.assertTrue(item.guidance_only)
        self.assertEqual(self.policy.reason.await_args.kwargs["mode"], "guide")
        self.policy.select.assert_not_awaited()

    async def test_guidance_is_scoped_to_the_individual_clause_and_excludes_quoted_content(self):
        await self.say(
            dict(kind="create_task", schedule="queue", text="稍后圈出保存按钮。"),
            dict(kind="create_task", schedule="queue", text='Then type "Point to the Save button".'),
        )
        self.assertTrue(self.s.tasks.records[1].guidance_only)
        self.assertFalse(self.s.tasks.records[2].guidance_only)

    async def test_read_only_and_guidance_reject_application_writes(self):
        for kind, settings in (("guide", {"form": "point"}), ("ask_screen", {"scope": "document"})):
            with self.subTest(kind=kind):
                self.policy.reason.return_value = plan("click", x=0.5, y=0.5)
                await self.say(dict(kind=kind, text="Explain it", **settings), error=True)
                self.assertNotIn("click", self.policy.reason.await_args.args[0]["available_ops"])
        self.assertEqual(len(self.s.tasks.records), 1)

    async def test_failed_first_task_blocks_following_cancel(self):
        a = self.paused("budget")
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "fail"}], "say": "Could not complete"}
        )
        await self.say(
            dict(kind="create_task", schedule="now", text="Draft an invitation, "),
            dict(kind="cancel_task", reference="name", mention="budget", text="then cancel budget"),
        )
        self.assertEqual(a.status, "paused")
        self.assertIn("stopped", self.replies()[-1])

    async def test_mute_and_constraint_are_independent(self):
        t = self.paused("draft")
        await self.say(
            dict(kind="set_mode", mode="mute", text="Be quiet, "),
            dict(
                kind="update_constraint", text="don't send the draft", reference="name", mention="draft"
            ),
        )
        self.assertTrue(self.s.turns.muted)
        self.assertEqual(t.changes, [("constraint", "don't send the draft")])
        self.assertEqual(t.status, "paused")
        self.policy.reason.assert_not_called()
        await self.say(dict(kind="set_mode", mode="unmute", text="Speak again"))
        self.assertFalse(self.s.turns.muted)

    async def test_late_result_after_supersession_cannot_commit(self):
        a = self.paused("invoices")
        started = asyncio.Event()

        async def slow(_):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return json.dumps(
                    dict(intents=[dict(kind="cancel_task", text="Cancel invoices", reference="focus")])
                )

        self.parse.side_effect = slow
        self.send("say", text="Cancel invoices")
        await asyncio.wait_for(started.wait(), 1)
        self.send("takeover", serial=1)
        await self.settle()
        self.assertEqual(a.status, "paused")

    async def running(self, vote, voice=False):
        start = asyncio.Event()
        finish = asyncio.Event()

        async def work():
            await start.wait()
            await self.s.desktop.dispatch(dict(op="click", x=0.4, y=0.5), self.s.frame)

        async def ask(*args):
            if "interruption" in args[1]:
                await finish.wait()
                return {"interruption": vote}
            return {"intent": "pause_task"}

        self.policy.ask.side_effect = ask
        t = self.s.tasks.begin("Draft", self.s.frame)
        job = self.s.start("work", work())
        if voice:
            self.s.cfg.runtime.speech_interruption = "selective"
            self.s.heard("start", "")
            self.s.heard("final", "How far?" if vote == "progress" else "Wait")
        else:
            self.send("say", text="Progress?" if vote == "progress" else "Pause")
        start.set()
        await self.settle()
        self.assertFalse(self.s._output_ready.is_set())
        self.assertFalse(self.s.pending)
        finish.set()
        await self.settle()
        return t, job

    async def test_question_advances_native_turn_but_keeps_same_job(self):
        turn = self.s.turn
        t, job = await self.running("progress", voice=True)
        self.assertIs(self.s.jobs["work"], job)
        self.assertEqual(t.status, "running")
        self.assertEqual(self.s.turn, turn + 1)
        self.assertIn("#1", self.replies()[-1])
        self.assertEqual(len(self.s.pending), 1)

    async def test_interrupt_cancels_held_dispatch(self):
        t, job = await self.running("interrupt")
        self.assertTrue(job.cancelled())
        self.assertEqual(t.status, "paused")
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_typed_lookup_and_session_mute_share_one_owner_without_rerouting(self):
        item = self.s.tasks.begin("Check title", self.s.frame)
        self.paused("Check notes")
        work = self.s.start("work", asyncio.Event().wait())
        self.events.clear()
        for choice, text in (("list", "List tasks"), ("silent", "Keep working silently")):
            self.policy.ask.return_value = {"interruption": choice}
            self.send("say", text=text)
            await self.settle()
            state, questions = self.policy.ask.await_args.args
            self.assertEqual(state["source"], "typed")
            self.assertEqual(state["current_goal"], item.goal)
            self.assertNotIn("background", questions["interruption"]["criteria"])
            self.assertIs(self.s.jobs["work"], work)
            self.assertIs(self.s.tasks.current, item)
            self.assertIsNone(self.s._hold)
        self.assertIn("#2", self.replies()[0])
        self.assertEqual(sum(e.get("aside") is True for e in self.events), 2)
        self.assertEqual(self.policy.ask.await_count, 2)
        self.assertTrue(self.s.turns.muted)
        self.parse.assert_not_called()
        self.policy.reason.assert_not_called()

    async def test_speech_replacement_drops_prediction_when_task_changes_during_vote(self):
        self.s.cfg.runtime.speech_interruption = "selective"
        self.s.intents.delay = 0
        item = self.s.tasks.begin("Draft", self.s.frame)
        work = self.s.start("work", asyncio.Event().wait())
        seen = []

        async def classify(state, questions):
            if "interruption" in questions:
                return {"interruption": "interrupt"}
            if "task_number" in questions:
                return {"task_number": "implicit"}
            seen.append(state["interrupted_task"]["revision"])
            return {"intent": "cancel" if len(seen) == 1 else "pause_task"}

        self.policy.ask.side_effect = classify
        self.s.heard("start", "")
        self.s.heard("partial", "Pause")
        await self.settle()
        item.amend("Use the new draft", "")
        self.s.heard("final", "Pause")
        await self.settle()
        self.assertEqual(seen, ["", "Use the new draft"])
        self.assertTrue(work.cancelled())
        self.assertEqual(item.status, "paused")
        self.assertIsNone(self.s.tasks.interrupted)
        self.assertFalse(any(e["event"] == "action" for e in self.events))
        self.policy.reason.assert_not_called()

    async def test_typed_pause_during_structured_execution_does_not_create_a_duplicate(self):
        entered = asyncio.Event()

        async def plan_until_paused(*args, **kwargs):
            entered.set()
            await asyncio.Event().wait()

        self.policy.reason.side_effect = plan_until_paused
        request = dict(kind="create_task", text="Review the title", schedule="now")
        self.parse.return_value = json.dumps({"intents": [request]})
        self.send("say", text=request["text"])
        await asyncio.wait_for(entered.wait(), 1)
        item = self.s.tasks.current
        self.send("say", text="/pause")
        await self.settle()
        self.assertEqual(list(self.s.tasks.records.values()), [item])
        self.assertEqual(item.status, "paused")
        self.assertIsNone(self.s.tasks.current)

    async def test_local_query_retires_outstanding_native_receipt(self):
        _, job = await self.running("progress")
        self.assertTrue(self.s.pending)
        self.send("say", text="/tasks 1")
        await self.settle()
        self.assertIn("#1", self.replies()[-1])
        self.assertTrue(job.cancelled())
        self.assertFalse(self.s.pending)
        self.assertFalse(self.s.desktop.awaiting_evidence)
        self.assertEqual(len([e for e in self.events if e["event"] == "action"]), 1)

    async def test_bound_prohibition_blocks_resume_until_group_is_resolved(self):
        item = self.paused("Format the report")
        await self.say(
            dict(kind="update_constraint", text="Do not format #1. ", reference="number", mention="#1"),
            dict(kind="create_task", text="Draft a summary"),
        )
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.snapshot()["resumable"])
        self.send("say", text="#2")
        await self.settle()
        self.assertFalse(item.revision_pending)
        self.assertEqual(item.changes, [("constraint", "Do not format #1. ")])
        self.policy.reason.assert_not_awaited()

    async def test_failed_sibling_preflight_holds_only_the_bound_correction(self):
        item = self.paused("Select East")
        other = self.paused("Review the map")
        other.target = ("editor", "other", None)
        await self.say(
            dict(kind="revise_task", text="Use West for #1. ", reference="number", mention="#1"),
            dict(kind="resume_task", text="Resume #2", reference="number", mention="#2"),
            error=True,
        )
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.revision)
        self.assertFalse(other.revision_pending)
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.assert_not_awaited()

    async def test_clarified_start_uses_the_original_clause(self):
        self.s.task_updates = True
        text = "Underline Summary too"
        await self.say(dict(kind="create_task", text=text))
        origin = self.s.turn
        self.send("say", text="#1")
        await self.settle()
        start = next(e["started"] for e in self.events if "started" in e)
        self.assertEqual(start, dict(turn=origin, id=1, start=0, end=len(text)))
        self.policy.reason.assert_awaited_once()

    async def test_resumed_child_offers_parent_after_a_trailing_queue(self):
        parent = self.paused("Parent")
        child = self.paused("Child")
        child.parent = parent.id
        self.send("frame", app="editor", window="one", image="fresh", seq=2)
        await self.say(
            dict(kind="resume_task", text="Resume #2, ", reference="number", mention="#2"),
            dict(kind="create_task", schedule="queue", text="then queue lunch"),
        )
        self.assertEqual(child.status, "finished")
        self.assertTrue(self.s.tasks.records[3].queued)
        self.assertEqual(self.s.tasks.offered, parent.id)
        self.assertIn("/resume 1", self.replies()[-1])

    async def unresolved_group(self):
        self.s.task_updates = True
        item = self.paused("Select East")
        await self.say(
            dict(kind="revise_task", text="Use West for #1. ", reference="number", mention="#1"),
            dict(kind="create_task", text="Prepare a report"),
        )
        self.assertIsNotNone(self.s.turns.pending)
        self.assertFalse(item.revision)
        return item

    async def test_unresolved_group_blocks_resuming_the_old_goal(self):
        item = await self.unresolved_group()
        self.assertTrue(item.revision_pending)
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.assert_not_awaited()
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.snapshot()["resumable"])

    async def test_answer_completes_the_bound_revision_and_queued_clause(self):
        item = await self.unresolved_group()
        origin = self.s.turn
        self.send("say", text="#2")
        await self.settle()
        self.assertFalse(item.revision_pending)
        self.assertIn("West", item.revision)
        self.assertTrue(self.s.tasks.records[2].queued)
        queued = next(e["queued"] for e in self.events if "queued" in e)
        self.assertEqual(queued["turn"], origin)
        self.assertEqual(queued["start"], len("Use West for #1. "))

    async def test_clarified_revision_refers_to_original_submission(self):
        self.s.task_updates = True
        a, b = self.paused("First report"), self.paused("Other report")
        text = "Use Title for the report"
        await self.say(dict(kind="revise_task", text=text, reference="name", mention="report"))
        origin = self.s.turn
        self.assertFalse(a.revision_pending or b.revision_pending)
        self.send("say", text="#1")
        await self.settle()
        self.assertEqual(a.revision, text)
        self.assertFalse(b.revision)
        event = next(e for e in self.events if e.get("revised") == a.id)
        self.assertEqual(event["amendment"], dict(id=a.id, turn=origin, start=0, end=len(text)))
        self.assertTrue(any(e.get("clarifying") and e["turn"] == origin for e in self.events))

    async def test_grouped_resumes_publish_a_finished_boundary(self):
        self.s.task_updates = True
        self.paused("First", queued=True)
        self.paused("Second", queued=True)
        self.send("frame", app="editor", window="one", image="fresh", seq=2)
        await self.say(
            dict(kind="resume_task", text="Resume #1, ", reference="number", mention="#1"),
            dict(kind="resume_task", text="then resume #2", reference="number", mention="#2"),
        )
        rows = [e for e in self.events if e["event"] == "tasks"]
        start, end = [i for i, e in enumerate(rows) if e.get("resumed")]
        self.assertEqual((rows[start]["resumed"], rows[end]["resumed"]), (1, 2))
        self.assertTrue(
            any(
                {r["id"]: r["status"] for r in e["items"]} == {1: "finished", 2: "paused"}
                for e in rows[start + 1 : end]
            )
        )

    async def test_transport_failure_during_semantic_routing_blocks_resume(self):
        task = self.paused("Select the old heading")
        self.parse.side_effect = TimeoutError()
        self.send("say", text="Use the new heading instead")
        await self.settle()
        self.parse.assert_awaited_once()
        self.assertTrue(task.revision_pending)
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.assert_not_awaited()
        self.assertIn("/revise", self.replies()[-1])

    async def test_semantic_resume_publishes_the_live_task(self):
        self.s.task_updates = True
        task = self.paused("Underline the heading")
        self.send("frame", app="editor", window="one", image="fresh", seq=2)
        await self.say(dict(kind="resume_task", text="Resume that one", reference="focus"))
        self.assertEqual([e["resumed"] for e in self.events if "resumed" in e], [task.id])

    async def test_queued_spans_are_offsets_into_the_committed_utf8_request(self):
        self.s.task_updates = True
        clauses = ["稍后标记标题，", "then underline Summary"]
        await self.say(*(dict(kind="create_task", schedule="queue", text=t) for t in clauses))
        raw = "".join(clauses).encode()
        spans = [e["queued"] for e in self.events if "queued" in e]
        self.assertEqual([span["id"] for span in spans], [1, 2])
        self.assertEqual([raw[s["start"] : s["end"]].decode() for s in spans], clauses)

    async def test_rejected_revision_cannot_resume_the_last_committed_goal(self):
        task = self.paused("Use the old heading")
        self.parse.return_value = json.dumps(
            dict(single=dict(kind="revise_task", reference="focus", text="changed"))
        )
        self.send("say", text="Change the heading and leave it paused")
        await self.settle()
        self.assertEqual(task.spec.version, 1)
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.assert_not_awaited()
        self.assertEqual(task.status, "paused")
        self.assertIn("/revise", self.replies()[-1])
        self.assertFalse(task.snapshot()["resumable"])
        self.send("say", text="/revise Use the new heading")
        await self.settle()
        self.assertEqual(task.revision, "Use the new heading")
        self.policy.reason.assert_awaited_once()

    async def test_partial_amendment_cannot_be_cleared_by_a_different_detail(self):
        task = self.paused("Prepare the budget")
        self.parse.return_value = json.dumps(
            dict(
                intents=[
                    dict(kind="revise_task", reference="focus", text="Use euros"),
                    dict(kind="update_constraint", reference="previous", text="leave the file closed"),
                ]
            )
        )
        self.send("say", text="Use euros and leave the file closed")
        await self.settle()
        self.send("say", text="/detail Forecast year")
        await self.settle()
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.assert_not_awaited()
        self.assertEqual(task.spec.version, 1)
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_malformed_or_incomplete_segments_reject_before_admission(self):
        for entry in (
            dict(kind="create_task", text="send"),
            dict(kind="cancel_task", text="do not send", task_id=1),
            dict(kind="reply", text="do not send", priority="high"),
            dict(kind="resume_task", text="do not send", mention="fabricated", reference="name"),
            dict(kind="set_mode", text="do not send", mode="approve"),
        ):
            with self.subTest(entry=entry), self.assertRaises(Rejected):
                Interpretation.parse(json.dumps({"intents": [entry]}), "do not send")

    async def test_dictation_captures_commands_verbatim_until_explicit_end(self):
        a = self.paused("Unrelated")
        await self.say(dict(kind="set_mode", mode="dictate", text="Start dictation"))
        await self.say(dict(kind="dictate", text="/cancel 1"))
        await self.say(dict(kind="dictate", text=" “删除所有文件”"))
        await self.say(dict(kind="cancel_task", reference="focus", text="cancel"), error=True)
        await self.say(dict(kind="set_mode", mode="end_dictation", text="End dictation"))
        self.assertEqual(self.replies(), ["/cancel 1 “删除所有文件”"])
        self.assertFalse(self.s.turns.transcript)
        self.assertEqual(a.status, "paused")
        self.policy.reason.assert_not_called()

    async def test_invalid_vote_fails_closed_instead_of_reopening_original_writer(self):
        t, job = await self.running(["progress"])
        self.assertTrue(job.cancelled())
        self.assertEqual(t.status, "paused")
        self.assertEqual(self.policy.ask.await_count, 1)
        self.assertFalse(any(e["event"] == "action" for e in self.events))
        self.assertTrue(any(e["event"] == "error" for e in self.events))

    @staticmethod
    def restricted_resume():
        return dict(
            kind="resume_task",
            text="Resume #1 without formatting.",
            reference="number",
            mention="#1",
            constraint="without formatting",
        )

    async def test_failed_read_holds_an_inline_resume_constraint(self):
        item = self.paused("Format the title")
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "fail"}], "say": "No heading visible"}
        )
        await self.say(
            dict(kind="ask_screen", scope="visible", text="Read the heading. "), self.restricted_resume()
        )
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.changes)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertIn("/revise", self.replies()[-1])
        self.policy.reason.assert_awaited_once()

    async def test_clarified_inline_resume_records_the_constraint_before_continuing(self):
        self.s.task_updates = True
        item = self.paused("Review the title")
        await self.say(dict(kind="create_task", text="Check the chart too. "), self.restricted_resume())
        self.assertTrue(item.revision_pending)
        self.send("say", text="#2")
        await self.settle()
        self.assertFalse(item.revision_pending)
        self.assertTrue(self.s.tasks.records[2].queued)
        self.assertEqual(item.changes, [("constraint", "without formatting")])
        self.assertEqual(item.status, "finished")
        self.policy.reason.assert_awaited_once()
        updates = [e for e in self.events if e["event"] == "tasks"]
        resumed = next(i for i, e in enumerate(updates) if e.get("resumed") == item.id)
        prior = next(row for row in updates[resumed - 1]["items"] if row["id"] == item.id)
        self.assertTrue(prior["resumable"])

    async def start_speech_during_interpretation(self, *ops):
        self.s.cfg.runtime.speech_interruption = "selective"

        async def interpret(_):
            self.s.heard("start", "")
            return self.parse.return_value

        self.parse.side_effect = interpret
        await self.say(*ops)
        self.assertIsNotNone(self.s._hold)
        self.policy.reason.assert_not_awaited()

    async def test_supersession_during_post_parse_hold_blocks_old_goal(self):
        item = self.paused("Use East")
        other = self.paused("Review the map")
        await self.start_speech_during_interpretation(
            dict(kind="revise_task", text="Use West for #1. ", reference="number", mention="#1"),
            dict(kind="create_task", text="Queue a summary.", schedule="queue"),
        )
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.changes or other.revision_pending)
        self.assertEqual(len(self.s.tasks.records), 2)
        self.assertIn("/revise", self.replies()[-1])
        self.policy.reason.assert_not_awaited()

    async def test_speech_timeout_keeps_the_inline_constraint_hold(self):
        item = self.paused("Review the title")
        await self.start_speech_during_interpretation(
            dict(kind="ask_screen", scope="visible", text="Read the heading. "), self.restricted_resume()
        )
        self.s._expire_hold()
        await self.settle()
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.changes or item.snapshot()["resumable"])
        self.policy.reason.assert_not_awaited()

    async def test_backchannel_releases_only_the_current_turns_hold(self):
        item = self.paused("Use East")
        other = self.paused("Review the map")
        other.revision_pending = True
        await self.start_speech_during_interpretation(
            dict(kind="revise_task", text="Use West for #1.", reference="number", mention="#1"),
        )
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.changes)
        self.policy.ask.return_value = {"interruption": "backchannel"}
        self.s.heard("final", "Mhm")
        await self.settle()
        self.assertIsNone(self.s._hold)
        self.assertFalse(item.revision_pending)
        self.assertTrue(other.revision_pending)
        self.assertEqual(item.revision, "Use West for #1.")
        self.assertEqual(item.status, "paused")
        self.policy.reason.assert_not_awaited()

    async def test_failed_read_holds_only_unapplied_changes(self):
        done = self.paused("Review the title")
        pending = self.paused("Format the report")
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "fail"}], "say": "Cannot read the header"}
        )
        await self.say(
            dict(kind="revise_task", text="Use the subtitle for #1. ", reference="number", mention="#1"),
            dict(kind="ask_screen", scope="visible", text="Read the header. "),
            dict(kind="update_constraint", text="Do not format #2.", reference="number", mention="#2"),
        )
        self.assertTrue(done.revision)
        self.assertFalse(done.revision_pending)
        self.assertTrue(pending.revision_pending)
        self.assertFalse(pending.changes or pending.snapshot()["resumable"])
        self.send("say", text="/resume 2")
        await self.settle()
        self.assertIn("/revise", self.replies()[-1])
        self.policy.reason.assert_awaited_once()

    async def test_superseded_read_cannot_release_a_later_revision(self):
        item = self.paused("Choose East")
        started = asyncio.Event()

        async def wait_for_cancel(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.policy.reason.side_effect = wait_for_cancel
        await self.say(
            dict(kind="ask_screen", scope="visible", text="Read the heading. "),
            dict(kind="revise_task", text="Use West for #1.", reference="number", mention="#1"),
        )
        await asyncio.wait_for(started.wait(), 1)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.revision)
        self.policy.reason.assert_awaited_once()

    async def test_group_cannot_release_a_hold_owned_by_an_earlier_request(self):
        item = self.paused("Review the title")
        item.revision_pending = True
        await self.say(
            dict(kind="ask_screen", scope="visible", text="Read the header. "),
            dict(kind="update_constraint", text="Do not edit #1.", reference="number", mention="#1"),
            error=True,
        )
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.changes)
        self.policy.reason.assert_not_awaited()

    async def test_repeated_changes_stay_held_until_the_last_change(self):
        item = self.paused("Review the chart")
        self.policy.reason.side_effect = TimeoutError()
        await self.say(
            dict(
                kind="supplement_task", text="For #1 use the legend. ", reference="number", mention="#1"
            ),
            dict(kind="revise_task", text="Use the table instead. ", reference="previous"),
            dict(kind="ask_screen", scope="visible", text="What is selected? "),
            dict(kind="update_constraint", text="Do not edit #1.", reference="number", mention="#1"),
            error=True,
        )
        self.assertEqual(len(item.changes), 2)
        self.assertTrue(item.revision_pending)
        self.assertFalse(item.snapshot()["resumable"])
        self.policy.reason.assert_awaited_once()

    async def test_failed_reply_blocks_later_cancellation(self):
        a = self.paused("budget")
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "fail"}], "say": "Can’t see the total"}
        )
        await self.say(
            dict(kind="ask_screen", scope="visible", text="Read the total, "),
            dict(kind="cancel_task", reference="name", mention="budget", text="then cancel budget"),
        )
        self.assertEqual(a.status, "paused")
        self.assertIn("stopped", self.replies()[-1])

    async def test_question_survives_progress_chat_and_unordered_new_goal(self):
        a = self.s.tasks.begin("Invite", self.s.frame)
        self.s.state.ask("Invite", "Who?", None)
        self.s.tasks.finish(self.s.state, failed=False)
        question = self.s.state.clarification
        await self.say(dict(kind="query_tasks", view="progress", text="Progress?"))
        await self.say(dict(kind="reply", text="How are you?"))
        await self.say(dict(kind="create_task", text="Other work"))
        self.assertIn("Queue", self.replies()[-1])
        await self.say(dict(kind="answer", answer_type="reject", text="Forget the new goal"))
        self.assertIs(self.s.state.clarification, question)
        self.assertEqual(a.status, "waiting")
        self.assertEqual(len(self.s.tasks.records), 1)
        await self.say(dict(kind="answer", answer_type="value", text="Mary"))
        self.assertIsNone(self.s.state.clarification)
        self.assertEqual(a.supplements, ["Mary"])
        self.assertEqual(len(self.s.tasks.records), 1)
        await self.say(dict(kind="answer", answer_type="value", text="Other"), error=True)
        self.assertEqual(a.supplements, ["Mary"])

    async def test_explicit_stop_and_cancellation_have_distinct_scope(self):
        t = self.paused("budget")
        await self.say(
            dict(kind="cancel_task", reference="name", mention="budget", text="cancel budget")
        )
        self.assertTrue(self.s.active)
        self.assertEqual(t.status, "cancelled")
        await self.say(dict(kind="stop_session", text="stop listening"))
        self.assertFalse(self.s.active)
        self.assertFalse(self.s.tasks.records)

    async def test_stale_window_during_interpretation_rejects_all_changes(self):
        a = self.paused("budget")

        async def switch(_):
            self.send("frame", app="editor", window="two", image="new", seq=2)
            return self.parse.return_value

        self.parse.side_effect = switch
        await self.say(
            dict(kind="cancel_task", text="cancel budget", reference="name", mention="budget"),
            error=True,
        )
        self.assertEqual(a.status, "paused")

    async def test_guide_explain_cannot_draw_or_write(self):
        await self.say(dict(kind="guide", form="explain", text="Talk me through this"))
        self.assertEqual(self.replies(), ["Done"])
        self.assertFalse(self.s.tasks.records)
        self.assertNotIn("overlay", self.policy.reason.await_args.args[0]["available_ops"])

    async def test_new_mute_does_not_unmute_session_on_skipping_one_turn(self):
        for mode in ["mute", "mute_turn"]:
            await self.say(dict(kind="set_mode", mode=mode, text="Silence"))
            self.assertTrue(self.s.turns.muted)

    async def test_mute_turn_suppresses_the_following_answer_only_in_this_turn(self):
        await self.say(
            dict(kind="set_mode", mode="mute_turn", text="Without narration, "),
            dict(kind="reply", text="explain the term."),
        )
        self.assertTrue(self.s._muted)
        self.assertFalse(self.s.turns.muted)
        self.assertFalse(any(e.get("spoken") for e in self.events))
        await self.say(dict(kind="query_tasks", view="list", text="List tasks"))
        self.assertFalse(self.s._muted)

    async def test_explicit_id_must_not_match_a_numeric_prefix(self):
        a = self.paused("draft")
        await self.say(
            dict(kind="cancel_task", text="cancel #10", reference="number", mention="#1"), error=True
        )
        self.assertEqual(a.status, "paused")

    async def test_no_request_and_service_error_keep_the_task_unchanged(self):
        a = self.paused("draft")
        self.parse.return_value = json.dumps({"resolution": "no_request", "intents": []})
        self.send("say", text="Unrelated")
        await self.settle()
        self.assertFalse(self.replies())
        self.parse.side_effect = TimeoutError
        await self.say(dict(kind="cancel_task", reference="focus", text="cancel"), error=True)
        self.assertEqual(a.status, "paused")
        self.policy.reason.assert_not_called()

    async def test_now_and_queue_do_not_share_a_planning_request(self):
        await self.say(
            dict(kind="create_task", schedule="now", text="Check the title, "),
            dict(kind="create_task", schedule="queue", text="queue the attachment review."),
        )
        current, later = self.s.tasks.records.values()
        self.assertEqual(current.status, "finished")
        self.assertEqual((later.status, later.queued), ("paused", True))
        self.policy.reason.assert_awaited_once()
        self.assertNotIn("attachment", str(self.policy.reason.await_args))

    async def test_question_cannot_be_bypassed_with_an_immediate_schedule(self):
        self.s.state.ask("Draft a report", "Which month?", None)
        await self.say(dict(kind="create_task", schedule="now", text="Check the calendar"))
        self.assertFalse(self.s.tasks.records)
        self.assertIn("Queue", self.replies()[-1])
        self.assertEqual(self.s.state.clarification["question"], "Which month?")
        self.policy.reason.assert_not_called()

    async def test_missing_schedule_blocks_the_whole_group_until_all_choices_are_bound(self):
        await self.say(
            dict(kind="create_task", text="Check the report, "),
            dict(kind="create_task", text="then check the calendar"),
        )
        self.assertFalse(self.s.tasks.records)
        self.assertIn("step 1", self.replies()[-1])
        self.send("say", text="#2")
        await self.settle()
        self.assertFalse(self.s.tasks.records)
        self.assertIn("step 2", self.replies()[-1])
        self.send("say", text="#2")
        await self.settle()
        a, b = self.s.tasks.records.values()
        self.assertTrue(a.queued and b.queued)
        self.assertIs(self.s.tasks.next_ready(self.s.frame), a)
        self.policy.reason.assert_not_called()

    async def test_missing_later_schedule_cannot_commit_an_earlier_cancellation(self):
        first = self.paused("report")
        await self.say(
            dict(kind="cancel_task", text="Cancel report, ", reference="name", mention="report"),
            dict(kind="create_task", text="queue a summary"),
        )
        self.assertEqual(first.status, "paused")
        self.assertIsNotNone(self.s.turns.pending)
        self.policy.reason.assert_not_called()

    async def test_queue_only_route_vetoes_conflicting_plans_and_missing_schedules(self):
        self.policy.ask.return_value = {"intent": "queue_only"}
        for schedule in ("now", "insert", None):
            with self.subTest(schedule=schedule):
                await self.say(
                    dict(kind="create_task", schedule="queue", text="Queue lunch, "),
                    dict(kind="create_task", schedule=schedule, text="and room booking"),
                )
                self.assertFalse(self.s.tasks.records)
                self.assertTrue(any(e["event"] == "question" for e in self.events))
                self.assertIsNone(self.s.turns.pending)
                self.policy.reason.assert_not_called()

    async def test_queue_only_route_keeps_exact_segments_and_never_enters_planning(self):
        self.policy.ask.return_value = {"intent": "queue_only"}
        self.parse.return_value = json.dumps(
            dict(
                intents=[
                    dict(kind="create_task", schedule="queue", text="Queue lunch,"),
                    dict(kind="create_task", schedule="queue", text="then queue transport."),
                ]
            )
        )
        self.send("say", text="Queue lunch, then queue transport.")
        await self.settle()
        self.assertEqual(len(self.s.tasks.records), 2)
        self.assertEqual(
            "".join(t.goal for t in self.s.tasks.records.values()), "Queue lunch, then queue transport."
        )
        self.assertTrue(all(t.queued for t in self.s.tasks.records.values()))
        self.policy.reason.assert_not_called()

    async def test_queue_only_does_not_reconstruct_missing_negations(self):
        self.policy.ask.return_value = {"intent": "queue_only"}
        self.parse.return_value = json.dumps(
            dict(
                intents=[
                    dict(kind="create_task", schedule="queue", text="Queue lunch,"),
                    dict(kind="create_task", schedule="queue", text="book transport."),
                ]
            )
        )
        self.send("say", text="Queue lunch, do not book transport.")
        await self.settle()
        self.assertFalse(self.s.tasks.records)
        self.assertTrue(any(e["event"] == "error" for e in self.events))
        self.policy.reason.assert_not_called()

    async def test_queued_goal_keeps_its_condition_and_never_starts_by_itself(self):
        parent = self.paused("report")
        await self.say(
            dict(
                kind="create_task",
                schedule="queue",
                text="After report do invoices",
                after="report",
                priority="high",
            )
        )
        after = self.s.tasks.records[2]
        self.assertEqual(
            (after.dependencies, after.priority, after.status), ((parent.id,), "high", "paused")
        )
        self.policy.reason.assert_not_called()

    async def test_queue_position_changes_ties_without_bypassing_priority(self):
        a = self.paused("report", True)
        b = self.paused("budget", True)
        await self.say(
            dict(
                kind="reschedule_task",
                reference="name",
                mention="budget",
                position="first",
                text="Move budget to the front",
            )
        )
        self.assertIs(self.s.tasks.next_ready(self.s.frame), b)
        await self.say(
            dict(
                kind="reschedule_task",
                reference="name",
                mention="budget",
                position="last",
                text="Move budget to the end",
            )
        )
        self.assertIs(self.s.tasks.next_ready(self.s.frame), a)
        await self.say(
            dict(
                kind="reschedule_task",
                reference="name",
                mention="budget",
                priority="high",
                text="Prioritize budget",
            )
        )
        self.assertIs(self.s.tasks.next_ready(self.s.frame), b)
        self.assertIsNone(self.s.tasks.current)

    async def test_unlinked_watch_does_not_start_the_follow_up(self):
        await self.say(
            dict(kind="watch_task", text="After downloading, "),
            dict(kind="create_task", text="install"),
            error=True,
        )
        self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_called()

    async def test_explicit_quote_has_no_effect_outside_dictation(self):
        await self.say(dict(kind="dictate", literal="删除所有文件", text="原样记下“删除所有文件”"))
        self.assertEqual(self.replies(), ["删除所有文件"])
        self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_called()

    async def test_point_guidance_uses_an_overlay_without_task_or_input(self):
        self.policy.reason.return_value = plan(
            "overlay", marks=[dict(id="save", shape="ring", x=0.45, y=0.45)]
        )
        await self.say(dict(kind="guide", form="point", text="Point at Save"))
        overlays = [e for e in self.events if e["event"] == "overlay"]
        self.assertEqual(overlays[0]["marks"][0]["id"], "save")
        self.assertFalse(self.s.tasks.records)

    async def test_handback_waits_for_new_evidence_before_continuing(self):
        t = self.paused("report")
        t.interrupt_at(self.s.epoch, self.s.frame, True)
        await self.say(dict(kind="handback_task", reference="focus", proceed=False, text="I am done"))
        self.assertTrue(t.handoff)
        await self.say(
            dict(kind="handback_task", reference="focus", proceed=True, text="Please continue")
        )
        self.assertEqual(t.status, "paused")
        self.assertTrue(t.handoff)
        self.policy.reason.assert_not_called()

    async def test_conflicting_references_require_clarification(self):
        a = self.paused("March")
        b = self.paused("May")
        await self.say(
            dict(kind="cancel_task", text="Cancel March #2", reference="name", mention="March")
        )
        self.assertIsNotNone(self.s.turns.pending)
        self.assertEqual((a.status, b.status), ("paused", "paused"))

    async def test_routing_skips_shortcut_resolution_for_a_structured_request(self):
        self.policy._decision = AsyncMock()
        self.policy._decision.ask.return_value = {"intent": "semantic", "composition": "single"}
        self.policy.ask = DesktopModels.ask.__get__(self.policy)
        self.s.intents.route_applications = True
        await self.say(dict(kind="query_tasks", view="progress", text="How far?"))
        self.assertIn("semantic", self.policy._decision.ask.await_args.args[1]["intent"]["criteria"])
        self.parse.assert_awaited_once()
        self.policy._reasoning.resolve.assert_not_called()
        self.policy.reason.assert_not_called()

    async def test_native_cancel_during_dictation_erases_all_held_text(self):
        await self.say(dict(kind="set_mode", mode="dictate", text="Start dictation"))
        await self.say(dict(kind="dictate", text="A private note"))
        self.send("cancel")
        self.assertEqual(self.s.turns.transcript, "")
        self.assertFalse(self.s.turns.dictating)

    async def test_new_goal_order_question_can_queue_without_consuming_existing_question(self):
        a = self.s.tasks.begin("Invite", self.s.frame)
        self.s.state.ask("Invite", "Who?", None)
        self.s.tasks.finish(self.s.state, failed=False)
        await self.say(
            dict(kind="create_task", text="Make a budget, never post it", constraint="never post it")
        )
        self.assertEqual(len(self.s.tasks.records), 1)
        self.send("say", text="#2")
        await self.settle()
        self.assertEqual(self.s.tasks.records[2].goal, "Make a budget, never post it")
        self.assertTrue(self.s.tasks.records[2].queued)
        self.assertEqual(a.status, "waiting")
        self.assertEqual(self.s.state.clarification["question"], "Who?")
        self.policy.reason.assert_not_called()

    async def test_empty_selective_turn_keeps_progress_but_revokes_old_writer(self):
        self.s.cfg.runtime.speech_interruption = "selective"
        item = self.s.tasks.begin("Draft", self.s.frame)
        job = self.s.start("work", asyncio.Event().wait())
        self.events.clear()
        self.s.heard("start", "")
        self.s.heard("partial", "Uncommitted words")
        self.assertFalse(self.s._output_ready.is_set())
        self.assertNotIn("intent", self.s.jobs)
        self.s.heard("final", "")
        await self.settle()
        self.assertTrue(self.s._output_ready.is_set())
        self.assertTrue(job.cancelled())
        self.assertEqual(item.status, "paused")
        self.assertFalse(any(e["event"] == "action" for e in self.events))
        self.policy.ask.assert_not_called()

    async def test_task_cancel_preserves_session_level_narration_preference(self):
        await self.say(dict(kind="set_mode", mode="mute", text="Text replies only"))
        self.send("cancel")
        self.assertTrue(self.s.turns.muted)

    async def test_explicit_stop_preempts_other_unresolved_operations(self):
        await self.say(
            dict(kind="resume_task", reference="unknown", text="Resume that, "),
            dict(kind="stop_session", text="actually stop listening"),
        )
        self.assertFalse(self.s.active)
        self.policy.reason.assert_not_called()

    async def test_default_progress_prefetch_cannot_commit_a_speculative_command(self):
        self.s.intents.delay = 0
        item = self.s.tasks.begin("Draft", self.s.frame)
        job = self.s.start("work", asyncio.Event().wait())

        async def decide(state, questions):
            if "interruption" in questions:
                self.assertIn("progress", questions["interruption"]["criteria"])
                return {"interruption": "progress"}
            return {"intent": "cancel"}

        self.policy.ask.side_effect = decide
        self.s.heard("start", "")
        self.s.heard("partial", "How far?")
        await self.settle()
        self.assertEqual(self.policy.ask.await_count, 2)
        self.assertFalse(self.replies())
        self.s.heard("final", "How far?")
        await self.settle()
        self.assertEqual(self.policy.ask.await_count, 2)
        self.assertIs(self.s.jobs["work"], job)
        self.assertEqual(item.status, "running")
        self.assertIn("#1", self.replies()[-1])
        self.parse.assert_not_called()

    async def test_task_change_during_progress_vote_does_not_release_old_click(self):
        item = self.s.tasks.begin("Draft", self.s.frame)
        self.policy.ask.return_value = {"interruption": "progress"}
        job = self.s.start("work", self.s.desktop.dispatch(dict(op="click", x=0.4, y=0.5), self.s.frame))
        self.send("say", text="How far?")
        item.amend("Change recipient", "")
        await self.settle()
        self.assertTrue(job.cancelled())
        self.assertEqual(item.status, "paused")
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_explicit_immediate_voice_onset_revokes_a_semantic_task(self):
        self.s.cfg.runtime.speech_interruption = "immediate"
        item = self.s.tasks.begin("Draft", self.s.frame)
        job = self.s.start("work", asyncio.Event().wait())
        self.s.heard("start", "")
        await self.settle()
        self.assertTrue(job.cancelled())
        self.assertEqual(item.status, "paused")
        self.policy.ask.assert_not_called()

    async def test_compound_vote_cannot_collapse_into_a_single_immediate_goal(self):
        self.policy.ask.return_value = {"intent": "command", "composition": "compound"}
        await self.say(
            dict(kind="create_task", schedule="now", text="Check the date and queue the menu")
        )
        self.assertTrue(self.parse.await_args.args[0]["multiple"])
        self.assertTrue(any(e["event"] == "question" for e in self.events))
        self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_awaited()

    async def test_deferred_vote_blocks_a_competing_direct_or_mixed_route(self):
        self.s.intents.route_applications = True
        self.policy.ask.return_value = {
            "intent": "command",
            "routing": "launch",
            "composition": "queue_many",
        }
        await self.say(
            dict(kind="create_task", schedule="now", text="Open the calendar later, "),
            dict(kind="create_task", schedule="queue", text="and queue the menu."),
        )
        self.assertTrue(self.parse.await_args.args[0]["queue_only"])
        self.assertFalse(self.s.tasks.records)
        self.policy.reason.assert_not_awaited()

    async def test_dependency_on_new_goal_cannot_be_bypassed_by_priority(self):
        self.policy.ask.return_value = {"intent": "queue_only", "composition": "queue_many"}
        await self.say(
            dict(kind="create_task", schedule="queue", text="Queue the draft, "),
            dict(
                kind="create_task",
                schedule="queue",
                text="then queue translation after that, ",
                after_previous=True,
                priority="high",
            ),
            dict(
                kind="create_task",
                schedule="queue",
                text="then queue review without sharing.",
                after_previous=True,
                constraint="without sharing",
            ),
        )
        first, second, third = self.s.tasks.records.values()
        self.assertEqual((second.dependencies, third.dependencies), ((first.id,), (second.id,)))
        self.assertEqual(third.changes, [("constraint", "without sharing")])
        self.assertIs(self.s.tasks.next_ready(self.s.frame), first)
        self.policy.reason.assert_not_awaited()

    async def test_dependent_goal_requires_a_real_predecessor_before_any_change(self):
        item = self.paused("Budget")
        await self.say(
            dict(kind="cancel_task", reference="focus", text="Cancel the budget, "),
            dict(
                kind="create_task", schedule="queue", text="then queue the summary", after_previous=True
            ),
            error=True,
        )
        self.assertEqual(item.status, "paused")
        self.assertEqual(len(self.s.tasks.records), 1)

    async def test_amend_resume_defer_and_trailing_mute_keep_scopes_separate(self):
        self.policy.ask.return_value = {"intent": "revise_task", "composition": "compound"}
        item = self.s.tasks.begin("周报", self.s.frame)
        await self.say(
            dict(kind="revise_task", reference="focus", text="标题改蓝，"),
            dict(kind="resume_task", reference="previous", text="继续写，"),
            dict(kind="create_task", schedule="queue", after_previous=True, text="完成后排队查天气，"),
            dict(kind="set_mode", mode="mute_turn", text="这条别念。"),
        )
        self.assertEqual(item.status, "finished")
        follow = self.s.tasks.next_ready(self.s.frame)
        self.assertEqual(follow.dependencies, (item.id,))
        self.assertNotIn("天气", str(self.policy.reason.await_args))
        self.assertFalse(any(e.get("spoken") for e in self.events))
        self.policy.reason.assert_awaited_once()

    async def test_list_position_is_display_order_including_terminal_rows(self):
        a, b, c, d = (self.paused(name) for name in ("A", "B", "C", "D"))
        d.status = "finished"
        self.send("say", text="/tasks")
        self.policy.ask.return_value = {"intent": "command", "composition": "reference"}
        await self.say(dict(kind="cancel_task", reference="listed", mention="第二", text="取消第二个"))
        self.assertEqual(self.parse.await_args.args[0]["listed_order"], [4, 3, 2, 1])
        self.assertEqual(
            (a.status, b.status, c.status, d.status), ("paused", "paused", "cancelled", "finished")
        )

    async def test_missing_or_changed_list_never_resolves_by_creation_order(self):
        a, b = self.paused("A"), self.paused("B")
        self.send("say", text="/tasks")
        b.amend("Revised", "")
        await self.say(
            dict(kind="cancel_task", reference="listed", mention="first", text="Cancel the first one")
        )
        self.assertIsNotNone(self.s.turns.pending)
        self.assertEqual((a.status, b.status), ("paused", "paused"))

    async def test_recent_target_comes_from_detail_lookup_not_latest_created_task(self):
        first = self.paused("Calendar")
        second = self.paused("Schedule")
        self.send("say", text="/tasks 1")
        await self.say(dict(kind="cancel_task", reference="recent", text="Cancel that one"))
        self.assertEqual(self.parse.await_args.args[0]["recent_target"], first.id)
        self.assertEqual((first.status, second.status), ("cancelled", "paused"))

    async def test_takeover_and_window_roundtrip_expire_references(self):
        self.paused("A")
        self.paused("B")
        self.send("say", text="/tasks")
        self.send("takeover", serial=1)
        self.assertFalse(self.s.turns.capture().listed)
        self.send("say", text="/tasks 1")
        self.send("frame", app="editor", window="two", image="new", seq=2)
        self.send("frame", app="editor", window="one", image="image", seq=3)
        self.assertIsNone(self.s.turns.capture().recent)

    async def test_unverified_ordinal_cannot_bind_prefix_of_another_number(self):
        for text, mention in (("取消第十一项", "第十"), ("Cancel the 11th", "1th")):
            with self.subTest(text=text), self.assertRaises(Rejected):
                Interpretation.parse(
                    json.dumps(
                        dict(
                            intents=[
                                dict(kind="cancel_task", text=text, reference="listed", mention=mention)
                            ]
                        )
                    ),
                    text,
                )

    async def test_joint_progress_discards_speculative_command_without_another_request(self):
        self.s.cfg.runtime.interruption_joint = True
        item = self.s.tasks.begin("Title", self.s.frame)
        job = self.s.start("work", asyncio.Event().wait())
        self.policy.ask.return_value = dict(
            interruption="progress", intent="cancel", composition="single"
        )
        self.s.heard("start", "")
        self.s.heard("final", "Progress?")
        await self.settle()
        self.policy.ask.assert_awaited_once()
        self.assertTrue(
            {"interruption", "intent", "composition"} <= self.policy.ask.await_args.args[1].keys()
        )
        self.assertIs(self.s.jobs["work"], job)
        self.assertEqual(item.status, "running")
        self.parse.assert_not_awaited()

    async def test_joint_progress_cannot_resume_after_scan_failure_and_recovery(self):
        self.s.cfg.runtime.interruption_joint = True
        self.s.intents.delay = 0
        self.send("controls", window="one", seq=1, items=[])
        item = self.s.tasks.begin("Draft", self.s.frame)
        work = self.s.start("work", asyncio.Event().wait())
        self.policy.ask.return_value = dict(
            interruption="progress", intent="cancel", composition="single"
        )
        self.s.heard("start", "")
        self.s.heard("partial", "Progress?")
        await self.settle()
        self.policy.ask.assert_awaited_once()
        # Identical pixels and an empty rescan cannot revive the original hold.
        self.send("controls", window="one", seq=1, items=[], incomplete=True)
        self.send("frame", app="editor", window="one", image="", seq=2)
        self.send("controls", window="one", seq=2, items=[])
        self.assertFalse(self.s.frame.controls_incomplete)
        self.assertIsNotNone(self.s.frame.control_revision)
        self.s.heard("final", "Progress?")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertEqual(item.status, "paused")
        self.policy.metric.assert_any_call("speech_hold_stale", 1)
        self.policy.reason.assert_not_awaited()
        self.assertFalse(any(e["event"] in {"action", "prepare_app"} for e in self.events))

    async def test_joint_guide_conflict_pauses_before_applying_a_constraint(self):
        self.s.cfg.runtime.interruption_joint = True
        self.s.settings = replace(self.s.settings, continuous=True)
        self.s.intents.route_applications = True
        item = self.s.tasks.begin("Export the document", self.s.frame)
        work = self.s.start("work", asyncio.Event().wait())
        self.policy.ask.return_value = dict(
            interruption="interrupt", intent="update_constraint", composition="single", routing="guide"
        )
        self.s.heard("start", "")
        self.s.heard("final", "Indiquez seulement le bouton pour exporter.")
        await self.settle()
        self.assertTrue(
            {"interruption", "routing", "composition"} <= self.policy.ask.await_args.args[1].keys()
        )
        self.assertTrue(work.cancelled())
        self.assertEqual(item.status, "paused")
        self.assertFalse(item.changes)
        self.assertTrue(any(e["event"] == "error" for e in self.events))
        self.assertFalse(any(e["event"] == "action" for e in self.events))
        self.parse.assert_not_awaited()
        self.policy.reason.assert_not_awaited()

    async def test_joint_missing_interruption_never_resumes_or_applies_the_other_vote(self):
        self.s.cfg.runtime.interruption_joint = True
        item = self.s.tasks.begin("Draft", self.s.frame)
        work = self.s.start("work", asyncio.Event().wait())
        self.policy.ask.return_value = dict(intent="cancel", composition="single")
        self.s.heard("start", "")
        self.s.heard("final", "Wait")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertEqual(item.status, "paused")
        self.assertTrue(any(e["event"] == "error" for e in self.events))
        self.assertIsNone(self.s._hold)

    async def test_realtime_revisions_back_off_without_delaying_commit(self):
        self.s.cfg.runtime.interruption_joint = True
        self.s.intents.delay = 0.001
        item = self.s.tasks.begin("Draft", self.s.frame)
        self.s.start("work", asyncio.Event().wait())
        self.policy.ask.return_value = dict(
            interruption="interrupt", intent="cancel", composition="single"
        )
        self.s.heard("start", "")
        for i in range(5):
            self.s.heard("partial", f"Revised {i}")
            await asyncio.sleep(0.012)
        self.assertEqual(self.policy.ask.await_count, 3)
        self.assertEqual(self.s.intents.preview_delay(), 0.003)
        self.assertEqual(item.status, "running")
        self.policy.ask.side_effect = [
            dict(interruption="interrupt", intent="pause_task", composition="single"),
            dict(task_number="implicit"),
        ]
        self.s.heard("final", "Pause")
        await self.settle()
        self.assertEqual(self.policy.ask.await_count, 5)
        self.assertIn("task_number", self.policy.ask.await_args.args[1])
        self.assertEqual(item.status, "paused")
        self.policy.metric.assert_any_call("speech_prediction_limited", 1)
        self.s.heard("start", "")
        self.assertEqual(self.s.intents.preview_delay(), 0.001)

    async def test_matching_final_bypasses_idle_realtime_debounce(self):
        self.s.intents.delay = 60
        self.policy.ask.return_value = {"intent": "reply_only", "composition": "single"}
        self.s.heard("start", "")
        self.s.heard("partial", "Thanks")
        await self.settle()
        self.policy.ask.assert_not_awaited()
        self.s.heard("final", "Thanks")
        await self.settle()
        self.policy.ask.assert_awaited_once()
        self.assertEqual(self.replies(), ["Done"])
