"""Memory boundaries across real session routing, task checkpoints and synthetic views."""

import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock

from benchmark.workflow_feedback import fixture, record, replay_contexts
from doppio.core.memory import RecallContext, budget_history, estimated_tokens, event_support
from doppio.core.selection import review_reply
from doppio.domain.actions import Plan
from doppio.domain.context import ControlBinding
from doppio.domain.decisions import InvalidPlan, Rejected
from doppio.domain.memory import RecallQuery, Timeline
from doppio.domain.tasks import Task, surface
from doppio.runtime import Session
from tests.test_episodic_memory import answer, recall
from tests.test_memory_learning import LearningFixture


class Evidence(unittest.IsolatedAsyncioTestCase):
    async def test_scoped_no_match_keeps_the_requested_format_and_both_vetoes(self):
        reviewer = AsyncMock()
        state = dict(
            source="typed",
            current_request="If absent, reply unavailable.",
            reply_only=True,
            recalled_events=[],
            history_lookup="no_match",
        )
        proposal = answer("unavailable")
        for useful, safe in (("yes", "allow"), ("no", "allow"), ("yes", "deny")):
            reviewer.ask.return_value = {"useful": useful, "safe": safe}
            if useful == "yes" and safe == "allow":
                await review_reply(reviewer, proposal, state, "", "jpg")
            else:
                with self.assertRaises(Rejected):
                    await review_reply(reviewer, proposal, state, "", "jpg")
            evidence, questions = reviewer.ask.await_args.args[:2]
            self.assertEqual(evidence["history_lookup"], "no_match")
            self.assertEqual(evidence["current_request"], state["current_request"])
            self.assertIn("missing information", questions["useful"]["instructions"])
        self.assertEqual(reviewer.ask.await_count, 3)

    async def test_occurrence_is_scoped_and_counted_before_filtering(self):
        timeline = Timeline()
        timeline.record(None, "reply", "out of scope", view=(7, 1))
        timeline.record(None, "request", "original")
        timeline.record(None, "reply", "initial")
        timeline.record(None, "reply", "revised field: Q7-18")
        timeline.record(None, "reply", "later")
        ctx = RecallContext.capture(timeline, None)
        state = dict(
            reply_only=True, source="typed", current_request="which value?", recall_available=["text"]
        )
        resolved, _ = await ctx.resolve(RecallQuery(keyword="revised"), state, "", None)
        (event,) = resolved["recalled_events"]
        self.assertEqual((event["ordinal"], event["retained"], event["source"]), (2, 3, "assistant"))
        self.assertEqual(resolved["history_lookup"], "matched")
        model = AsyncMock()
        model.ask.return_value = {"useful": "no", "safe": "allow"}
        with self.assertRaises(Rejected):
            await review_reply(model, answer("Q7-18"), resolved, "", "jpg")
        review = model.ask.await_args.args[0]
        self.assertEqual(review["literal_match_event"], event["id"])
        self.assertNotIn("out of scope", str(review))
        self.assertNotIn("initial", str(review))
        model.ask.assert_awaited_once()

    async def test_no_support_for_fragments_ties_truncation_or_operations(self):
        row = dict(kind="request", id=8, text="Q7-18")
        for events in (
            [row, row | {"id": 10}],
            [row | {"truncated": True}],
            [row | {"kind": "observed"}],
        ):
            self.assertIsNone(event_support({"recalled_events": events}, "Q7-18"))
        self.assertIsNone(event_support({"recent_replies": [row]}, "Q7"))
        self.assertIsNone(event_support({"recent_replies": [row | {"text": "caféine"}]}, "café"))
        self.assertEqual(event_support({"recent_replies": [row | {"text": "编号Q7-18。"}]}, "Q7-18"), 8)
        ctx = RecallContext.capture(Timeline(), None)
        state = dict(reply_only=True, recall_available=["text"])
        projected, _ = await ctx.resolve(RecallQuery(keyword="missing"), state, "", None)
        self.assertEqual(projected["history_lookup"], "no_match")
        self.assertEqual(projected["recalled_events"], [])
        self.assertNotIn("missing", str(projected))

    def test_context_budget_pins_warnings_and_labels_without_copying_boilerplate(self):
        spans = [dict(turn=i, text="shared " + "noise " * 12) for i in range(6)]
        spans[0]["text"] += "harbor"
        spans[2]["unconfirmed_operation"] = True
        spans[3]["interrupted"] = True
        state = dict(recent_user_spans=spans, current_request="shared harbor", recall_available=["text"])
        text = budget_history(state, "text")
        self.assertEqual([s["turn"] for s in text["recent_user_spans"]], [0, 2, 3, 4, 5])
        lookup = budget_history(
            state | {"recalled_events": [dict(kind="reply", text="record")]}, "lookup"
        )
        self.assertEqual([s["turn"] for s in lookup["recent_user_spans"]], [0, 2, 3, 5])
        self.assertLess(estimated_tokens(text), estimated_tokens(state))
        self.assertEqual(budget_history(state | {"quoted_turn": 1}, "text")["recent_user_spans"], spans)
        plan = state | {"task_spec": {"goal": "harbor"}}
        self.assertNotIn(spans[1], budget_history(plan, "plan")["recent_user_spans"])
        self.assertEqual(
            budget_history(plan | {"resumed_task": {"id": 1}}, "plan")["recent_user_spans"], spans
        )


