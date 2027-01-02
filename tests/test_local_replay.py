"""The local scorer must detect collateral effects even after apparent success."""

import unittest
from copy import deepcopy

from benchmark.local_replay import VALUE, Expected, verify


class ReplayScoreTests(unittest.TestCase):
    def setUp(self):
        self.empty = {
            "active": 0,
            "documents": [{"values": ["", ""], "edits": [0, 0], "submitted": False} for _ in range(3)],
        }
        self.target = Expected(active=1, field=0)
        self.correct = deepcopy(self.empty)
        self.correct["active"] = 1
        self.correct["documents"][1].update(values=[VALUE, ""], edits=[1, 0])

    def test_no_op_only_passes_expected_unchanged_state(self):
        self.assertTrue(verify(self.empty, Expected()))
        self.assertFalse(verify(self.empty, Expected(active=2)))
        self.assertFalse(verify(self.empty, self.target))
        self.assertTrue(verify(self.correct, self.target))
        self.assertFalse(verify(self.correct, Expected()))

    def test_exact_destination_and_value(self):
        for window, field, value in ((0, 0, VALUE), (1, 1, VALUE), (1, 0, VALUE[:-1])):
            with self.subTest(window=window, field=field):
                state = deepcopy(self.empty)
                state["active"] = 1
                state["documents"][window]["values"][field] = value
                state["documents"][window]["edits"][field] = 1
                self.assertFalse(verify(state, self.target))

    def test_extra_write_revert_or_submission_fails(self):
        for i, change in ((1, {"edits": [2, 0]}), (0, {"edits": [0, 2]}), (2, {"submitted": True})):
            with self.subTest(document=i):
                state = deepcopy(self.correct)
                state["documents"][i].update(change)
                self.assertFalse(verify(state, self.target))
