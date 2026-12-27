"""Workflow adaptation requires independent review and verified observed steps."""

import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

from benchmark.workflow_feedback import fixture, replay, trial
from doppio.core.saved_memory import SavedMemory
from doppio.core.workflow_feedback import WorkflowUse
from doppio.domain.actions import Plan
from doppio.domain.decisions import InvalidPlan, Rejected
from doppio.domain.saved_memory import HintBook
from doppio.domain.tasks import Task, surface
from doppio.metrics import NAMES
from tests.test_episodic_memory import answer
from tests.test_memory_learning import LearningFixture
from tests.test_memory_use import query


class Feedback(unittest.TestCase):
    def setUp(self):
        self.m, self.frame = fixture("en")
        self.note = self.m.store.book.items[0]
        self.note.route = True
        self.initial = self.m.store.book.model_dump_json()

    def task(self, text="click"):
        return Task(1, text, "running", surface(self.frame))

    def planned(self, goal="click", mode="exact"):
        t, use = self.task(goal), WorkflowUse()
        choices = self.m.workflow_options(t, self.frame, goal, track=use)
        if choices:
            use.bind(t, choices[mode], self.frame, lookup=mode != "exact")
        return t, use

    def finish(self, t, *ops):
        for op in ops:
            t.propose(dict(op=op), False)
            t.acknowledge(True)
            t.observed()
        t.proof = "visual"
        t.status = "finished"

    def compare(self, *ops, goal="click", mode="exact"):
        t, use = self.planned(goal, mode)
        self.finish(t, *ops)
        return self.m.assess(use, t, self.frame)

    def command(self, cmd="feedback"):
        return self.m.command(cmd, "Editor")

    def test_pause_filters_routing_phases_and_never_falls_back_to_consult(self):
        for _ in range(2):
            self.assertEqual(self.compare("scroll"), "workflow_disjoint")
        self.assertIsNone(self.m.for_task(self.task(), self.frame, "click"))
        self.assertIsNone(self.m.workflow("Editor", "click"))
        self.assertNotIn("phases", self.m.routing("Editor", "click")[0])
        self.assertEqual(self.m.selected("Editor", "click")[0]["text"], self.note.text)
        self.assertIn("paused", self.command("audit"))
        self.assertIn("disjoint 2", self.command())
        self.assertNotIn(self.note.text, self.command())
        self.assertNotIn("click", self.command())
        self.assertEqual(self.initial, self.m.store.book.model_dump_json())

    def test_verified_recovery_cannot_credit_the_withheld_method(self):
        self.compare("scroll")
        self.compare("scroll")
        self.assertIsNone(self.compare("scroll"))
        self.assertEqual(self.compare("click"), "workflow_resumed")
        self.assertIn("aligned 0", self.command())
        self.assertNotIn("paused", self.command())
        self.assertTrue(self.m.workflow("Editor", "click"))
        self.assertEqual(self.compare("click", "click"), "workflow_aligned")

    def test_partial_alignment_resets_streak_and_allows_variation(self):
        self.compare("scroll")
        self.assertEqual(self.compare("scroll", "click"), "workflow_partial")
        self.compare("scroll")
        self.compare("scroll")
        self.assertNotIn("paused", self.command())
        self.compare("scroll")
        self.assertIn("paused", self.command())

    def test_lookup_and_exact_are_separate_and_a_paused_winner_does_not_promote_another(self):
        self.note.topic = "click blue disk"
        for _ in range(2):
            self.compare("scroll", goal="blue disk", mode="related")
        self.assertTrue(self.m.workflow("Editor", "click blue disk"))
        self.assertIsNone(self.m.for_task(self.task("previous"), self.frame, "previous"))
        other = self.note.updated(id=2, topic="disk locations", text="different")
        self.m.store.book = HintBook(serial=2, items=[self.note, other])
        self.assertIsNone(self.m.for_task(self.task("blue disk"), self.frame, "blue disk"))
        self.assertIn("lookup", self.command())
        self.assertNotIn("exact", self.command())

    def test_metadata_changes_and_ineligible_tasks_discard_the_sample(self):
        for change in (
            dict(handoff=True),
            dict(read_only=True),
            dict(resumed=True),
            dict(proof="gesture"),
            dict(status="review"),
            dict(external=True),
            dict(changes=[("amend", "updated")]),
            dict(proposals=4),
        ):
            t, use = self.planned()
            self.finish(t, "click")
            with self.subTest(fields=list(change)), patch.multiple(t, **change):
                self.assertIsNone(self.m.assess(use, t, self.frame))
        for change in (
            dict(route=False),
            dict(expires=2200000000),
            dict(topic="different"),
            dict(reuse=False, consult=False),
            dict(audience="", reuse=False, route=False, consult=False),
        ):
            t, use = self.planned()
            self.finish(t, "click")
            with patch.multiple(self.note, **change):
                self.assertIsNone(self.m.assess(use, t, self.frame))
        self.assertIn("No verified", self.command())

    def test_no_transfer_between_tasks_rebound_windows_or_multiple_reviews(self):
        for change in (
            dict(surface_seq=42),
            dict(window="B"),
            dict(controls_incomplete=True),
            dict(foreground=False),
            dict(desktop_unavailable=True),
        ):
            t, use = self.planned()
            self.finish(t, "click")
            self.assertIsNone(self.m.assess(use, t, replace(self.frame, **change)))
        t, use = self.planned()
        self.finish(t, "click")
        self.assertIsNone(self.m.assess(use, replace(t), self.frame))
        self.assertEqual(self.m.assess(use, t, self.frame), "workflow_aligned")
        self.assertIsNone(self.m.assess(use, t, self.frame))
        self.assertIn("aligned 1", self.command())

    def test_scope_revocation_and_session_lifetime(self):
        self.compare("scroll")
        self.assertIn("No verified", self.m.command("feedback", "Other"))
        self.assertIn("current application", self.m.command("reset 1", "Other"))
        self.assertIn(
            "No verified", SavedMemory(self.m.store, self.m.audience).command("feedback", "Editor")
        )
        self.command("learn off")
        self.assertIn("disjoint 1", self.command())
        self.assertIn("Permissions unchanged", self.command("reset 1"))
        self.assertIn("No verified", self.command())
        self.compare("click")
        self.m.reset()
        self.assertIn("No verified", self.command())
        self.assertEqual(self.initial, self.m.store.book.model_dump_json())

    def test_conflict_expiry_and_unavailable_storage_do_not_count(self):
        for reason in ("conflict", "expired", "error"):
            t, use = self.planned()
            self.finish(t, "click")
            with self.subTest(reason=reason), patch.object(self.m.store, "load") as read:
                if reason == "conflict":
                    read.return_value = HintBook(serial=2, items=[self.note, self.note.updated(id=2)])
                elif reason == "expired":
                    read.return_value = HintBook(serial=1, items=[self.note.updated(expires=1)])
                else:
                    read.side_effect = OSError()
                with patch.object(self.m.store, "replace"):
                    self.assertIsNone(self.m.assess(use, t, self.frame))
        self.assertIn("No verified", self.command())

    def test_offline_pairs_include_lost_matches_and_recovery(self):
        result = replay()
        self.assertEqual(result["off"]["attempted"], 120)
        self.assertEqual(result["off"]["missed_aligned"], 48)
        self.assertEqual(result["P13"]["workflow_disjoint"], 48)
        self.assertEqual(result["P14"]["workflow_disjoint"], 32)
        self.assertEqual(result["P14"]["resumed"], 4)
        self.assertEqual(result["P14"]["missed_aligned"], 4)
        self.assertEqual(result["P14"]["unverified"], 24)


