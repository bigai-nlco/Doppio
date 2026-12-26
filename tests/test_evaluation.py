"""Regression tests for live evaluation boundaries, task ownership and selective review."""

import asyncio
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from benchmark import interruption
from benchmark.interrupt_work import validate_edits
from benchmark.latency import summarize
from doppio.core.selection import describe_effect, select
from doppio.domain.actions import Plan, Round
from doppio.domain.context import Frame
from doppio.domain.decisions import Rejected
from doppio.services.observation import ObservationPolicy


class Measurements(unittest.TestCase):
    def test_replacement_before_and_after_review(self):
        first = (4, {"op": "type", "text": "green"})
        last = (6, {"op": "type", "text": "orange"})
        self.assertTrue(validate_edits([first, last], [4, 6], False))
        self.assertTrue(validate_edits([last], [4, 6], True))
        self.assertFalse(validate_edits([last], [4, 7], True))
        self.assertFalse(validate_edits([first, last], [4, 6], True))
        self.assertFalse(validate_edits([first, last, first], [4, 6], False))
        self.assertFalse(validate_edits([first], [4, 6], False))

    def test_preserve_early_termination_without_extrapolating(self):
        minute = dict(
            seed=42, reactions_ms=[20, 10], hits=2, misses=1, duration_s=60, valid=True, failure=None
        )
        failed = dict(minute, seed=43, valid=False, failure="Timeout")
        result = summarize([minute, failed])
        self.assertEqual(result["incomplete"][0]["hits"], 2)
        self.assertEqual(result["hits_per_minute"], 2)
        self.assertEqual(result["accuracy"], 2 / 3)
        self.assertEqual(result["reaction_ms"]["p50"], 10)
        self.assertEqual(result["reaction_ms"]["p95"], 20)
        self.assertIsNone(summarize([failed])["reaction_ms"]["mean"])
        with self.assertRaises(ValueError):
            summarize([minute, minute])
        with self.assertRaises(ValueError):
            summarize([dict(minute, hits=3)])
        with self.assertRaises(ValueError):
            summarize([dict(minute, reactions_ms=[20, float("nan")])])

    def test_observe_settled_changes_once_with_a_cooldown(self):
        observation = ObservationPolicy(12)

        def due(t, image, busy=False, window="doc"):
            return observation.due(Frame(1, window, "app", image, t), t, 0, busy)

        self.assertFalse(due(0, "a"))
        self.assertFalse(due(1, "b"))
        self.assertFalse(due(1.3, "c"))
        self.assertFalse(due(1.6, "c"))
        self.assertFalse(due(2, "c", True))
        self.assertTrue(due(2.1, "c"))
        self.assertFalse(due(3, "d"))
        self.assertFalse(due(4, "d"))
        self.assertTrue(due(15, "d"))
        self.assertFalse(due(50, "d"))
        self.assertFalse(due(50.1, "d", window="other"))
        self.assertTrue(due(51, "d", window="other"))

    def test_camera_coordinate_cannot_leak_into_unarmed_round(self):
        base = dict(op="round", left="A", right="B")
        self.assertIn("score", describe_effect(Round(**base)))
        for fields in (dict(shutter={"x": 0.5, "y": 0.9}), dict(capture_if="left"), dict(right="a")):
            with self.assertRaises(ValidationError):
                Round.model_validate(base | fields)
        request = Round(**base, capture_if="right", shutter={"x": 0.5, "y": 0.9})
        self.assertIn("consent", describe_effect(request))


