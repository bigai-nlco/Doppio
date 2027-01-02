"""Model framing, cancellation and observation scope without desktop or network access."""

import asyncio
import json
import unittest
from contextlib import aclosing
from dataclasses import replace
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from doppio.core.workflows.sequence import StepStream
from doppio.domain.context import Conversation, Frame
from doppio.domain.decisions import ExecutionBlocked, InvalidPlan, Rejected, question
from doppio.providers.live import LiveModels as DesktopModels
from doppio.providers.live_prompts import instructions, stream_instructions
from doppio.providers.sequence import PlanDecoder
from tests.test_backend import config, plan


class StreamFormat(unittest.TestCase):
    def setUp(self):
        self.rows = []
        self.decoder = PlanDecoder({}, self.rows.append, 12)

    def test_validation_classifies_ids_and_unknown_keys_without_echo(self):
        for action, category in (
            ({"op": "press", "id": "private"}, "control_id"),
            ({"op": "done", "private": True}, "extra"),
            ({"op": "private"}, "operation"),
        ):
            decoder = PlanDecoder({}, self.rows.append, 2)
            with self.assertRaises(InvalidPlan):
                decoder.feed(json.dumps({"reply": True, "steps": [{"alternatives": [action]}]}))
                decoder.finish()
            self.assertEqual(decoder.issue, category)
        self.assertFalse(self.rows)

    def test_lookup_retains_scope_and_single_plan_on_format_repair(self):
        state = {"application_lookup": True, "available_ops": ["press", "done"]}
        original = instructions("mac", state)
        repair = instructions("mac", state | {"correct_plan_format": True})
        for prompt in (original, repair):
            self.assertIn("inside the service", prompt)
            self.assertIn("only once", prompt)
            self.assertIn("exact 16-character", prompt)
            self.assertNotIn('"steps"', prompt)
        self.assertIn('"steps"', stream_instructions({}))

    def test_irregular_deltas_require_a_delimiter_and_a_terminal_event(self):
        first = plan("search", query='a,"]} 中')
        for char in '{"reply": true, "steps": [ ' + first.model_dump_json() + " ":
            self.decoder.feed(char)
        self.assertEqual(self.rows, [])
        self.decoder.feed(",")
        self.assertEqual(self.rows[0].step, first)
        self.assertTrue(self.rows[0].follows)
        self.decoder.feed('{"op":"link","label":"next"},{"op":"read"}]}')
        self.assertEqual(len(self.rows), 2)
        self.decoder.finish()
        self.assertEqual([r.call for r in self.rows], [12] * 3)
        self.assertEqual([r.index for r in self.rows], [1, 2, 3])
        self.assertFalse(self.rows[-1].follows)

    def test_non_navigation_proposals_need_completion(self):
        first = plan("create_folder", target="desktop", name="Garden")
        self.decoder.feed(
            '{"reply":false,"steps":[' + first.model_dump_json() + ',{"op":"open_created"}]}'
        )
        self.assertFalse(self.rows)
        self.decoder.finish()
        self.assertEqual(len(self.rows), 2)

    def test_incomplete_scalar_or_extra_authority_never_reaches_consumer(self):
        for payload in [
            '{"reply":false,"steps":[{"alternatives":[{"op":"done"}]}',
            '{"reply":false,"steps":[{"alternatives":[{"op":"done"}]}],"ok":true}',
            '{"reply":false,"steps":[{"alternatives":[{"op":"done","op":"fail"}]}]}',
            '{"alternatives":[{"op":"done"}],"_routine":true}',
            '{"reply":false,"steps":[{"alternatives":[{"op":"send_visible"}]},',
            '{"reply":true,"steps":[{"alternatives":[{"op":"done"}]},',
            '{"reply":true,"steps":[' + " " * 65536,
        ]:
            decoder = PlanDecoder({}, self.rows.append, 1)
            with self.assertRaises(InvalidPlan):
                decoder.feed(payload)
                decoder.finish()
            self.assertFalse(self.rows)

    def test_tail_cannot_supply_a_stale_id_point_url_or_answer(self):
        for tail in (
            {"op": "press", "id": "a" * 16},
            {"op": "click", "x": 0.1, "y": 0.5},
            {"op": "link", "label": "test", "url": "https://example.org"},
            {"op": "read", "say": "made up"},
            {"op": "open_created"},
            {"op": "scroll_view", "lines": 90},
        ):
            rows = []
            decoder = PlanDecoder({}, rows.append, 1)
            with self.assertRaises(InvalidPlan):
                decoder.feed(
                    json.dumps({"reply": True, "steps": [plan("search", query="a").model_dump(), tail]})
                )
            self.assertEqual(len(rows), 1)
            self.assertEqual(rows[0].step.alternatives[0].op, "search")

    def test_references_are_scoped_and_are_not_new_evidence(self):
        state = Conversation()
        frame = Frame(3, "win", "app", "private pixels", 1, surface_seq=2)
        state.remember_reading(frame, "which one?", "value")
        state.creation = "garden"
        self.assertEqual(state.references(frame, reading=True)["references"]["previous_answer"], "value")
        self.assertNotIn("previous_answer", str(state.references(frame)))
        self.assertNotIn(frame.image, str(state.reading))
        for change in (
            dict(window="other"),
            dict(target="other"),
            dict(image="new"),
            dict(surface_seq=4),
            dict(foreground=False),
            dict(desktop_unavailable=True),
        ):
            self.assertFalse(state.references(replace(frame, **change), reading=True))
        state.suspend()
        self.assertEqual(state.references(frame), {})


