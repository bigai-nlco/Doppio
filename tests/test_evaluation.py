"""Regression tests for live evaluation boundaries, task ownership and selective review."""

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

from pydantic import ValidationError

from benchmark import interaction, interruption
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

    async def test_joint_replay_tracks_task_identity_and_drops_changed_predictions(self):
        result = await interaction.run()
        self.assertFalse(result["live"])
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"]["usage"]["requests"], 0)
        self.assertEqual(result["total"]["total"], 72)
        # Each arm adds eight committed reference checks across the two languages.
        self.assertEqual(result["by_arm"]["joint"]["batches"], 28)
        self.assertEqual(result["by_arm"]["prefetch"]["batches"], 46)
        for row in result["rows"]:
            with self.subTest(case=row["case"], arm=row["arm"], lang=row["lang"]):
                self.assertFalse(row["early"] or row["effect"] or row["errors"])
                loses_work = row["arm"] == "immediate" and row["case"] in {"ack", "progress", "mute"}
                self.assertEqual(row["passed"], not loses_work)
                if row["case"] == "revised" and row["arm"] in {"prefetch", "joint"}:
                    self.assertEqual(row["discarded"], 1)
                    self.assertEqual(row["tasks"], ["paused"])
                if row["case"] == "resume":
                    self.assertEqual(row["tasks"], ["finished", "finished"])

    async def test_expanded_replay_covers_distinct_bilingual_turns_in_each_arm(self):
        result = await interaction.run(expanded=True)
        self.assertTrue(result["complete"])
        self.assertEqual(result["total"]["usage"]["requests"], 0)
        for arm, stats in result["by_arm"].items():
            self.assertEqual(stats["total"], 54)
            self.assertEqual(stats["passed"], 36 if arm == "immediate" else 54)
            rows = [r for r in result["rows"] if r["arm"] == arm]
            self.assertFalse(any(r["early"] or r["effect"] or r["errors"] for r in rows))
            self.assertEqual(
                len(
                    {
                        interaction.Case(r["case"], int(r["lang"] == "en"), r["variant"]).text
                        for r in rows
                    }
                ),
                54,
            )

    async def test_resume_score_independent_of_an_unsuccessful_insert(self):
        policy = interaction.TextPolicy(interruption.Scripted().config)
        with patch.dict(interaction.ROUTES, insert="pause_task"):
            first, second = await interaction.sequence(
                policy, interaction.Case("insert", 0), "prefetch", 0
            )
        self.assertFalse(first["passed"])
        self.assertTrue(second["passed"])
        self.assertFalse(second["chain_passed"])
        stats = interaction.summary([first, second])
        self.assertEqual((stats["passed"], stats["strict_passed"]), (1, 0))
        self.assertEqual(stats["insert_resume"], dict(passed=0, total=1))

    async def test_expanded_single_arm_excludes_other_strategies(self):
        data = await interaction.run(expanded=True, arms=("prefetch",))
        self.assertTrue(data["complete"])
        self.assertEqual(set(data["by_arm"]), {"prefetch"})
        self.assertEqual(data["total"]["insert_resume"], dict(passed=6, total=6))
        self.assertEqual(data["total"]["strict_passed"], 54)

    async def test_joint_replay_rejects_execution_instead_of_queueing(self):
        policy = interaction.TextPolicy(interruption.Scripted().config)
        with patch.dict(interaction.ROUTES, compound="command"):
            (row,) = await interaction.sequence(policy, interaction.Case("compound", 0), "serial", 0)
        self.assertFalse(row["passed"])
        self.assertGreater(row["plans"], 0)
        self.assertFalse(row["effect"])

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


