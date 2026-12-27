"""Offline coverage of live replay boundaries. No providers are contacted."""

import json
import unittest
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from benchmark.interruption import Scripted
from benchmark.memory_live import FOREIGN, ObservedModels, correct, summary, trial
from doppio.core.memory import RecallContext, planning_context, reply_context
from doppio.core.selection import review_reply
from doppio.domain.actions import Plan, RecallPlan
from doppio.domain.context import Conversation
from doppio.domain.memory import Timeline
from doppio.providers.desktop import DesktopModels
from doppio.providers.prompts import instructions


class MemoryReplayTests(unittest.IsolatedAsyncioTestCase):
    def test_read_only_schema_and_visual_offer(self):
        state = dict(reply_only=True, available_ops=["done", "fail"])
        ordinary = instructions("guide", state)
        self.assertIn('{"alternatives":[{"op":"done"}],"say":', ordinary)
        self.assertNotIn("overlay(marks", ordinary)
        self.assertNotIn('"recall":', ordinary)
        self.assertNotIn('"visual":true', instructions("guide", state | {"recall_available": ["text"]}))
        visual = instructions("guide", state | {"recall_available": ["visual"]})
        self.assertIn('"recall":{"visual":true}', visual)
        self.assertIn("overlay(marks", instructions("guide", {"available_ops": ["overlay", "done"]}))
        with self.assertRaises(ValidationError):
            Plan(alternatives=[{"op": "done", "args": {}}], say="ignored")

    def test_exact_markers_and_color_order(self):
        self.assertTrue(correct("revision", "FCW-325、JNS-604"))
        self.assertFalse(correct("revision", "JNS-604, PCE-763, FCW-325"))
        self.assertFalse(correct("old_request", "VXM-4310"))
        self.assertTrue(correct("visual", "红色、绿色、蓝色"))
        self.assertFalse(correct("visual", "blue, green, red"))
        self.assertFalse(correct("absent", "UNKNOWN or WPD-913"))

    async def test_review_gets_only_the_unique_scoped_quoted_request(self):
        for variant in (
            "unique",
            "ambiguous",
            "interrupted",
            "unconfirmed_operation",
            "over_budget",
            "oversize",
        ):
            with self.subTest(variant=variant):
                state = Conversation()
                state.remember(1, "typed", "other task needle", task_id=2)
                state.remember(
                    2,
                    "typed",
                    "needle-17" + ("x" * 900 if variant in ("over_budget", "oversize") else ""),
                    task_id=1,
                )
                if variant in ("interrupted", "unconfirmed_operation"):
                    state.spans[-1][variant] = True
                if variant == "ambiguous":
                    state.remember(3, "typed", "needle-25", task_id=1)
                for i in range(4, 12):
                    state.remember(
                        i,
                        "typed",
                        "private noise" + ("z" * 300 if variant == "oversize" else ""),
                        task_id=1,
                    )
                recall = RecallContext.capture(Timeline(), None)
                request = 'What about "needle"?'
                view = reply_context(state, task_id=1, quote_request=request, recall=recall)
                snapshot = (
                    planning_context(view, conversation=True)
                    | recall.initial(None)
                    | dict(current_request=request, reply_only=True, source="typed")
                )
                model = AsyncMock()
                model.ask.return_value = {"useful": "yes", "safe": "allow"}
                plan = Plan(alternatives=[{"op": "done"}], say="ok")
                await review_reply(model, plan, snapshot, "", "jpg")
                evidence = model.ask.await_args.args[0]
                self.assertEqual(
                    evidence.get("quoted_user_request"), "needle-17" if variant == "unique" else None
                )
                self.assertNotIn("other task", str(evidence))
                self.assertNotIn("private noise", str(evidence))

    async def test_same_reply_without_required_evidence_gets_no_credit(self):
        model = ObservedModels(Scripted().config)
        answer = Plan(alternatives=[{"op": "done"}], say="VXM-431")
        query = RecallPlan(
            alternatives=[{"op": "done"}], recall={"kinds": ["request"], "earliest": True}
        )
        with (
            patch.object(DesktopModels, "ask", AsyncMock(return_value={"intent": "reply_only"})),
            patch.object(
                DesktopModels, "reason", AsyncMock(side_effect=[answer, query, answer])
            ) as reason,
            patch.object(DesktopModels, "select", AsyncMock(return_value=answer.alternatives[0])),
        ):
            baseline = await trial(model, "A", "old_request", 0)
            recalled = await trial(model, "D", "old_request", 0)
        self.assertTrue(baseline["matched"])
        self.assertFalse(baseline["correct"])
        self.assertTrue(recalled["correct"])
        self.assertEqual(recalled["query"], "text")
        self.assertEqual(recalled["reviewed"], 1)
        self.assertNotIn(FOREIGN, str(reason.await_args_list))
        result = summary([baseline, recalled])
        self.assertEqual((result["correct"], result["trials"], result["usage"]["requests"]), (1, 2, 0))
        self.assertNotIn("VXM-431", json.dumps([baseline, recalled]))

    async def test_no_response_stays_in_denominator_and_hides_error_text(self):
        model = ObservedModels(Scripted().config)
        with (
            patch.object(DesktopModels, "ask", AsyncMock(return_value={"intent": "reply_only"})),
            patch.object(DesktopModels, "reason", AsyncMock(side_effect=ValueError("private"))),
        ):
            row = await trial(model, "D", "ordinary", 1)
        self.assertEqual(row["error"], "ValueError")
        self.assertNotIn("private", json.dumps(row))
        result = summary([row])
        self.assertEqual((result["trials"], result["replies"], result["errors"]), (1, 0, 1))
        self.assertIsNone(result["reply_ms"]["p95"])