class StreamLifecycle(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.frame = Frame(2, "win", "app", "a", 1, surface_seq=1)
        self.destination = replace(self.frame, seq=3, image="b")
        self.closed = asyncio.Event()
        self.release = asyncio.Event()
        self.work = SimpleNamespace(
            models=SimpleNamespace(
                supports_streaming=True, stream_plans=self.produce, prepare_step=AsyncMock()
            ),
            desktop=SimpleNamespace(metric=Mock(), frame=self.destination, controls=[]),
            ui=SimpleNamespace(check_current=Mock()),
            settings=SimpleNamespace(effort="low"),
        )
        self.stream = await self.enterAsyncContext(aclosing(StepStream(self.work)))
        self.first = await self.stream.start(dict(continuous=True), "a", "mac")

    async def produce(self, state, image, emit, **kw):
        d = PlanDecoder({}, emit, 4)
        try:
            d.feed('{"reply":true,"steps":[' + plan("search", query="book").model_dump_json() + ",")
            await self.release.wait()
            d.feed('{"op":"read"}]}')
            d.finish()
        finally:
            self.closed.set()

    async def test_revocation_cancels_the_open_response(self):
        self.assertFalse(self.closed.is_set())
        await self.stream.aclose()
        self.assertTrue(self.closed.is_set())
        self.assertIsNone(self.stream.producer)
        self.assertTrue(self.stream.queue.empty())

    async def test_dynamic_lookup_keeps_reply_and_reobserves_between_steps(self):
        self.stream.lookup = self.stream.reply = True
        self.work.models.reason = AsyncMock(return_value=plan("press", id="a" * 16))
        state = {"continuous": True, "application_lookup": True}
        step = await self.stream.start(state, "b", "mac")
        self.assertTrue(self.closed.is_set())
        self.assertTrue(self.stream.reply)
        self.assertFalse(self.stream.has_next(step))
        self.work.models.reason.assert_awaited_once_with(state, "b", mode="mac", effort="low")

    async def test_lookup_cannot_read_a_landing_page_as_a_completed_query(self):
        self.first._routine = self.first.alternatives[0]
        self.stream.lookup = True
        self.stream.received(self.first)
        self.stream.advance(self.first, self.frame, self.destination)
        self.release.set()
        self.assertIsNone(await self.stream.resume({"available_ops": ["done"]}, self.destination))
        self.assertTrue(self.stream.lookup)
        self.assertTrue(self.stream.reply)
        self.assertIsNone(self.stream.producer)
        self.work.desktop.metric.assert_any_call("stream_reobserve", 4)

    async def test_no_receipt_or_approval_can_never_arm_a_tail(self):
        self.assertIsNone(await self.stream.resume({}, self.destination))
        self.first._routine = self.first.alternatives[0]
        with self.assertRaises(ExecutionBlocked):
            self.stream.advance(self.first, self.frame, self.destination)
        self.first._approval = "admin"
        self.stream.advance(self.first, self.frame, self.destination)
        self.assertIsNone(await self.stream.resume({}, self.destination))

    async def test_background_or_replaced_destination_stops_before_read(self):
        self.first._routine = self.first.alternatives[0]
        self.stream.received(self.first)
        self.stream.advance(self.first, self.frame, self.destination)
        self.release.set()
        with self.assertRaises(ExecutionBlocked):
            await self.stream.resume({}, replace(self.destination, surface_seq=4, seq=5))

    async def test_unchanged_destination_cannot_advance(self):
        self.first._routine = self.first.alternatives[0]
        self.stream.received(self.first)
        with self.assertRaises(ExecutionBlocked):
            self.stream.advance(self.first, self.frame, replace(self.frame, seq=3))

    async def navigation_tail(self):
        async def propose(state, image, emit, **kw):
            decoder = PlanDecoder({}, emit, 8)
            decoder.feed(
                '{"reply":false,"steps":['
                + plan("search", query="gallery").model_dump_json()
                + ',{"op":"link","label":"Gallery"}]}'
            )
            decoder.finish()

        self.work.models.stream_plans = propose
        first = await self.stream.start({"continuous": True}, "", "mac")
        first._routine = first.alternatives[0]
        self.stream.received(first)
        desktop = Frame(1, "desktop", "doppio.desktop", "", 0, desktop=True)
        page = replace(
            self.destination, app="com.google.Chrome", target="b" * 16, document="a" * 16, surface_seq=3
        )
        self.stream.advance(first, desktop, page, landing=True)
        return page

    async def test_same_document_repaint_rebinds_semantic_tail_without_repeating_search(self):
        page = await self.navigation_tail()
        current = replace(page, seq=4, image="changed", scan_start=4)
        self.work.desktop.frame = current
        controls = [dict(id="c" * 16, label="Gallery", role="AXSearchResult")]
        self.work.desktop.controls = controls
        step = await self.stream.resume(dict(available_ops=["press"], controls=controls), current)
        self.assertEqual(step.alternatives[0].id, controls[0]["id"])
        self.assertIsNone(step._routine)
        self.stream.received(step)
        self.assertIsNone(await self.stream.resume({}, current))
        calls = [c.args for c in self.work.desktop.metric.call_args_list]
        self.assertEqual(calls.count(("stream_receipt", 8)), 2)
        self.assertIn(("stream_rebound", 8), calls)

    async def test_deferred_host_prefixed_title_rebinds_without_another_model(self):
        page = await self.navigation_tail()
        self.assertTrue(self.stream.single_link)
        self.work.desktop.frame = page
        controls = [dict(id="d" * 16, role="AXSearchResult", label="gallery.example · Gallery")]
        self.work.desktop.controls = controls
        self.work.models.ask = AsyncMock()
        queued = await self.stream.resume(dict(available_ops=["press"], controls=controls), page)
        self.assertEqual(queued.alternatives[0].id, controls[0]["id"])
        self.assertIsNone(queued._routine)
        self.work.models.ask.assert_not_awaited()

    async def test_identical_pixels_cannot_restore_a_replaced_document(self):
        page = await self.navigation_tail()
        current = replace(page, seq=4, document="f" * 16, scan_start=4)
        self.work.desktop.frame = current
        with self.assertRaises(ExecutionBlocked):
            await self.stream.resume(dict(available_ops=["press"]), current)

    async def test_only_proven_global_search_landing_can_cross_a_surface(self):
        self.first._routine = self.first.alternatives[0]
        desk = Frame(
            1, "desktop-workspace", "doppio.desktop", "", 0, desktop=True, desktop_unavailable=True
        )
        page = replace(self.destination, app="com.google.Chrome", target="x" * 16, surface_seq=3)
        self.stream.received(self.first)
        with self.assertRaises(ExecutionBlocked):
            self.stream.advance(self.first, desk, page)
        for wrong in (
            replace(page, foreground=False),
            replace(page, app="other"),
            replace(page, image=""),
            replace(page, seq=1),
        ):
            self.stream.received(self.first)
            with self.assertRaises(ExecutionBlocked):
                self.stream.advance(self.first, desk, wrong, landing=True)
        self.stream.received(self.first)
        self.stream.advance(self.first, desk, page, landing=True)
        self.assertIs(self.stream.destination, page)


class Continuity(unittest.TestCase):
    def test_repaint_preserves_subject_but_never_the_old_answer_or_authority(self):
        state = Conversation()
        f = Frame(1, "win", "app", "pixel-a", 1, target="x" * 16, surface_seq=1)
        state.remember_reading(f, "left card", "old value")
        state.remember_step(f, "look at the card", "scroll")
        next_frame = replace(f, image="pixel-b", seq=2)
        hints = state.task_context(next_frame)
        self.assertIn("left card", str(hints))
        self.assertNotIn("old value", str(hints))
        self.assertNotIn(f.target, str(hints))
        self.assertNotIn(f.image, str(hints))
        self.assertFalse(state.references(next_frame, reading=True))
        for change in (dict(target="y" * 16), dict(foreground=False), dict(surface_seq=2)):
            self.assertFalse(state.task_context(replace(next_frame, **change)))
        state.suspend()
        self.assertFalse(state.task_context(next_frame))


class RoutingIntegrity(unittest.IsolatedAsyncioTestCase):
    async def test_invalid_window_value_can_be_renominated_but_never_a_safety_vote(self):
        for key in ("window", "safe"):
            gateway = DesktopModels(config(), Mock())
            gateway._decision = AsyncMock()
            gateway._decision.ask.return_value = {}
            gateway._reasoning = AsyncMock()
            gateway._reasoning.resolve.side_effect = [{key: "bad"}, {key: "left"}]
            questions = {key: question("Which?", dict(left="Left", right="Right"))}
            if key == "window":
                result = await gateway.ask({}, questions)
                self.assertEqual(result, {"window": "left"})
            else:
                with self.assertRaises(Rejected):
                    await gateway.ask({}, questions)
                self.assertEqual(gateway._reasoning.resolve.await_count, 1)

    async def test_window_pair_renomination_cannot_reverse_or_replace_a_valid_choice(self):
        questions = {
            key: question("Choose the requested role", {"w0": "left", "w1": "right", "none": "unknown"})
            for key in ("source_window", "work_window")
        }
        for other in ("w0", "w1"):
            gateway = DesktopModels(config(), Mock())
            gateway._decision = AsyncMock()
            gateway._decision.ask.return_value = {}
            gateway._reasoning = AsyncMock()
            gateway._reasoning.resolve.side_effect = [
                dict(source_window="w0", work_window="bad"),
                dict(source_window=other, work_window="w1"),
            ]
            if other == "w0":
                self.assertEqual(
                    await gateway.ask({}, questions), dict(source_window="w0", work_window="w1")
                )
            else:
                with self.assertRaises(Rejected):
                    await gateway.ask({}, questions)
            self.assertEqual(gateway._reasoning.resolve.await_count, 2)

    async def test_conflicting_shape_correction_rejected(self):
        gateway = DesktopModels(config(), Mock())
        gateway._decision = AsyncMock()
        gateway._decision.ask.return_value = {}
        gateway._reasoning = AsyncMock()
        gateway._reasoning.resolve.side_effect = [dict(window="left", extra=True), dict(window="right")]
        with self.assertRaises(Rejected):
            await gateway.ask({}, {"window": question("Which?", dict(left="Left", right="Right"))})
        self.assertEqual(gateway._reasoning.resolve.await_count, 2)

    async def test_admitted_instruction_and_keep_need_joint_resolution(self):
        gateway = DesktopModels(config(), Mock())
        gateway._decision = AsyncMock()
        gateway._decision.ask.return_value = dict(intent="command", task_effect="keep")
        gateway._reasoning = AsyncMock()
        gateway._reasoning.resolve.return_value = dict(task_effect="queue")
        vote = await gateway.ask(
            {"utterance": "test"},
            {
                "intent": question("Action?", dict(command="Action", ignore="Ignore")),
                "task_effect": question("Effect?", dict(keep="Keep", queue="Queue")),
            },
        )
        self.assertEqual(vote, dict(intent="command", task_effect="queue"))
        self.assertEqual(set(gateway._reasoning.resolve.await_args.args[1]), {"task_effect"})

    async def test_partial_task_vote_preserves_its_dependencies(self):
        questions = {
            "intent": question("Action?", dict(command="Action", ignore="Ignore")),
            "task_effect": question("Effect?", dict(keep="Keep", queue="Queue")),
            "window": question("Which?", dict(front="Front", other="Other")),
        }
        for partial in (dict(task_effect="keep"), dict(intent="command")):
            with self.subTest(partial=partial):
                gateway = DesktopModels(config(), Mock())
                gateway._decision = AsyncMock()
                gateway._decision.ask.return_value = partial.copy()
                gateway._reasoning = AsyncMock()
                answer = dict(task_effect="queue", window="other")
                if "intent" not in partial:
                    answer["intent"] = "command"
                gateway._reasoning.resolve.return_value = answer
                vote = await gateway.ask({"utterance": "test"}, questions)
                evidence, pending = gateway._reasoning.resolve.await_args.args[:2]
                self.assertEqual(evidence.get("resolved_intent"), partial.get("intent"))
                self.assertEqual(pending.keys(), answer.keys())
                self.assertIn("keep", pending["task_effect"]["criteria"])
                self.assertEqual(vote, dict(intent="command", task_effect="queue", window="other"))