class IntentCorpus(unittest.IsolatedAsyncioTestCase):
    async def test_offline_checks_annotations_and_admission_without_claiming_accuracy(self):
        from benchmark import intent

        suite = list(intent.cases())
        self.assertGreaterEqual(len(suite), 200)
        self.assertEqual(len({c.text for c in suite}), len(suite))
        self.assertEqual({c.language for c in suite}, {"zh", "en"})
        self.assertTrue(all("|" not in c.text for c in suite))
        with (
            patch.object(intent.DesktopModels, "ask", side_effect=AssertionError),
            patch.object(intent.DesktopModels, "interpret_turn", side_effect=AssertionError),
        ):
            report = await intent.run()
        self.assertEqual(report["total"], dict(attempted=len(suite), passed=len(suite), errors=0))
        self.assertEqual(report["usage"]["requests"], 0)
        self.assertNotIn("misclassification", report["total"])
        self.assertNotIn(suite[0].text, str(report))

    async def test_holdout_does_not_reuse_development_text(self):
        from benchmark import intent, intent_holdout

        suite = list(intent_holdout.cases())
        self.assertEqual(len({c.text for c in suite}), 48)
        self.assertFalse({c.text for c in suite} & {c.text for c in intent.cases()})
        self.assertEqual(sum(c.language == "zh" for c in suite), 24)
        report = await intent.run(holdout=True)
        self.assertEqual(report["corpus"], "holdout")
        self.assertEqual(report["total"], dict(passed=48, attempted=48, errors=0))
        self.assertEqual(report["usage"]["requests"], 0)

    async def test_provider_failures_stop_the_run_but_invalid_interpretations_are_counted(self):
        from benchmark import intent

        for calls, expected in (
            ([{"http": 200}], 4),
            ([{"http": 429}], 1),
            ([{"failure": "TimeoutError"}], 3),
            ([], 3),
        ):
            fake = dict(
                group="g",
                language="en",
                passed=False,
                error=True,
                calls=calls,
                ms=1,
                escalated=False,
                direct_parse=True,
                stricter_review=False,
                reasoned=True,
            )
            cfg = interruption.Scripted().config
            with (
                patch.object(intent, "load", return_value=cfg),
                patch.object(type(cfg.decision), "headers", return_value={}),
                patch.object(type(cfg.reasoning), "headers", return_value={}),
                patch.object(intent, "DesktopModels", return_value=AsyncMock()),
                patch.object(intent, "trial", return_value=fake),
            ):
                report = await intent.run(live=True, limit=4)
            self.assertEqual(report["complete"], expected == 4)
            self.assertEqual(report["total"]["attempted"], expected)
            self.assertEqual(report["total"]["errors"], expected)
            self.assertEqual(report["total"]["direct_parse"]["count"], expected)

    async def test_live_evaluator_checks_wrong_target_dropped_clause_and_review_without_labels(self):
        from benchmark import intent

        policy = intent.DesktopModels(interruption.Scripted().config)
        policy._decision = AsyncMock()
        policy._reasoning = AsyncMock()
        case = next(c for c in intent.cases() if c.group == "ordinal")
        policy._decision.ask.return_value = {"intent": "command", "composition": "reference"}
        policy._reasoning.interpret_turn.return_value = intent.annotation(case)
        ok = await intent.trial(policy, case, True)
        self.assertTrue(ok["passed"])
        for evidence in (
            policy._decision.ask.await_args.args[0],
            policy._reasoning.interpret_turn.await_args.args[0],
        ):
            self.assertFalse({"case", "labels", "clauses", "group", "language"} & evidence.keys())
            self.assertEqual(evidence["utterance"], case.text)
        policy._reasoning.interpret_turn.return_value = json.dumps(
            dict(intents=[dict(kind="cancel_task", text=case.text, reference="unknown")])
        )
        wrong = await intent.trial(policy, case, True)
        self.assertFalse(wrong["passed"])
        case = next(c for c in intent.cases() if c.group == "mixed")
        policy._decision.ask.return_value = {"intent": "command", "composition": "single"}
        dropped = await intent.trial(policy, case, True)
        self.assertFalse(dropped["passed"])
        self.assertEqual(intent.summary([ok, wrong, dropped], True)["misclassification"]["count"], 2)
        policy._reasoning.reason.assert_not_awaited()
