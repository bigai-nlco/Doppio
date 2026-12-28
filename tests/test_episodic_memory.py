"""Synthetic model, task and foreground fixtures. Nothing reaches a live provider."""

import asyncio
import base64
import io
import json
import time
import unittest
from copy import deepcopy
from dataclasses import replace
from unittest.mock import AsyncMock, MagicMock, Mock, patch

from PIL import Image
from pydantic import ValidationError

from doppio.config import Reasoner
from doppio.core.memory import RecallContext, reply_context
from doppio.core.selection import review_reply
from doppio.core.workflows.visual_memory import VisualWindow
from doppio.domain.actions import Plan, RecallPlan
from doppio.domain.context import Conversation, Frame
from doppio.domain.decisions import InvalidPlan, PolicyDenied, ProviderUnavailable, Uncertain
from doppio.domain.memory import RecallQuery, Timeline
from doppio.domain.tasks import TaskBook
from doppio.providers.desktop import DesktopModels
from doppio.providers.responses import Responses
from doppio.runtime import Session
from doppio.services.tasks.manager import TaskManager
from tests.test_backend import config


def paint(color):
    buf = io.BytesIO()
    Image.new("RGB", (640, 360), color).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


def recall(**query):
    return RecallPlan(alternatives=[{"op": "done"}], recall=query)


def answer(text="answer"):
    return Plan(alternatives=[{"op": "done"}], say=text, memory="generated")


