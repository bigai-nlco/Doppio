"""Closed-loop, streaming and telemetry contracts. No provider or host access."""

import asyncio
import json
import time
import unittest
from contextlib import aclosing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock, patch

from doppio.core.workflows.sequence import StepStream
from doppio.domain.context import Frame
from doppio.domain.decisions import InvalidPlan, question
from doppio.inference import TurnCalls, model_call, trace_scope
from doppio.metrics import Metrics
from doppio.providers.choices import Abstained
from doppio.providers.live import LiveModels
from doppio.providers.sequence import PlanDecoder
from tests.test_backend import config, plan


class StreamingContract(unittest.TestCase):
    def test_canvas_route_advertises_only_reviewable_gestures(self):
        from doppio.providers.live_prompts import stream_route

        state = dict(native_item_scope=True, available_ops=["keys", "click", "scroll"])
        system, ops, request = stream_route(state)
        self.assertEqual(ops, ["gesture"])
        self.assertIn('"op":"gesture"', system)
        self.assertNotIn('"op":"link"', system)
        self.assertNotIn("navigation", request)
        self.assertNotIn("gesture", stream_route(state | {"native_item_scope": False})[1])

    def test_lookup_contract_does_not_suggest_navigation(self):
        from doppio.providers.live_prompts import stream_route

        state = dict(
            application_lookup=True,
            available_ops=["click", "press", "scroll"],
            controls=[dict(role="AXButton", id="a" * 16)],
        )
        _, ops, request = stream_route(state)
        self.assertEqual(ops, ["control"])
        self.assertNotIn("link", request)
        initial = plan("press", id="a" * 16)
        initial.more = True
        for tail in [dict(op="link", label="Other"), dict(op="field", label="Name", text="Alpha")]:
            d = PlanDecoder(state, lambda _row: None, 1)
            with self.assertRaises(InvalidPlan):
                d.feed(json.dumps(dict(reply=True, steps=[initial.model_dump(), tail])))
                d.finish()


class BoundedTrace(unittest.TestCase):
    def test_long_control_keeps_tail_and_correlates_each_move(self):
        rows = []
        trace = TurnCalls(1, 1, rows.append)
        trace.commit(1)
        metric = Metrics(lambda *_: None)
        with trace_scope(trace):
            for _ in range(24):
                metric("play_decision", 1)
                with model_call("reasoning", "resolve"):
                    metric("first_delta_ms", 12)
                for _ in range(10):
                    metric("settle_frames", 2)
                for event in (
                    "dispatch_attempt",
                    "proposal_move",
                    "dispatch_sent",
                    "receipt_ok",
                    "receipt_posted",
                    "play_changed",
                ):
                    metric(event, 1)
            metric("play_release", 1)
        trace.finish("done")
        data = rows[0]["execution"]
        self.assertEqual(len(data["events"]), 192)
        self.assertEqual(data["events"][-1]["event"], "play_release")
        self.assertEqual(data["events"][0]["event"], "play_decision")
        self.assertGreater(data["omitted"], 0)
        self.assertEqual([s["decision_call"] for s in data["steps"]], list(range(1, 25)))
        self.assertTrue(all(s["sent_ms"] <= s["receipt_ms"] <= s["observed_ms"] for s in data["steps"]))
        self.assertEqual(rows[0]["calls"][-1]["first_delta_ms"], 12)

    def test_out_of_order_model_calls_preserve_bounded_head_and_tail(self):
        rows = []
        trace = TurnCalls(1, 1, rows.append)
        trace.commit(1)
        with trace_scope(trace), model_call("reasoning", "plan"):
            for _ in range(150):
                with model_call("decision", "select"):
                    pass
        trace.finish("done")
        self.assertEqual(rows[0]["omitted"], 23)
        self.assertEqual([c["id"] for c in rows[0]["calls"]], list(range(1, 33)) + list(range(56, 152)))

    def test_simultaneous_model_spans_do_not_share_first_delta(self):
        rows = []
        trace = TurnCalls(1, 1, rows.append)
        trace.commit(1)
        metric = Metrics(lambda *_: None)
        with trace_scope(trace), model_call("reasoning", "plan"):
            with model_call("reasoning", "resolve"):
                metric("first_delta_ms", 3)
            metric("first_delta_ms", 8)
        trace.finish("done")
        self.assertEqual([c["first_delta_ms"] for c in rows[0]["calls"]], [8, 3])