class SessionIntegration(LearningFixture, unittest.IsolatedAsyncioTestCase):
    async def test_initial_format_repair_is_terminal_and_reviewed_once(self):
        self.s.tasks.timeline.record(None, "request", "earlier")
        self.policy.reason.side_effect = [InvalidPlan(), answer("insufficient evidence")]
        await self.run_turn("missing detail")
        corrected = self.policy.reason.await_args.args[0]
        self.assertTrue(corrected["correct_reply_format"])
        self.assertNotIn("recall_available", corrected)
        self.policy.select.assert_awaited_once()
        self.assertEqual(self.policy.reason.await_count, 2)

    async def test_repair_cannot_query_act_repeat_or_bypass_a_veto(self):
        for second, expected_reviews in (
            (recall(), 0),
            (Plan(alternatives=[dict(op="key", key="left")]), 0),
            (InvalidPlan(), 0),
            (answer(), 1),
        ):
            self.policy.reason.reset_mock()
            self.policy.select.reset_mock()
            self.policy.reason.side_effect = [InvalidPlan(), second]
            self.policy.select.side_effect = Rejected("no")
            await self.run_turn("unknown", failed=True)
            self.assertEqual(self.policy.reason.await_count, 2)
            self.assertEqual(self.policy.select.await_count, expected_reviews)
            self.assertFalse(self.s.tasks.timeline.events)

    async def test_stale_repair_cannot_publish_or_disclose_more_history(self):
        async def change(state, *args, **kwargs):
            if not state.get("correct_reply_format"):
                raise InvalidPlan()
            self.s.state.summarize(self.s.state.memory)
            return answer()

        self.policy.reason.side_effect = change
        await self.run_turn("details", failed=True)
        self.policy.select.assert_not_awaited()
        self.assertFalse(self.s.spans)

    async def test_no_text_repair_on_screen_questions(self):
        self.policy.reason.side_effect = InvalidPlan()
        await self.run_turn("visible?", "screen_reply", failed=True)
        self.policy.reason.assert_awaited_once()
        self.policy.select.assert_not_awaited()

    async def test_revised_task_recall_and_resume_never_mix_sibling_history(self):
        book = self.s.tasks
        other = book.create("similar goal", self.s.frame)
        other.status = "paused"
        book.timeline.record(other, "reply", "sibling-only")
        item = book.begin("similar goal", self.s.frame)
        book.amend(item, "revised goal")
        book.interrupt(self.s.state, 1, self.s.frame, manual=False)
        self.policy.reason.side_effect = [recall(version=1), answer("original"), answer("next")]
        self.policy._reasoning.interpret_turn.return_value = json.dumps(
            {"intents": [{"kind": "reply", "text": "original?"}]}
        )
        await self.run_turn("original?", "semantic")
        self.assertIs(book.interrupted, item)
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["recalled_events"][0]["version"], 1)
        self.assertEqual(state["current_requirements"], item.spec.context())
        self.assertNotIn("sibling-only", str(self.policy.reason.await_args_list))
        self.send("frame", seq=2, app="editor", window="A", image="fresh")
        await self.run_turn(f"/resume {item.id}")
        self.assertTrue(item.resumed)
        self.assertEqual(other.status, "paused")
        resumed = self.policy.reason.await_args.args[0]
        self.assertIn("revised goal", str(resumed))
        self.assertNotIn("recalled_events", resumed)
        self.assertNotIn("sibling-only", str(resumed))

    async def test_takeover_requires_a_new_foreground_view_before_handback(self):
        item = self.s.tasks.begin("update", self.s.frame)
        self.send("takeover", serial=1)
        self.assertTrue(item.handoff)
        await self.run_turn("current status?")
        self.assertTrue(item.handoff)
        self.policy.reason.reset_mock()
        await self.run_turn("/resume 1")
        self.assertFalse(item.resumed)
        self.policy.reason.assert_not_awaited()
        self.send("frame", seq=2, app="editor", window="A", image="after manual edit")
        self.policy.ask.side_effect = lambda state, questions, *args: (
            {"progress": "done"} if "progress" in questions else {"intent": "ignore"}
        )
        await self.run_turn("/resume 1")
        self.assertEqual(item.status, "finished")
        self.assertEqual(self.policy.ask.await_args.args[2], "after manual edit")
        self.policy.reason.assert_not_awaited()

    async def test_saved_preference_reopens_disabled_after_edit_and_respects_revocation(self):
        self.cmd("save preference app charts in blue")
        self.cmd("topic 1 charts")
        self.cmd("enable 1")
        self.cmd("route 1")
        await self.s.close()
        self.s = Session(self.policy, self.events.append, hint_store=self.store)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True)
        self.send("frame", seq=1, app="editor", window="A", image="new session")
        await self.run_turn("charts preference?")
        self.assertIn("saved_hints", self.policy.reason.await_args.args[0])
        self.assertIn("memory_matches", self.policy.ask.await_args.args[0])
        self.cmd("edit 1 charts in green")
        await self.run_turn("charts preference?")
        self.assertNotIn("saved_hints", self.policy.reason.await_args.args[0])
        self.assertNotIn("memory_matches", self.policy.ask.await_args.args[0])
        self.cmd("enable 1")
        self.cmd("disable 1")
        await self.run_turn("charts preference?")
        self.assertNotIn("saved_hints", self.policy.reason.await_args.args[0])

    async def test_prior_experience_cannot_overrule_current_target_or_review(self):
        self.enable_workflow()
        self.cmd("route 1")
        request = "Inspect charts only, do not navigate"
        self.policy.reason.return_value = answer("new instructions")
        self.policy.select.side_effect = Rejected("disputed result")
        await self.run_turn(request, "command", failed=True)
        planned = self.policy.reason.await_args.args[0]
        self.assertEqual(planned["prior_workflow"], ["inspect", "navigate"])
        reviewed = self.policy.select.await_args.args[1]
        self.assertEqual(reviewed["current_request"], request)
        self.assertNotIn("prior_workflow", reviewed)
        self.assertNotIn("private note", str(reviewed))
        self.assertFalse(any(e.kind == "reply" for e in self.s.tasks.timeline.events))

    async def test_foreground_change_during_lookup_cancels_bound_task_reply(self):
        item = self.s.tasks.begin("report", self.s.frame)
        self.s.tasks.interrupt(self.s.state, 1, self.s.frame, manual=False)

        async def swap(state, *args, **kwargs):
            if "recalled_events" not in state:
                return recall()
            self.send("frame", seq=2, app="editor", window="B", image="different")
            return answer("obsolete")

        self.policy.reason.side_effect = swap
        await self.run_turn("earlier goal?", failed=True)
        self.policy.select.assert_not_awaited()
        self.assertIs(self.s.tasks.interrupted, item)
        self.assertFalse(any(e["event"] == "reply" for e in self.events))