class TimelineTests(unittest.TestCase):
    def test_limits_age_source_id_and_order(self):
        timeline = Timeline()
        for i in range(100):
            timeline.record(None, "reply", str(i))
        timeline.record(None, "reply", "  ")
        self.assertEqual(len(timeline.events), 96)
        ctx = RecallContext.capture(timeline, None)
        self.assertEqual(
            [r["text"] for r in ctx.search(RecallQuery(earliest=True))], ["4", "5", "6", "7"]
        )
        self.assertEqual(ctx.search(RecallQuery(event=100))[0]["source"], "assistant")
        with patch("doppio.core.memory.time.monotonic", return_value=time.monotonic() + 5):
            self.assertFalse(ctx.search(RecallQuery(since_seconds=3)))
        timeline.record(None, "reply", "a" * 500)
        for _ in range(4):
            timeline.record(None, "request", "b" * 900)
        ctx = RecallContext.capture(timeline, None)
        result = ctx.search(RecallQuery(keyword="B"))
        self.assertEqual(sum(len(r["text"]) for r in result), 1600)
        self.assertTrue(all(r["truncated"] for r in result))
        self.assertEqual(len(ctx.initial(None)["recent_replies"][-1]["text"]), 240)
        self.assertNotIn("aaaa", repr(timeline.events))

    def test_eviction_is_specific_to_speaker_view_and_version(self):
        book = TaskBook()
        task = book.begin("first task", None)
        log = book.timeline
        log.record(None, "request", "old view", view=(1,))
        log.record(None, "reply", "original")
        for _ in range(94):
            log.record(None, "request", "later")
        preview = deepcopy(book)
        preview.timeline.record(None, "reply", "latest")
        self.assertFalse(RecallContext.capture(log, None, view=(1,)).missing_starts)
        self.assertEqual(
            RecallContext.capture(preview.timeline, None, view=(1,)).missing_starts,
            {(0, "request")},
        )
        self.assertFalse(RecallContext.capture(preview.timeline, None, view=(2,)).missing_starts)
        self.assertEqual(RecallContext.capture(log, task).missing_starts, {(1, "request")})
        book.amend(task, "second version")
        self.assertNotIn("missing_history_start", RecallContext.capture(log, task).initial(None))
        book.cancel(task, Conversation())
        self.assertFalse(RecallContext.capture(log, task).missing_starts)
        log.record(None, "request", "more")
        self.assertEqual(RecallContext.capture(log, None).missing_starts, {(0, "reply")})
        book.clear()
        self.assertFalse(RecallContext.capture(log, None).missing_starts)

    def test_revision_task_preview_and_cancel(self):
        book = TaskBook()
        state = Conversation()
        a = book.begin("original", None)
        preview = deepcopy(book)
        preview.amend(preview.current, "preview")
        book.amend(a, "更改日期")
        book.amend(a, constraint="keep totals")
        book.interrupt(state, 1, None, manual=True)
        b = book.insert(state, "unrelated", None)
        view = RecallContext.capture(book.timeline, a)
        self.assertEqual(view.search(RecallQuery())[0]["text"], "keep totals")
        self.assertEqual(view.search(RecallQuery(version=2))[0]["text"], "更改日期")
        self.assertEqual(view.search(RecallQuery(version=1))[0]["text"], "original")
        self.assertEqual([e.version for e in view.events[:3]], [1, 2, 3])
        self.assertEqual([e.kind for e in view.events[-2:]], ["takeover", "detached"])
        self.assertNotIn("unrelated", str(view.search(RecallQuery())))
        book.cancel(a, state)
        self.assertTrue(all(e.task == b.id for e in book.timeline.events))
        book.clear()
        self.assertFalse(book.timeline.events)

    def test_receipts_do_not_replay_arguments_or_invent_success(self):
        manager = TaskManager(Mock())
        item = manager.book.begin("draft", None)
        manager.record_proposal("private-token", {"op": "type", "text": "private-value"}, False)
        manager.record_receipt("late", True)
        manager.record_observation()
        journal = manager.book.timeline
        self.assertEqual(journal.events[-1].kind, "proposed")
        manager.record_receipt("private-token", True)
        manager.record_observation()
        manager.record_observation()
        manager.record_proposal("two", {"op": "click", "x": 0.5, "y": 0.1}, False)
        manager.record_receipt("two", False)
        view = RecallContext.capture(journal, item)
        result = view.search(RecallQuery())
        self.assertEqual([e["kind"] for e in result], ["request", "observed", "unconfirmed"])
        self.assertEqual([e["operation"] for e in result[1:]], [1, 2])
        self.assertNotIn("private", str(result))
        self.assertNotIn("0.5", str(result))
        self.assertTrue(item.needs_review)
        manager.interrupt(Conversation(), 1, None, manual=False)
        manager.record_receipt("two", True)
        self.assertEqual(journal.events[-1].kind, "interrupted")

    def test_refused_preflight_never_inherits_an_earlier_receipt(self):
        manager = TaskManager(Mock())
        task = manager.book.begin("draft", None)
        for token in ("first", "accepted", "last"):
            manager.record_proposal(token, {"op": "click", "x": 0.5, "y": 0.1}, False)
            accepted = token == "accepted"
            manager.record_receipt(token, accepted, not_delivered=not accepted)
        manager.record_observation()
        self.assertEqual(len(task.progress), 1)
        events = manager.book.timeline.events
        self.assertEqual(
            [(e.operation, e.kind) for e in events if e.operation],
            [(1, "proposed"), (2, "proposed"), (2, "acknowledged"), (3, "proposed"), (2, "observed")],
        )

    def test_screen_scope_and_raw_action_isolation(self):
        timeline = Timeline()
        timeline.record(None, "reply", "screen-only", view=(1, 2))
        self.assertFalse(RecallContext.capture(timeline, None, view=(1, 3)).events)
        self.assertTrue(RecallContext.capture(timeline, None, view=(1, 2)).events)
        state = Conversation()
        state.remember(1, "typed", "other", task_id=2)
        state.history.append({"action": {"op": "type", "text": "private"}})
        view = reply_context(state, task_id=1)
        self.assertFalse(view.history or view.spans)
        self.assertTrue(state.history and state.spans)

    def test_private_guidance_and_dictated_material_are_absent(self):
        book = TaskBook()
        note = book.save_guidance("saved", None)
        book.amend(note, "private")
        book.timeline.record(note, "reply", "private")
        item = book.begin("narration", None, recallable=False)
        book.timeline.record(item, "reply", "narration")
        self.assertFalse(book.timeline.events)

    def test_query_cannot_choose_scope_or_combine_with_an_effect(self):
        for query in (
            {"task": 2},
            {"since_seconds": 0},
            {"event": -1},
            {"keyword": "x" * 81},
            {"visual": 1},
        ):
            with self.assertRaises(ValidationError):
                recall(**query)
        for changes in (
            {"say": "premature"},
            {"memory": "unreviewed"},
            {"more": True},
            {"alternatives": [{"op": "click", "x": 0.1, "y": 0.2}]},
        ):
            with self.assertRaises(ValidationError):
                RecallPlan.model_validate({"alternatives": [{"op": "done"}], "recall": {}} | changes)


class RecallSessionTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.policy = DesktopModels(config(), Mock())
        self.policy.ask = AsyncMock(return_value={"intent": "reply_only"})
        self.policy._reasoning = AsyncMock()
        self.policy.reason = AsyncMock(return_value=answer())
        self.policy.select = AsyncMock(side_effect=lambda plan, *_: plan.alternatives[0])
        self.s = Session(self.policy, self.events.append)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True)
        self.send("frame", seq=1, window="one", app="editor", image="synthetic")
        self.log = self.s.tasks.timeline

    def send(self, event, **args):
        self.s.accept(dict(event=event, epoch=1, **args))

    async def run_turn(self, route="reply_only", text="question", error=False):
        self.events.clear()
        self.policy.ask.return_value = {"intent": route}
        self.policy._reasoning.interpret_turn.return_value = json.dumps(
            {"intents": [{"kind": "reply", "text": text}]}
        )
        self.send("say", text=text)
        async with asyncio.timeout(3):
            await asyncio.gather(self.s.jobs["work"], return_exceptions=True)
            await asyncio.sleep(0)
        self.assertFalse(any(e["event"] == "action" for e in self.events))
        self.assertEqual(any(e["event"] == "error" for e in self.events), error, self.events)

    async def test_ordinary_reply_no_extra_call_silent_failure_and_stop(self):
        await self.run_turn()
        self.policy.reason.assert_awaited_once()
        self.assertEqual([e.kind for e in self.log.events], ["request", "reply"])
        self.policy.reason.return_value = answer("")
        await self.run_turn()
        self.assertEqual(len(self.log.events), 2)
        self.policy.reason.return_value = Plan(alternatives=[{"op": "fail"}], say="failed")
        await self.run_turn()
        self.assertEqual(len(self.log.events), 2)
        self.s.accept(dict(event="control", epoch=2, mode="pause"))
        self.assertTrue(self.log.events)
        self.s.accept(dict(event="control", epoch=3, mode="stop"))
        self.assertFalse(self.log.events)

    async def test_long_conversation_routes_original_speaker_before_planning(self):
        other = self.s.tasks.create("Unrelated task", self.s.frame)
        other.status = "paused"
        self.log.record(other, "reply", "foreign")
        for i in range(9):
            self.log.record(None, "request", f"user {i}")
            self.log.record(None, "reply", f"assistant {i}")

        async def decide(state, questions, *args):
            if "history_focus" in questions:
                self.assertEqual(state, {"current_request": "opening suggestion?"})
                return {"history_focus": "first_reply"}
            return {"intent": "reply_only", "evidence_source": "text"}

        self.policy.ask.side_effect = decide
        await self.run_turn(text="opening suggestion?")
        self.policy.reason.assert_awaited_once()
        projected = self.policy.reason.await_args.args[0]
        self.assertEqual([e["text"] for e in projected["recalled_events"]], ["assistant 0"])
        self.assertNotIn("foreign", str(projected))
        self.assertNotIn("recent_replies", projected)
        self.assertNotIn("recall_available", projected)
        self.policy.select.assert_awaited_once()

    def test_topic_recall_can_reach_beyond_the_opening_records(self):
        for i in range(12):
            text = "Riverside depot reference" if i == 6 else f"background {i}"
            self.log.record(None, "request", text)
        ctx = RecallContext.capture(self.log, None)
        query = ctx.directed_query("early_details")
        records = ctx.search(query, topic="Which Riverside depot?")
        self.assertEqual([r["ordinal"] for r in records], [1, 2, 3, 7])
        self.assertEqual([r["ordinal"] for r in ctx.search(query)], [1, 2, 3, 4])

    async def test_first_position_requires_original_for_both_speakers(self):
        for n in range(1, 66):
            self.log.record(None, "request", f"request {n}")
            self.log.record(None, "reply", f"reply {n}")
            if n not in {48, 49, 65}:
                continue
            for kind in ("request", "reply"):
                ctx = RecallContext.capture(self.log, None)
                query = ctx.directed_query("first_" + kind)
                state, _ = await ctx.resolve(query, ctx.initial(None) | {"reply_only": True}, "", None)
                self.assertNotIn("recall_available", state)
                if n == 48:
                    self.assertEqual(state["recalled_events"][0]["text"], kind + " 1")
                else:
                    self.assertEqual(state["history_lookup"], "start_missing")
                    self.assertEqual(state["recalled_events"], [])
                    retained = ctx.search(RecallQuery(kinds=[kind], earliest=True))
                    self.assertTrue(retained[0]["start_missing"])
                    self.assertEqual(retained[0]["text"], f"{kind} {n - 47}")
                    self.assertEqual(
                        ctx.search(RecallQuery(kinds=[kind], position=1))[0]["text"], f"{kind} {n}"
                    )

    async def test_topic_evidence_precedes_long_opening_context(self):
        for i in range(12):
            text = "Riverside depot" if i == 5 else "a" * 800 if i < 2 else "other"
            self.log.record(None, "request", text)
        ctx = RecallContext.capture(self.log, None)
        state, _ = await ctx.resolve(
            ctx.directed_query("early_details"),
            ctx.initial(None) | {"reply_only": True, "current_request": "Which Riverside depot?"},
            "",
            None,
            directed=True,
        )
        events = state["recalled_events"]
        self.assertEqual(state["history_lookup"], "budget_limited")
        self.assertEqual([e["ordinal"] for e in events], [1, 3, 4, 6])
        self.assertEqual(events[-1]["text"], "Riverside depot")
        self.assertLessEqual(sum(len(e["text"]) for e in events), 1600)
        self.assertNotIn("recall_available", state)

    async def test_unavailable_optional_source_keeps_restricted_planning_and_review(self):
        for _ in range(7):
            self.log.record(None, "request", "earlier")

        async def decide(state, questions, *args):
            if "history_focus" in questions:
                raise failure
            return {"intent": "reply_only", "composition": "single"}

        self.policy.ask.side_effect = decide
        for failure in (TimeoutError(), ConnectionError(), ProviderUnavailable(), Uncertain()):
            self.policy.ask.reset_mock()
            self.policy.reason.reset_mock()
            self.policy.select.reset_mock()
            await self.run_turn()
            self.assertTrue(
                any("history_focus" in call.args[1] for call in self.policy.ask.await_args_list),
                type(failure).__name__,
            )
            self.policy.reason.assert_awaited_once()
            state = self.policy.reason.await_args.args[0]
            self.assertEqual(state["available_ops"], ["done", "fail"])
            self.assertEqual(state["recall_available"], ["text"])
            self.assertNotIn("recalled_events", state)
            self.policy.select.assert_awaited_once()
        failure = PolicyDenied("refused")
        self.policy.reason.reset_mock()
        self.policy.select.reset_mock()
        await self.run_turn(error=True)
        self.policy.reason.assert_not_awaited()
        self.policy.select.assert_not_awaited()

    def stream_history_focus(self, content):
        """Run the real escalation and Responses decoder for the optional vote only."""
        for _ in range(7):
            self.log.record(None, "request", "earlier")
        http = MagicMock()
        http.post.return_value.__aenter__.return_value = Mock(status=200, content=content)
        gateway = DesktopModels(config(), Mock())
        gateway._decision = AsyncMock()
        gateway._decision.ask.side_effect = Uncertain()
        endpoint = Reasoner(model="test", base_url="http://127.0.0.1")
        gateway._reasoning = Responses(http, endpoint, 2, Mock())

        async def decide(state, questions, *args):
            if "history_focus" in questions:
                return await gateway.ask(state, questions, *args)
            return {"intent": "reply_only", "composition": "single"}

        self.policy.ask.side_effect = decide
        return http.post

    async def test_failed_history_stream_discards_partial_vote_and_reviews_reply(self):
        async def content():
            for event in (
                {"type": "response.output_text.delta", "delta": '{"history_focus":"first_request"}'},
                {
                    "type": "response.failed",
                    "response": {"status": "failed", "error": {"code": "server_error"}},
                },
            ):
                yield b"data: " + json.dumps(event).encode() + b"\n"
                yield b"\n"

        post = self.stream_history_focus(content())
        await self.run_turn()
        post.assert_called_once()
        self.policy.reason.assert_awaited_once()
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["available_ops"], ["done", "fail"])
        self.assertEqual(state["recall_available"], ["text"])
        self.assertNotIn("recalled_events", state)
        self.policy.select.assert_awaited_once()
        self.assertEqual([e["event"] for e in self.events if e["event"] == "reply"], ["reply"])

    async def test_refused_history_stream_stops_before_planning(self):
        async def content():
            yield b'data: {"type":"response.refusal.delta","delta":"server_error"}\n'
            yield b"\n"

        post = self.stream_history_focus(content())
        await self.run_turn(error=True)
        post.assert_called_once()
        self.policy.reason.assert_not_awaited()
        self.policy.select.assert_not_awaited()
        self.assertFalse(any(e["event"] == "reply" for e in self.events))

    async def test_cancelled_history_stream_never_falls_through(self):
        entered = asyncio.Event()
        stopped = asyncio.Event()

        async def content():
            yield b": heartbeat\n"
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        post = self.stream_history_focus(content())
        async with asyncio.timeout(2):
            self.send("say", text="question")
            job = self.s.jobs["work"]
            await entered.wait()
            self.send("cancel")
            await asyncio.gather(job, return_exceptions=True)
        self.assertTrue(stopped.is_set())
        post.assert_called_once()
        self.policy.reason.assert_not_awaited()
        self.policy.select.assert_not_awaited()
        self.assertFalse(any(e["event"] in {"action", "reply", "error"} for e in self.events))

    async def test_source_timeout_cannot_publish_into_changed_memory(self):
        for _ in range(7):
            self.log.record(None, "request", "earlier")

        async def decide(state, questions, *args):
            if "history_focus" in questions:
                self.s.state.summarize("changed")
                raise TimeoutError
            return {"intent": "reply_only"}

        self.policy.ask.side_effect = decide
        await self.run_turn(error=True)
        self.policy.reason.assert_not_awaited()
        self.policy.select.assert_not_awaited()

    async def test_directed_recall_is_scoped_bounded_and_consumed_once(self):
        for i in range(9):
            self.log.record(None, "request", f"message {i}")
        ctx = RecallContext.capture(self.log, None)
        self.assertEqual(ctx.search(ctx.directed_query("latest_request"))[0]["text"], "message 8")
        self.assertEqual(len(ctx.search(ctx.directed_query("early_details"))), 4)
        latest = ctx.directed_query("latest_reply")
        self.assertEqual(latest.kinds, ["reply"])
        self.assertFalse(latest.earliest)
        self.assertIsNone(ctx.directed_query("other"))
        for changes in (dict(used=True), dict(quoted_turn=3), dict(saved=[{"kind": "note"}])):
            self.assertIsNone(replace(ctx, **changes).directed_query("first_request"))
        self.log.record(None, "reply", "screen", view=(1,))
        self.assertFalse(RecallContext.capture(self.log, None, view=(1,)).can_orient())
        self.assertFalse(
            RecallContext.capture(self.log, self.s.tasks.create("task", self.s.frame)).can_orient()
        )

    async def test_both_routes_recall_once_and_review_only_the_final_answer(self):
        self.log.record(None, "reply", "检查蓝色标题")
        for i in range(30):
            self.log.record(None, "reply", str(i))
        for route in ("reply_only", "semantic"):
            self.policy.reason.reset_mock()
            self.policy.select.reset_mock()
            self.policy.reason.side_effect = [recall(kinds=["reply"], keyword="蓝色"), answer()]
            await self.run_turn(route)
            self.assertEqual(self.policy.reason.await_count, 2)
            first, second = self.policy.reason.await_args_list
            self.assertNotIn("蓝色", str(first.args))
            state, image = second.args
            self.assertFalse(image)
            self.assertEqual(state["recalled_events"][0]["text"], "检查蓝色标题")
            self.assertNotIn("recall_available", state)
            self.policy.select.assert_awaited_once()
            self.assertEqual(self.policy.select.await_args.args[1:], (state, image))
            self.assertFalse(self.s.state.memory)
            self.assertEqual(len([e for e in self.events if e["event"] == "reply"]), 1)

    async def test_stale_silent_and_recursive_plans_cannot_publish(self):
        self.log.record(None, "reply", "prior")
        for next_plan in (recall(), Plan(alternatives=[{"op": "key", "key": "left"}])):
            self.policy.reason.side_effect = [recall(), next_plan]
            await self.run_turn(error=True)
            self.assertFalse(any(e["event"] == "reply" for e in self.events))

        async def stale(*args, **kwargs):
            if "recalled_events" in args[0]:
                self.s.state.summarize("changed")
                return answer("obsolete")
            return recall()

        self.policy.reason.side_effect = stale
        await self.run_turn(error=True)
        self.policy.select.assert_not_awaited()
        self.assertEqual(len(self.log.events), 1)

    async def test_view_bound_questions_and_derived_answers_never_enter_idle_memory(self):
        await self.run_turn(text="ordinary request")
        original = self.s.state.memory
        for seq, mode in enumerate(("switch", "takeover", "reset"), 2):
            self.policy.reason.return_value = answer("private answer").model_copy(
                update={"memory": "private summary"}
            )
            await self.run_turn("screen_reply", "private question")
            self.policy.reason.return_value = answer("private followup")
            await self.run_turn(text="private reference")
            self.assertIn("private answer", str(self.policy.reason.await_args.args[0]))
            self.assertEqual(self.s.state.memory, original)
            self.assertNotIn("private", str(self.s.state.spans))
            self.assertTrue(all(e.view for e in list(self.log.events)[-4:]))
            if mode == "takeover":
                self.send("takeover", serial=1)
            elif mode == "reset":
                self.send("view_changed")
            self.send("frame", seq=seq, window="two", app="editor", image="fresh")
            self.policy.reason.return_value = answer("ordinary answer")
            await self.run_turn(text="ordinary request")
            for state in (self.policy.reason.await_args.args[0], self.policy.select.await_args.args[1]):
                self.assertNotIn("private", str(state))
                self.assertEqual(state["memory"], original)
            self.assertIn("ordinary request", str(self.policy.reason.await_args.args[0]))

    async def test_screen_followup_consumes_finished_task_reference(self):
        self.policy.reason.return_value = answer("prior result")
        await self.run_turn("command", "prepare draft")
        await self.run_turn("screen_reply", "read current view")
        self.assertIn("prior result", str(self.policy.reason.await_args.args[0]))
        await self.run_turn()
        self.assertNotIn("recent_replies", self.policy.reason.await_args.args[0])

    async def test_window_change_retires_screen_text_before_second_pass(self):
        self.policy.reason.return_value = answer("screen detail")
        await self.run_turn("screen_reply")
        self.policy.select.reset_mock()

        async def change(state, *_args, **_kwargs):
            self.assertEqual(state["recent_replies"][-1]["text"], "screen detail")
            self.send("frame", seq=2, window="two", app="editor", image="changed")
            return recall()

        self.policy.reason.side_effect = change
        await self.run_turn(error=True)
        self.policy.select.assert_not_awaited()
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(len(self.log.events), 2)

    async def test_interruption_cancels_late_recall(self):
        self.log.record(None, "reply", "prior")
        started = asyncio.Event()

        async def delayed(state, *_args, **_kwargs):
            if "recalled_events" not in state:
                return recall()
            started.set()
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return answer("obsolete")

        self.policy.reason.side_effect = delayed
        self.send("say", text="question")
        await asyncio.wait_for(started.wait(), 1)
        self.send("takeover", serial=1)
        for _ in range(6):
            await asyncio.sleep(0)
        self.policy.select.assert_not_awaited()
        self.assertFalse(any(e["event"] == "reply" for e in self.events))
        self.assertEqual(len(self.log.events), 1)

    async def test_provider_accepts_query_only_at_first_read_boundary(self):
        api = Responses(Mock(), config().reasoning, 1, Mock())
        raw = '{"alternatives":[{"op":"done"}],"recall":{"kinds":["request"]}}'
        state = {"current_request": "question", "reply_only": True, "recall_available": ["text"]}
        with patch.object(api, "_json", AsyncMock(return_value=raw)) as call:
            self.assertIsInstance(await api.reason(state, mode="guide"), RecallPlan)
            self.assertIn("since_seconds", call.await_args.args[0])
            for mode, extra in (
                ("mac", {}),
                ("guide", {"reply_only": False}),
                ("guide", {"recall_available": []}),
            ):
                with self.assertRaises(InvalidPlan):
                    await api.reason(state | extra, mode=mode)
        decider = AsyncMock()
        decider.ask.return_value = {"useful": "yes", "safe": "allow"}
        state.update(source="typed", recalled_events=[{"kind": "request", "text": "one"}])
        await review_reply(decider, answer(), state, "", "jpg")
        self.assertEqual(decider.ask.await_args.args[0]["recalled_events"], state["recalled_events"])

    async def test_screen_recall_only_and_same_comparison_for_reviewer(self):
        for seq, color in enumerate(("red", "green", "blue"), 2):
            self.send("frame", seq=seq, window="one", app="editor", image=paint(color))
            await self.s.visual_memory.drain()
        frame = self.s.frame
        self.policy.reason.side_effect = [recall(visual=True), answer()]
        await self.run_turn("screen_reply")
        state, sheet = self.policy.reason.await_args.args
        self.assertEqual(len(state["historical_view_ages_ms"]), 2)
        self.assertNotEqual(sheet, frame.image)
        self.assertEqual(self.policy.select.await_args.args[-1], sheet)
        self.assertIs(self.s.frame, frame)
        self.policy.reason.side_effect = [recall(visual=True)]
        await self.run_turn(error=True)
        self.assertEqual(self.policy.reason.await_args.args[1], "")
        self.send("takeover", serial=1)
        self.assertFalse(self.s.visual_memory.frames)

    async def test_visual_expiry_during_generation_blocks_review_and_publication(self):
        for seq, color in enumerate(("red", "blue"), 2):
            self.send("frame", seq=seq, window="one", app="editor", image=paint(color))
            await self.s.visual_memory.drain()
        now = time.monotonic()
        clock = Mock(monotonic=Mock(return_value=now))

        async def delayed(state, *_args, **_kwargs):
            if "recalled_events" not in state:
                return recall(visual=True)
            clock.monotonic.return_value = now + 3
            return answer("expired")

        self.policy.reason.side_effect = delayed
        with patch("doppio.core.memory.time", clock):
            await self.run_turn("screen_reply", error=True)
        self.policy.select.assert_not_awaited()
        self.assertFalse(self.log.events or self.s.spans)
        self.assertFalse(any(e["event"] == "reply" for e in self.events))

    async def test_completed_task_reply_is_available_to_immediate_followup_only(self):
        self.policy.reason.return_value = answer("task result")
        await self.run_turn("command", "prepare draft")
        self.assertEqual(self.s.tasks.records[1].status, "finished")
        self.assertEqual([e.kind for e in self.log.events], ["request", "reply", "finished"])
        self.policy.reason.return_value = answer("followup")
        await self.run_turn()
        self.assertEqual(
            self.policy.reason.await_args.args[0]["recent_replies"][-1]["text"], "task result"
        )
        await self.run_turn()
        self.assertNotIn("recent_replies", self.policy.reason.await_args.args[0])

    async def test_pause_and_cancel_purge_frames_and_discard_pending_encode(self):
        self.send("frame", seq=2, window="one", app="editor", image=paint("red"))
        await self.s.visual_memory.drain()
        self.assertTrue(self.s.visual_memory.frames)
        self.send("cancel")
        self.assertFalse(self.s.visual_memory.frames)
        self.send("frame", seq=3, window="one", app="editor", image=paint("blue"))
        self.s.accept(dict(event="control", epoch=2, mode="pause"))
        await self.s.visual_memory.drain()
        self.assertFalse(self.s.visual_memory.frames)

    async def test_task_version_is_pinned_without_mutating_the_question(self):
        item = self.s.tasks.begin("original", self.s.frame)
        self.s.tasks.amend(item, "new")
        self.s.tasks.amend(item, constraint="preserve")
        self.s.state.ask("original", "Which?", None)
        self.s.tasks.finish(self.s.state, failed=False)
        self.policy.reason.side_effect = [recall(version=1), answer()]
        await self.run_turn()
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["current_requirements"], item.spec.context())
        self.assertEqual(state["recalled_events"][0]["text"], "original")
        self.assertEqual(self.s.state.clarification["question"], "Which?")
        self.assertFalse(self.s.spans)


