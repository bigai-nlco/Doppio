"""Offline contracts. Executing Blender always requires an explicit CLI mode."""

import unittest
from dataclasses import asdict

from benchmark.app_interaction.__main__ import Blocked, event_for
from benchmark.app_interaction.blender import CASES, checks


class AppInteractionTests(unittest.TestCase):
    def test_app_data_stays_out_of_common_tasks(self):
        from benchmark.common_tasks import TASKS

        self.assertNotIn("blender", repr(TASKS).lower())
        self.assertTrue(all(name.startswith("blender.") for name in CASES))

    def test_window_adapter_has_no_system_input_or_general_text(self):
        for action in (
            {"op": "type", "text": "a"},
            {"op": "key", "key": "q", "modifiers": ["cmd"]},
            {"op": "key", "key": "delete"},
            {"op": "click", "button": "option", "x": 0.5, "y": 0.5},
            {"op": "open", "target": "finder"},
        ):
            with self.assertRaises(Blocked):
                event_for(action)
        self.assertEqual(event_for({"op": "key", "key": "g"}), ("key", {"key": "g"}))

    def test_numeric_input_accepts_no_shortcuts_code_or_submission(self):
        self.assertEqual(event_for({"op": "type", "text": "-1.5"}), ("number", {"digits": "-1.5"}))
        for value in ("2\\n", "42\n", "x2", "3+5", "0;", "1e10", "10000000"):
            with self.assertRaises(Blocked):
                event_for({"op": "type", "text": value})

    def test_numbers_without_confirmation_and_unrelated_edits_fail(self):
        step = CASES["blender.compound"][1]
        scene = asdict(step) | dict(active=True, only=True, intact=True, modal=False)
        self.assertFalse(checks(step, scene, ["key"]))
        for change in (
            dict(modal=True),
            dict(active=False),
            dict(intact=False),
            dict(only=False),
            dict(rotation=(0, 0, 0)),
            dict(location=(0, 0, 0)),
            dict(scale=(1, 1, 1)),
        ):
            self.assertTrue(checks(step, scene | change, ["key"]))
        self.assertTrue(checks(step, scene, []))
