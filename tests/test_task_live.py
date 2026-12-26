"""Offline scorer contracts for the opt-in live Chromium benchmark."""

import unittest

from benchmark.task_live.scoring import score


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