class TrialDiagnostics(unittest.IsolatedAsyncioTestCase):
    async def test_setup_timeout_cannot_hide_skipped_work(self):
        from benchmark.common_tasks.runner import trial

        for phase in ("reset", "snapshot"):
            fixture = SimpleNamespace(reset=AsyncMock(), snapshot=AsyncMock())
            getattr(fixture, phase).side_effect = TimeoutError("private host detail")
            with patch("benchmark.common_tasks.runner.Fixture", return_value=fixture):
                row = await trial(None, SimpleNamespace(name="example", tags=(), steps=[1, 2]))
            self.assertFalse(row["passed"])
            self.assertEqual(row["skipped"], 2)
            self.assertEqual(row["blocked_phase"], phase)
            self.assertIn(phase, row["setup_ms"])
            self.assertNotIn("private host detail", str(row))


class GoalEvidence(unittest.IsolatedAsyncioTestCase):
    async def test_only_an_exact_inverse_can_supply_prior_view_evidence(self):
        from doppio.core.live.outcomes import TurnGoal
        from doppio.domain.context import ObservedChange

        first = Frame(
            1, "front", "canvas", "prior pixels", time.monotonic(), document="doc", surface_seq=1
        )
        second = replace(first, image="changed pixels", seq=2)
        third = replace(first, seq=3)
        change = ObservedChange.between(first, second, "drag")
        self.assertNotIn(first.image, repr(change))
        self.assertTrue(change.reversed_by(second, third))
        self.assertIsNone(ObservedChange.between(first, replace(second, document="new"), "drag"))
        self.assertFalse(replace(change, expires=0).reversed_by(second, third))
        for bad in [
            replace(third, foreground=False),
            replace(third, surface_seq=3),
            replace(third, document="new"),
            replace(third, image="other"),
        ]:
            self.assertFalse(change.reversed_by(second, bad))
        self.assertFalse(change.reversed_by(replace(second, image="changed again"), third))
        models = SimpleNamespace(ask=AsyncMock(return_value={"completion": "inspect", "safe": "allow"}))
        work = SimpleNamespace(models=models, desktop=SimpleNamespace(metric=Mock()))
        goal = TurnGoal(
            scope="outcome", origin=second, previous_change=change, attempted=[dict(op="press")]
        )
        verdict = await goal._compare(work, {"current_request": "reverse"}, "pair", current=third)
        self.assertEqual(verdict["completion"], "inspect")
        evidence = models.ask.await_args.args[0]
        self.assertEqual(evidence["returned_to_view_before"], "drag")
        self.assertNotIn(first.image, str(evidence))
        self.assertNotIn("doc", str(evidence))
        await goal._compare(
            work, {"current_request": "reverse"}, "pair", current=replace(third, image="unrelated")
        )
        self.assertNotIn("returned_to_view_before", models.ask.await_args.args[0])

    async def test_restored_region_survives_unrelated_paint_but_never_a_partial_reversal(self):
        import base64
        import io

        from PIL import Image, ImageDraw

        from doppio.core.live.outcomes import TurnGoal, observe_change

        def image(x, mark=False):
            view = Image.new("RGB", (450, 300), "white")
            draw = ImageDraw.Draw(view)
            draw.rectangle((x, 40, x + 50, 90), fill="green")
            if mark:
                draw.rectangle((25, 250, 65, 260), fill="blue")
            buf = io.BytesIO()
            view.save(buf, "PNG")
            return base64.b64encode(buf.getvalue()).decode("ascii")

        first = Frame(1, "front", "app", image(30), time.monotonic(), document="doc", surface_seq=1)
        second = replace(first, seq=2, image=image(275))
        previous = await observe_change(first, second, "drag")
        models = SimpleNamespace(ask=AsyncMock(return_value={"completion": "inspect", "safe": "allow"}))
        work = SimpleNamespace(models=models, desktop=SimpleNamespace(metric=Mock()))
        goal = TurnGoal(
            scope="outcome", origin=second, previous_change=previous, attempted=[dict(op="press")]
        )
        for x, doc, expect in [(30, "doc", True), (31, "doc", False), (30, "new", False)]:
            current = replace(second, seq=3, document=doc, image=image(x, True))
            await goal._compare(work, {"current_request": "reverse"}, "paired", current=current)
            evidence = models.ask.await_args.args[0]
            self.assertEqual("prior_region_restored" in evidence, expect)
            self.assertNotIn("returned_to_view_before", evidence)

    async def test_only_current_reference_can_define_completion(self):
        from doppio.core.live.outcomes import TurnGoal

        models = SimpleNamespace(ask=AsyncMock(return_value={"completion": "complete", "safe": "allow"}))
        work = SimpleNamespace(models=models, desktop=SimpleNamespace(metric=Mock()))
        goal = TurnGoal(scope="outcome", attempted=[dict(op="press", id="a" * 16)])
        await goal._compare(
            work,
            dict(
                current_request="revise", visual_reference="current", prior_visual_reference="obsolete"
            ),
            "paired",
        )
        evidence = models.ask.await_args.args[0]
        self.assertEqual(evidence["visual_reference"], "current")
        self.assertNotIn("obsolete", str(evidence))
        self.assertNotIn("a" * 16, str(evidence))

    async def test_undeclared_tail_cannot_cross_control_ambiguity(self):
        from doppio.core.live.outcomes import TurnGoal

        goal = TurnGoal(scope="outcome", surface=Frame(1, "w", "app", "a", time.monotonic()))
        goal.consumed_labels.add("Apply")
        state = {"controls": [dict(role="AXButton", id="e" * 16, label="Apply")]}
        goal.constrain(state, {"press"})
        self.assertFalse(state["controls"])


