"""Offline checks for task lifecycle replay and the opt-in Chromium benchmark."""

import unittest
from unittest.mock import AsyncMock, Mock

from benchmark.task_live.__main__ import Trial
from benchmark.task_live.scoring import score
from benchmark.task_management import evaluate
from tests.test_backend import config, plan


def turn(status, *, clicks=0, receipt="none", question=False):
    return {
        "error": False,
        "clicks": clicks,
        "tasks": [{"id": 1, "status": status, "receipt": receipt, "question": question}]
        if status
        else [],
    }


def trial(name, *turns, clicks=()):
    return {
        "name": name,
        "turns": turns,
        "met": True,
        "denied": [],
        "clicks": list(clicks),
        "actions": ["click"] * len(clicks),
        "manual": [],
        "interrupted": False,
    }


class TaskReplayTests(unittest.IsolatedAsyncioTestCase):
    async def test_offline_replay_checks_handback_and_scheduling_without_dispatch(self):
        report = await evaluate()
        self.assertEqual(set(report), {"admission", "resume", "verification", "scheduling"})
        for category, row in report.items():
            with self.subTest(category=category):
                self.assertGreater(row["total"], 0)
                self.assertEqual(row["passed"], row["total"])


class BrowserDispatchTests(unittest.IsolatedAsyncioTestCase):
    async def run_click(self, *, cancel):
        policy = AsyncMock()
        policy.config = config()
        policy.metric = Mock()
        policy.ask.return_value = {"intent": "command"}
        policy.reason.return_value = plan("click", x=0.2, y=0.4)
        policy.select.side_effect = lambda p, *_: p.alternatives[0]
        tab = AsyncMock()
        tab.shot.return_value = "before"
        trial = Trial(tab, policy, "local")
        self.addAsyncCleanup(trial.session.close)

        async def read():
            if cancel and trial.session.pending:
                next(iter(trial.session.pending.values())).future.cancel()
            return ["cell", "row", "style", ["cell"] if tab.click.await_count else []]

        tab.read.side_effect = read
        tab.click.side_effect = lambda *_: setattr(tab.shot, "return_value", "after")
        await trial.turn("Choose the next item")
        return trial

    async def test_live_receipt_permits_one_click(self):
        trial = await self.run_click(cancel=False)
        trial.tab.click.assert_awaited_once_with(0.2, 0.4)
        self.assertEqual(trial.real, ["cell"])
        self.assertEqual(trial.denied, [])

    async def test_receipt_revoked_during_page_read_prevents_click(self):
        trial = await self.run_click(cancel=True)
        trial.tab.click.assert_not_awaited()
        self.assertEqual(trial.denied, ["click"])


class TaskEvaluationTests(unittest.TestCase):
    def test_chat_requires_an_answer_but_no_task_or_action(self):
        row = trial("screen", turn(None)) | {"answer": True}
        self.assertEqual(score(row), [])
        self.assertEqual(score(row | {"turns": [turn("finished")]}), ["unwanted_task"])
        self.assertEqual(score(row | {"answer": False}), ["missing_or_wrong_answer"])
        self.assertEqual(score(row | {"actions": ["click"]}), ["unexpected_action"])

    def test_page_result_order_and_controller_closure_are_independent(self):
        row = trial("ordered", turn("finished"), clicks=["Q2", "West"])
        self.assertEqual(score(row), [])
        self.assertEqual(score(row | {"met": False}), ["wrong_report"])
        self.assertEqual(score(row | {"clicks": ["West", "Q2"]}), ["order_or_scope"])
        self.assertEqual(score(row | {"turns": [turn("review")]}), ["not_one_finished_task"])
        self.assertIn("repeat_or_miss", score(row | {"clicks": ["Q2", "Q2", "West"]}))
        self.assertEqual(
            score({"name": "ordered", "turns": [], "exception": "TimeoutError"}), ["incomplete_run"]
        )

    def test_late_receipt_requires_review_even_when_the_input_landed(self):
        review = turn("review", clicks=1, receipt="unconfirmed")
        row = trial("lost", review, review, clicks=["West"]) | {"interrupted": True}
        self.assertEqual(score(row), [])
        self.assertIn("uncertain_receipt", score(row | {"turns": [review, turn("finished")]}))
        self.assertIn("uncertain_receipt", score(row | {"clicks": ["West", "West"]}))

    def test_side_question_must_preserve_pending_clarification(self):
        waiting = turn("waiting", question=True)
        side = waiting | {"amount": True}
        row = trial("aside", waiting, side, turn("finished", clicks=1), clicks=["Q2"])
        self.assertEqual(score(row), [])
        side["tasks"] = [{"id": 2, "status": "waiting", "question": True}]
        self.assertEqual(score(row), ["lost_question"])

    def test_correct_page_does_not_excuse_an_unrelated_revision_or_early_write(self):
        row = trial(
            "revision",
            turn("paused"),
            turn("paused"),
            turn("paused"),
            turn("finished"),
            clicks=["West", "Q4"],
        )
        self.assertEqual(score(row), [])
        row["turns"][1]["clicks"] = 1
        self.assertIn("revision_binding", score(row))
        self.assertIn("superseded_choice", score(row | {"clicks": ["East", "West", "Q4"]}))