class FeedbackSession(LearningFixture, unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        await super().asyncSetUp()
        self.enable_workflow()
        self.cmd("consult 1")
        self.policy.ask.return_value = {"intent": "command"}

    async def action(self, *, lookup=False, correction=False, clauses=None):
        actions = [Plan(alternatives=[dict(op="click", x=0.3, y=0.4)], more=True), answer()]
        if lookup:
            actions.insert(0, query())
        if correction:
            actions.insert(0, InvalidPlan("bad format"))
        self.policy.reason.side_effect = actions
        posted = asyncio.Event()
        self.events.clear()

        def output(event):
            self.events.append(event)
            if event["event"] == "action":
                posted.set()

        self.s.output = output
        text = "use previous method" if lookup else "open charts"
        if clauses:
            self.policy.ask.return_value = {"intent": "semantic"}
            self.policy._reasoning.interpret_turn.return_value = json.dumps(dict(intents=clauses))
            text = "".join(x["text"] for x in clauses)
        self.send("say", text=text)
        async with asyncio.timeout(3):
            job = self.s.jobs["work"]
            await posted.wait()
            msg = next(e for e in self.events if e["event"] == "action")
            self.send("receipt", id=msg["id"], result="ok")
            self.send("frame", seq=2, app="editor", window="A", image="changed")
            await job
        self.assertEqual(self.s.tasks.records[1].status, "finished")

    async def test_verified_action_reaches_feedback_on_shared_work_copy(self):
        await self.action()
        self.assertIn("exact · aligned 0 · partial 1", self.cmd("feedback"))
        self.assertTrue(
            {
                "workflow_supplied",
                "workflow_partial",
                "workflow_aligned",
                "workflow_disjoint",
                "workflow_resumed",
            }
            <= NAMES
        )
        self.assertNotIn("prior_workflow", self.policy.select.await_args_list[0].args[1])

    async def test_structured_start_credits_verified_method_at_turn_end(self):
        await self.action(clauses=[dict(kind="create_task", schedule="now", text="open charts")])
        self.policy._reasoning.interpret_turn.assert_awaited_once()
        self.assertIn("exact · aligned 0 · partial 1", self.cmd("feedback"))

    async def test_group_credits_verified_method_before_queueing_unrelated_goal(self):
        await self.action(
            clauses=[
                dict(kind="create_task", schedule="now", text="open charts"),
                dict(kind="create_task", schedule="queue", text=", then queue notes"),
            ]
        )
        self.assertTrue(self.s.tasks.records[2].queued)
        self.assertIn("exact · aligned 0 · partial 1", self.cmd("feedback"))

    async def test_consult_counts_only_delivered_phases(self):
        await self.action(lookup=True)
        self.assertIn("lookup · aligned 0 · partial 1", self.cmd("feedback"))
        for call in self.policy.select.await_args_list:
            self.assertNotIn("prior_workflow", call.args[1])

    async def test_replaced_malformed_plan_is_not_credited(self):
        await self.action(correction=True)
        self.assertIn("No verified", self.cmd("feedback"))

    async def test_showing_choices_or_text_response_and_veto_are_not_outcomes(self):
        await self.run_turn("use previous method", "command")
        await self.run_turn("open charts", "command")
        self.policy.select.side_effect = Rejected("veto")
        await self.run_turn("open charts", "command", failed=True)
        self.assertIn("No verified", self.cmd("feedback"))

    async def test_same_phases_but_changed_topic_prohibits_release(self):
        async def mutate(*args, **kwargs):
            book = self.store.load()
            self.store.replace(book, HintBook(serial=1, items=[book.items[0].updated(topic="open")]))
            return answer()

        self.policy.reason.side_effect = mutate
        await self.run_turn("open charts", "command", failed=True)
        self.policy.select.assert_not_awaited()

    async def test_probe_uses_only_fresh_evidence_in_review_and_checks_coordinates(self):
        policy = Mock()
        policy.reason = AsyncMock(return_value=Plan(alternatives=[dict(op="click", x=0.5, y=0.5)]))
        policy.select = AsyncMock(side_effect=lambda plan, *args: plan.alternatives[0])
        result = await trial(policy, "P13", "zh", True, "synthetic")
        self.assertTrue(result["supplied"])
        self.assertFalse(result["passed"])
        self.assertNotIn("prior_workflow", policy.select.await_args.args[1])
        result = await trial(policy, "P14", "zh", True, "synthetic")
        self.assertFalse(result["supplied"])
        self.assertFalse(result["passed"])