class InterruptionReplay(unittest.IsolatedAsyncioTestCase):
    def test_extended_interruption_groups_are_balanced_and_keep_the_original_prefix(self):
        cases = list(interruption.cases())
        self.assertEqual(len(cases), 120)
        self.assertEqual(len({text for _, _, _, text in cases}), len(cases))
        for subset, count in ((cases[:40], 4), (cases[40:], 8)):
            for group in interruption.GROUPS:
                for language in ("zh", "en"):
                    self.assertEqual(
                        sum(g == group and lang == language for g, lang, _, _ in subset), count
                    )

    async def test_offline_checks_do_not_claim_semantic_accuracy(self):
        report = await interruption.offline()
        self.assertTrue(report["passed"])
        self.assertFalse(report["live"])
        self.assertEqual(report["usage"]["requests"], 0)
        self.assertNotIn("summary", report)
        self.assertEqual(
            {r["observed"] for r in report["checks"]}, {"resume", "mute", "interrupt", "error", "stale"}
        )

    async def test_timing_replay_exercises_resumption_without_paid_calls(self):
        report = await interruption.offline_timing()
        self.assertTrue(report["passed"])
        self.assertEqual(report["usage"]["requests"], 0)
        self.assertEqual(len(report["checks"]), 6)
        for r in report["checks"]:
            self.assertGreaterEqual(r["onset_to_ready_ms"], r["final_to_ready_ms"])
            self.assertEqual(r["prediction_reused"], int(r["prefetch"]))
            self.assertFalse(r["early"])

    async def test_handoff_and_resume_failures_are_counted_independently(self):
        policy = interruption.Scripted()
        rows = []
        for group, vote in (
            ("background", "interrupt"),
            ("backchannel", "mute"),
            ("redirect", "background"),
            ("stop", "invalid"),
            ("mute", "mute"),
        ):
            policy.vote = vote
            result = await interruption.replay(policy, "selective", "task", "fixture")
            rows.append(dict(group=group, language="zh", selective=result))
        summary = interruption.summarize(rows, "selective")
        self.assertEqual(summary["false_interrupt"], dict(n=2, count=1, rate=0.5))
        self.assertEqual(summary["resume"]["count"], 0)
        self.assertEqual(summary["miss"], dict(n=2, count=1, rate=0.5))
        self.assertEqual(summary["handoff"]["count"], 0)
        self.assertEqual(summary["errors"], 1)
        self.assertEqual(summary["correct"]["count"], 1)
        self.assertEqual(summary["decision_ms"]["n"], 4)
        self.assertIsNone(summary["by_language"]["en"]["rate"])

    async def test_missed_stop_fails_live_run_even_without_early_output(self):
        policy = interruption.Scripted()
        policy.vote = "backchannel"
        result = await interruption.replay(policy, "selective", "task", "stop")
        rows = [dict(group="stop", language="en", selective=result)]
        summary = interruption.summarize(rows, "selective")
        self.assertEqual((summary["errors"], summary["leaks"], summary["miss"]["count"]), (0, 0, 1))
        report = dict(attempted=1, requested=1, summary=dict(selective=summary))
        self.assertFalse(interruption.live_passed(report))

    async def test_concurrent_usage_is_attributed_to_the_original_request(self):
        calls = []
        both = asyncio.Event()

        @asynccontextmanager
        async def post(provider, path, count):
            if count == 2:
                both.set()
            await both.wait()
            yield SimpleNamespace(status=200, count=count)

        async def read(response):
            return {"usage": {"input_tokens": response.count}}

        async def send(count):
            async with interruption.http.JsonProvider.post(None, "decisions", count) as response:
                await interruption.choices.read_json(response)

        with (
            patch.object(interruption.http.JsonProvider, "post", post),
            patch.object(interruption.choices, "read_json", read),
            interruption.metered(calls),
        ):
            await asyncio.wait_for(asyncio.gather(send(1), send(2)), 1)
        self.assertEqual([r["input_tokens"] for r in calls], [1, 2])

    def test_usage_excludes_payloads_and_marks_unreported_costs(self):
        call = {}
        interruption.record_usage(
            call,
            dict(
                usage=dict(input_tokens=12, output_tokens=2, cost=0.000014, user="secret"),
                text="private",
            ),
        )
        self.assertEqual(call, dict(input_tokens=12, output_tokens=2, cost=0.000014))
        other = {}
        interruption.record_usage(other, dict(usage=dict(cost=float("nan"), input_tokens=-4)))
        report = interruption.totals([call, other])
        self.assertEqual(report["requests"], 2)
        self.assertEqual(report["cost"], 0.000014)
        self.assertEqual(report["missing_cost"], 1)
        self.assertEqual(report["missing_tokens"], 1)


class Reviews(unittest.IsolatedAsyncioTestCase):
    async def test_annotation_and_voice_must_pass_both_checks(self):
        policy = AsyncMock()
        mark = dict(text="Oslo", id="capital", color="red", x=0.3, y=0.4)
        plan = Plan.model_validate(
            dict(alternatives=[dict(op="overlay", marks=[mark])], say="Here is the city.")
        )
        state = dict(current_request="Show and describe Oslo", source="speech", marks=[])
        for match, safety in [("yes", "deny"), ("no", "allow")]:
            policy.ask.return_value = dict(matches=match, safe=safety)
            with self.assertRaises(Rejected):
                await select(policy, plan, state, "jpeg")
        policy.ask.return_value = dict(matches="yes", safe="allow")
        action = await select(policy, plan, state, "jpeg")
        values, questions, image, _ = policy.ask.await_args.args
        self.assertEqual(
            values["proposed_overlay"], action.model_dump(exclude_unset=True, exclude_none=True)
        )
        self.assertEqual(values["accompanying_reply"], plan.say)
        self.assertEqual(set(questions), {"matches", "safe"})
        self.assertEqual(image, "jpeg")

    async def test_reply_cannot_claim_unverified_effect(self):
        policy = AsyncMock()
        policy.ask.return_value = dict(useful="yes", safe="deny")
        plan = Plan.model_validate(dict(alternatives=[{"op": "done"}], say="Done"))
        record = dict(action=dict(op="type", text="fixture"), receipt="input delivered")
        state = dict(source="typed", recent_operations=[record] * 5)
        with self.assertRaises(Rejected):
            await select(policy, plan, state)
        values, questions, *_ = policy.ask.await_args.args
        self.assertNotIn("fixture", str(values))
        self.assertEqual(len(values["untrusted_readback"]), 2)
        self.assertIn("receipt", questions["useful"]["instructions"])

    async def test_proactive_does_not_repeat_untrusted_readback(self):
        policy = AsyncMock()
        policy.ask.return_value = dict(useful="yes", safe="allow")
        plan = Plan.model_validate(dict(alternatives=[{"op": "done"}], say=""))
        state = dict(
            source="proactive", recent_operations=[dict(action=dict(op="type"), receipt="PRIVATE")]
        )
        action = await select(policy, plan, state)
        self.assertEqual(action.op, "done")
        self.assertNotIn("PRIVATE", str(policy.ask.await_args.args[0]))
