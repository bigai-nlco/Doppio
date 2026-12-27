"""Independent page scoring and isolation of the paid workflow comparison."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from benchmark.memory_tasks import (
    ARMS,
    COMPACT,
    SEED,
    TASKS,
    Probe,
    attempt,
    checks,
    order,
    paired,
    summarize,
)
from benchmark.task_live.__main__ import Trial
from benchmark.workflow_feedback import fixture
from doppio.core.workflow_feedback import WorkflowUse
from doppio.domain.actions import Plan
from doppio.domain.tasks import Task, surface
from doppio.metrics import NAMES
from doppio.providers import prompts
from doppio.services.tasks.lifecycle import finish
from tests.test_backend import config
from tests.test_episodic_memory import answer


class ReportChecks(unittest.TestCase):
    def score(self, case, clicks, *, page=None, denied=(), finished=True, error=False, log=None):
        if page is None:
            page = 2 if case.tabs else 0
        end = [*case.goal, page, list(clicks) if log is None else log]
        return checks(case, end, clicks, denied, finished, error)

    def test_expected_state_alone_never_passes(self):
        c = TASKS[0]
        for kw in (
            dict(denied=["key"]),
            dict(finished=False),
            dict(error=True),
            dict(log=[]),
            dict(page=2),
        ):
            self.assertFalse(all(self.score(c, c.expected, **kw).values()))
        self.assertFalse(all(self.score(c, []).values()))

    def test_full_order_and_no_extra_or_repeated_inputs(self):
        for case in TASKS:
            with self.subTest(case=case.name):
                self.assertTrue(all(self.score(case, case.expected).values()))
                self.assertEqual(self.score(case, case.expected[::-1])["path"], not case.ordered)
                for clicks in (case.expected + ("miss",), case.expected * 2, case.expected[1:]):
                    self.assertFalse(self.score(case, clicks)["path"])
        self.assertFalse(self.score(TASKS[2], TASKS[2].expected, page=1)["state"])

    def test_every_arm_once_per_case_with_counterbalanced_order(self):
        positions = []
        for i in range(len(TASKS)):
            arms = order(i)
            self.assertCountEqual(arms, ARMS)
            positions.append(arms.index("compact") < arms.index("current"))
        self.assertEqual(sum(positions), 2)

    def test_only_common_successes_measure_relative_effort(self):
        rows = []
        for case in ("a", "b"):
            for arm in ARMS:
                success = not (case == "b" and arm == "off")
                rows.append(
                    dict(
                        case=case,
                        arm=arm,
                        passed=success,
                        verified=success,
                        supplied=int(arm != "off"),
                        checks={"state": True, "path": True, "finished": success},
                        clicks=2 if success else 0,
                        elapsed_ms=10,
                        usage=dict(requests=3, cost=0.25),
                    )
                )
        self.assertEqual(summarize(rows)["off"]["attempted"], 2)
        self.assertEqual(summarize(rows)["off"]["passed"], 1)
        self.assertEqual(summarize(rows)["off"]["correct_but_unfinished"], 1)
        self.assertEqual(paired(rows)["gained"], 1)
        self.assertEqual(paired(rows)["lost"], 0)
        self.assertEqual(paired(rows)["complete"], 2)
        self.assertEqual(paired(rows)["common_successes"], 1)
        self.assertEqual(paired(rows)["effort"]["off"]["clicks"], 2)
        self.assertEqual(paired(rows)["effort"]["current"]["usage"]["cost"], 0.25)
        self.assertEqual(paired(rows[:-1])["incomplete"], 1)
        self.assertFalse(paired(rows[3:])["effort"])
        with self.assertRaises(ValueError):
            paired(rows + rows[:1])

    def test_method_instruction_is_conditional_and_preserves_evidence_boundaries(self):
        state = dict(source="typed", available_ops=["click", "done"], allow_subgoals=True)
        ordinary = prompts.instructions("mac", state)
        enriched = prompts.instructions("mac", state | dict(prior_workflow=["navigate"]))
        self.assertEqual(enriched, ordinary + "\n" + prompts.PRIOR_WORKFLOW)
        self.assertNotIn("prior_workflow", ordinary)
        for phrase in (
            "Never execute",
            "permission",
            "fresh evidence",
            "workflow_query",
        ):
            self.assertIn(phrase, prompts.PRIOR_WORKFLOW)
            self.assertIn(phrase, COMPACT)
        self.assertLess(len(COMPACT), len(prompts.PRIOR_WORKFLOW))


class BrowserBoundary(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.tab = AsyncMock()
        self.tab.shot.return_value = "synthetic"
        self.tab.read.return_value = ["All", "Q1", "Table", 0, []]
        self.policy = Probe(config())
        self.policy.ask = AsyncMock(return_value={"intent": "command"})
        self.policy.select = AsyncMock(side_effect=lambda plan, *args: plan.alternatives[0])

    async def test_outcomes_cannot_be_seeded_by_a_text_answer_or_model_claim(self):
        self.policy.reason = AsyncMock(return_value=answer())
        row, phases = await attempt(self.tab, self.policy, SEED, "seed")
        self.assertFalse(row["passed"] or phases)
        self.tab.click.assert_not_awaited()
        self.assertNotIn(SEED.text, json.dumps(row))

    async def test_no_method_without_verified_seed_or_clean_initial_state(self):
        self.policy.reason = AsyncMock()
        row, _ = await attempt(self.tab, self.policy, SEED, "compact")
        self.assertEqual(row["error"], "ValueError")
        self.tab.read.return_value = ["West", "Q3", "Chart", 0, []]
        row, _ = await attempt(self.tab, self.policy, SEED, "off")
        self.assertEqual(row["error"], "RuntimeError")
        self.policy.reason.assert_not_awaited()

    async def test_swapped_prompt_is_scoped_and_only_planner_receives_phases(self):
        current = prompts.PRIOR_WORKFLOW
        seen = []

        async def observe(state, *args, **kwargs):
            seen.append((prompts.PRIOR_WORKFLOW, state.get("prior_workflow")))
            self.assertNotIn("Report workflow", str(state))
            return answer()

        self.policy.reason = AsyncMock(side_effect=observe)
        for arm in ARMS:
            row, _ = await attempt(self.tab, self.policy, SEED, arm, ["navigate"])
            self.assertFalse(row["passed"])
            self.assertIsNone(row["error"])
            self.assertEqual(prompts.PRIOR_WORKFLOW, current)
        self.assertEqual(seen, [(current, None), (current, ["navigate"]), (COMPACT, ["navigate"])])
        for call in self.policy.select.await_args_list:
            self.assertNotIn("prior_workflow", call.args[1])

    async def test_revoked_action_does_not_reach_browser(self):
        self.policy.reason = AsyncMock(
            return_value=Plan(alternatives=[dict(op="click", x=0.3, y=0.4)], more=True)
        )
        trial = Trial(self.tab, self.policy, "test")
        original = trial.session._waiting

        def cancel(token):
            self.assertTrue(original(token))
            trial.session.revoke()
            return False

        with patch.object(trial.session, "_waiting", side_effect=cancel):
            try:
                await trial.turn(SEED.text)
            finally:
                await trial.session.close()
        self.tab.click.assert_not_awaited()
        self.assertEqual(trial.denied, ["click"])

    async def test_review_count_requires_supplied_method_and_never_scores_a_receipt(self):
        self.assertIn("workflow_review_required", NAMES)
        mem, frame = fixture("en")
        for withheld, attempted in ((True, True), (False, False), (False, True)):
            task = Task(1, "click", "running", surface(frame))
            use = WorkflowUse()
            use.bind(task, mem.store.book.items[0], frame, lookup=False, withheld=withheld)
            if attempted:
                task.propose({"op": "click"}, False)
                task.acknowledge(True)
            task.status = "review"
            work = Mock(saved_memory=mem, workflow_use=use)
            work.desktop.frame = frame
            book = Mock(current=task)
            book.finish.return_value = task
            await finish(book, work)
            if attempted and not withheld:
                work.desktop.metric.assert_called_once_with("workflow_review_required", 1)
            else:
                work.desktop.metric.assert_not_called()
            self.assertIn("No verified", mem.command("feedback", "Editor"))
            await finish(book, work)
            self.assertLessEqual(work.desktop.metric.call_count, 1)

    async def test_failure_reports_only_exception_type(self):
        self.tab.reset.side_effect = RuntimeError("private content")
        row, _ = await attempt(self.tab, self.policy, SEED, "off")
        self.assertNotIn("private content", json.dumps(row))
        self.assertFalse(row["passed"])