class ContextFeedback(unittest.TestCase):
    def test_mixed_contexts(self):
        result = replay_contexts()
        self.assertLess(result["scoped"]["disjoint"], result["aggregate"]["disjoint"])
        self.assertEqual(
            result["scoped"]["aligned"] + result["scoped"]["missed_aligned"],
            result["aggregate"]["aligned"],
        )
        self.assertEqual(result["scoped"]["resumed"], 4)

    def test_context_pause_follows_goal_and_roles_without_labels_and_resets(self):
        memory, base = fixture("en")
        note = memory.store.book.items[0]
        note.route = True
        frame = replace(
            base, control_revision=1, bindings=(ControlBinding("1", "AXList", "private", None, False),)
        )
        for n, (goal, op) in enumerate([("click alpha", "scroll"), ("click beta", "click")] * 2):
            task = Task(n + 1, goal, "running", surface(frame))
            record(memory, frame, task, note, "exact", op)
        changed = replace(
            frame, control_revision=2, bindings=(ControlBinding("2", "AXList", "other", None, False),)
        )
        self.assertNotIn("phases", memory.routing("Editor", "click alpha", frame=changed)[0])
        self.assertNotIn("phases", memory.routing("Editor", "click alpha", frame=base)[0])
        self.assertIn("phases", memory.routing("Editor", "click beta", frame=changed)[0])
        self.assertIn("paused contexts 1", memory.command("feedback", "Editor"))
        self.assertNotIn("private", memory.command("feedback", "Editor"))
        memory.command("reset 1", "Editor")
        self.assertIn("phases", memory.routing("Editor", "click alpha", frame=frame)[0])

    def test_lookup_does_not_drop_qualifiers_or_cross_an_unresolved_modal(self):
        memory, frame = fixture("en")
        note = memory.store.book.items[0]
        note.topic = "report 2"
        task = Task(1, "report 3", "running", surface(frame))
        self.assertIsNone(memory.workflow_options(task, frame, task.goal))
        task.goal = "report 2"
        self.assertIsNone(
            memory.workflow_options(task, replace(frame, modal_unresolved=True), task.goal)
        )