class VisualWindowTests(unittest.IsolatedAsyncioTestCase):
    async def test_bounds_duplicate_heartbeat_and_expiry(self):
        window = VisualWindow()
        self.addCleanup(window.clear)
        prior = None
        for n in range(1, 12):
            frame = Frame(n, "a", "app", paint((n * 20, 0, 0)), time.monotonic(), n, surface_seq=1)
            window.observe(prior, frame, (1,))
            await window.drain()
            prior = frame
        self.assertEqual(len(window.frames), 8)
        self.assertEqual([f.seq for f in window.previous(frame, (1,), 11)], [4, 10])
        self.assertFalse(window.previous(frame, (2,), 11))
        self.assertFalse(window.previous(replace(frame, controls_incomplete=True), (1,), 11))
        self.assertFalse(window.previous(replace(frame, captured_at_ns=3_000_000_000), (1,), 11))
        heartbeat = replace(frame, seq=12, received=time.monotonic())
        window.observe(frame, heartbeat, (1,))
        self.assertEqual(window.frames[-1].seq, 11)
        with patch(
            "doppio.core.workflows.visual_memory.time", Mock(monotonic=lambda: frame.received + 2.1)
        ):
            self.assertFalse(window.previous(heartbeat, (1,), 11))
            window._expire()
            self.assertFalse(window.frames)

    async def test_switch_inflight_incomplete_and_backward_capture_retire_history(self):
        window = VisualWindow()
        self.addCleanup(window.clear)
        frame = Frame(1, "a", "app", paint("red"), time.monotonic(), 20)
        window.observe(None, frame, (1,))
        window.clear()
        await window.drain()
        self.assertFalse(window.frames)
        for bad in (dict(foreground=False), dict(controls_incomplete=True), dict(captured_at_ns=10)):
            window.observe(None, frame, (1,))
            await window.drain()
            window.observe(frame, replace(frame, seq=2, image=paint("blue"), **bad), (1,))
            self.assertFalse(window.frames)
        window.observe(None, frame, (1,))
        await window.drain()
        window.observe(frame, replace(frame, seq=2, window="b", image=paint("green")), (1,))
        await window.drain()
        self.assertEqual([f.window for f in window.frames], ["b"])