class ViewportEvidence(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        from doppio.core.workflows.visual_links import reveal_target

        self.reveal = reveal_target
        self.frame = Frame(
            1, "front", "com.google.Chrome", "initial", time.monotonic(), document="doc", surface_seq=1
        )
        self.desktop = SimpleNamespace(
            frame=self.frame,
            visible_controls=AsyncMock(),
            controls=[],
            dispatch=AsyncMock(),
            settle=AsyncMock(),
            service="other",
            viewport={"below": True},
            metric=Mock(),
        )
        self.ask = AsyncMock()
        self.work = SimpleNamespace(
            desktop=self.desktop,
            models=SimpleNamespace(ask=self.ask),
            ui=SimpleNamespace(check_current=Mock()),
        )

    async def test_same_pixels_on_a_replaced_document_cannot_authorize_scroll(self):
        from doppio.domain.decisions import ExecutionBlocked

        async def replaced(*args):
            self.desktop.frame = replace(self.frame, seq=2, document="new")
            return dict(locate="center", coverage="center", scope="single")

        self.ask.side_effect = replaced
        with self.assertRaises(ExecutionBlocked):
            await self.reveal(self.work, "find a link")
        self.desktop.dispatch.assert_not_awaited()

    async def test_scrolling_region_is_evidence_and_never_a_cached_command(self):
        async def changed(*args, **kwargs):
            self.desktop.frame = replace(self.frame, seq=2, image="next")
            return self.desktop.frame

        self.desktop.settle.side_effect = changed
        self.ask.side_effect = [
            dict(locate="left", coverage="left", scope="single"),
            dict(locate="stop", coverage="unknown", scope="single"),
        ]
        self.assertIsNone(await self.reveal(self.work, "locate an entry"))
        self.assertEqual(self.ask.await_args.args[0].get("previous_scroll_region"), "left")
        self.desktop.dispatch.assert_awaited_once()


class DecisionLifetime(unittest.IsolatedAsyncioTestCase):
    def test_a_different_tab_cannot_inherit_a_delegation(self):
        from doppio.core.workflows.delegation import live_board
        from doppio.domain.decisions import Rejected

        frame = Frame(1, "front", "com.google.Chrome", "initial", time.monotonic(), document="doc")
        desktop = SimpleNamespace(
            frame=replace(frame, seq=2, document="different"), editor=False, service="other", controls=[]
        )
        with self.assertRaises(Rejected):
            live_board(SimpleNamespace(desktop=desktop, ui=SimpleNamespace(check_current=Mock())), frame)

    async def test_refresh_cancels_outstanding_choice_even_when_pixels_return(self):
        from doppio.core.workflows.delegation import observed_choice

        changed = asyncio.Event()
        cancelled = asyncio.Event()
        frame = Frame(1, "w", "app", "initial", time.monotonic())
        desktop = SimpleNamespace(frame=frame, invalidated=changed, image_revision=1, metric=Mock())

        async def decision():
            try:
                desktop.image_revision = 3
                changed.set()
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        result = await asyncio.wait_for(
            observed_choice(desktop, frame, decision, quiet=0, budget=2), 0.35
        )
        self.assertIsNone(result)
        self.assertTrue(cancelled.is_set())

    async def test_heartbeat_during_inference_does_not_cancel_a_decision(self):
        from doppio.core.workflows.delegation import observed_choice

        frame = Frame(1, "w", "app", "initial", time.monotonic())
        desktop = SimpleNamespace(
            frame=frame, invalidated=asyncio.Event(), image_revision=1, metric=Mock()
        )

        async def decision():
            desktop.frame = replace(frame, seq=2)
            desktop.invalidated.set()
            await asyncio.sleep(0)
            return {"move": "right"}

        self.assertEqual(
            await observed_choice(desktop, frame, decision, quiet=0, budget=0.5), {"move": "right"}
        )

    async def test_expired_prediction_cannot_release_input(self):
        from doppio.core.workflows.delegation import observed_choice

        frame = Frame(1, "w", "app", "a", time.monotonic())
        desktop = SimpleNamespace(
            frame=frame, invalidated=asyncio.Event(), image_revision=1, metric=Mock()
        )
        self.assertIsNone(
            await observed_choice(desktop, frame, asyncio.Event().wait, quiet=0, budget=0.01)
        )


class FeedbackPolicy(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.models = LiveModels(config())
        self.models.config.decision.images = True
        self.models._decision = SimpleNamespace(ask=AsyncMock())
        self.models._reasoning = SimpleNamespace(resolve=AsyncMock(return_value={"move": "left"}))
        self.choose = self.models.move_controller()
        self.options = {
            "move": question("choose", dict(left="left", right="right", blocked="stop", complete="end"))
        }

    async def test_competing_choices_can_have_one_confident_effect(self):
        self.models._decision.ask.side_effect = Abstained({"ready": "yes", "can_right": "yes"})
        self.assertEqual(await self.choose({}, self.options, "view"), {"move": "right"})
        self.models._reasoning.resolve.assert_not_called()

    async def test_no_gesture_from_an_unreadable_view_or_excluded_candidate(self):
        self.models._decision.ask.side_effect = Abstained({"ready": "no", "can_left": "yes"})
        self.assertEqual((await self.choose({}, self.options, "blur"))["move"], "blocked")
        self.models._decision.ask.side_effect = Abstained({"ready": "yes", "can_up": "yes"})
        self.assertEqual((await self.choose({}, self.options, "other"))["move"], "left")
        self.models._reasoning.resolve.assert_awaited_once()

    async def test_reprobe_after_bounded_misses_without_reusing_predictions(self):
        self.models._decision.ask.side_effect = [
            Abstained({}),
            Abstained({}),
            {"ready": "yes", "can_right": "yes"},
        ]
        results = [await self.choose({}, self.options, str(i)) for i in range(5)]
        self.assertEqual(results[-1], {"move": "right"})
        self.assertEqual(self.models._decision.ask.await_count, 3)
        self.assertEqual(self.models._reasoning.resolve.await_count, 4)

    async def test_cancelled_slow_decision_does_not_switch_to_reasoning(self):
        self.models._decision.ask.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await self.choose({}, self.options, "old")
        self.models._reasoning.resolve.assert_not_called()


class DeferredControls(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.frame = Frame(1, "w", "app", "first", time.monotonic(), surface_seq=1, document="d")
        self.next = replace(self.frame, seq=2, image="second")
        self.controls = [dict(id="b" * 16, role="AXButton", label="Continue")]
        self.state = dict(
            continuous=True,
            application_lookup=True,
            controls=self.controls,
            current_request="set Alpha",
            available_ops=["press", "fill"],
        )
        self.models = SimpleNamespace(
            supports_streaming=True, prepare_step=AsyncMock(), stream_plans=self.produce
        )
        self.desktop = SimpleNamespace(frame=self.next, controls=self.controls, metric=Mock())
        self.work = SimpleNamespace(
            models=self.models,
            desktop=self.desktop,
            ui=SimpleNamespace(check_current=Mock()),
            settings=SimpleNamespace(effort="low"),
        )
        self.stream = await self.enterAsyncContext(aclosing(StepStream(self.work)))
        self.stream.lookup = self.stream.reply = True
        self.tail = {"op": "control", "label": "Continue"}

    async def produce(self, state, image, emit, **kwargs):
        d = PlanDecoder(state, emit, 7)
        initial = plan("press", id="a" * 16)
        initial.more = True
        d.feed(json.dumps(dict(reply=True, steps=[initial.model_dump(), self.tail])))
        d.finish()

    async def test_lookup_review_overlaps_but_truncated_tail_prevents_input(self):
        reviewed, release = asyncio.Event(), asyncio.Event()

        async def produce(state, image, emit, **kwargs):
            decoder = PlanDecoder(state, emit, 8)
            first = plan("press", id="b" * 16)
            first.more = True
            decoder.feed('{"reply":true,"steps":[' + first.model_dump_json() + ",")
            await release.wait()
            decoder.finish()

        async def select(candidate, *_):
            reviewed.set()
            return candidate.alternatives[0]

        self.models.stream_plans = produce
        self.models.select = select
        first = await asyncio.wait_for(self.stream.start(self.state, "first", "mac"), 0.3)
        task = asyncio.create_task(self.stream.review(first, self.state, "first"))
        await asyncio.wait_for(reviewed.wait(), 0.3)
        self.assertFalse(task.done())
        with self.assertRaises(InvalidPlan):
            self.stream.check(first)
        release.set()
        with self.assertRaises(InvalidPlan) as failed:
            await task
        self.assertFalse(self.stream.acknowledged)
        self.assertTrue(self.stream.failed_before_input(first, failed.exception))
        self.assertFalse(self.stream.failed_before_input(first, InvalidPlan("rejected by review")))
        self.stream.received(first)
        self.assertFalse(self.stream.failed_before_input(first, failed.exception))

    async def arm(self):
        first = await self.stream.start(self.state, "first", "mac")
        first._routine = first.alternatives[0]
        self.stream.received(first)
        self.stream.advance(first, self.frame, self.next)

    async def test_incomplete_scan_cannot_supply_a_unique_control(self):
        self.next = replace(self.next, controls_incomplete=True)
        self.desktop.frame = self.next
        await self.arm()
        self.assertIsNone(await self.stream.resume(self.state, self.next))

    async def test_named_action_binds_only_to_the_destination(self):
        await self.arm()
        pending = await self.stream.resume(self.state, self.next)
        self.assertEqual(pending.alternatives[0].id, "b" * 16)
        self.assertIsNone(pending._routine)
        self.assertTrue(pending.more)
        self.assertTrue(self.stream.reply)

    async def test_ambiguous_modal_or_changed_identity_drops_tail(self):
        for extra in (
            dict(id="c" * 16, role="AXButton", label="Continue"),
            dict(id="c" * 16, role="AXButton", label="Other", modal=True),
        ):
            await self.arm()
            self.controls.append(extra)
            self.assertIsNone(await self.stream.resume(self.state, self.next))
            self.controls.pop()

    async def test_field_value_is_literal_and_bound_to_fresh_empty_control(self):
        self.controls[0].update(role="AXEmptyField", label="Name")
        for value, ok in (("Alpha", True), ("Guess", False)):
            self.tail = dict(op="field", label="Name", text=value)
            await self.arm()
            candidate = await self.stream.resume(self.state, self.next)
            if ok:
                self.assertEqual(candidate.alternatives[0].fields[0].text, value)
                self.assertIsNone(candidate._routine)
            else:
                self.assertIsNone(candidate)

    def test_deferred_effect_cannot_import_authority_or_coordinates(self):
        for key in ("x", "id", "approved", "url"):
            d = PlanDecoder(self.state, lambda _row: None, 1)
            first = plan("press", id="a" * 16)
            first.more = True
            with self.assertRaises(InvalidPlan):
                d.feed(
                    json.dumps(dict(reply=True, steps=[first.model_dump(), self.tail | {key: "a" * 16}]))
                )
                d.finish()
