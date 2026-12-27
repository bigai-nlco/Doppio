"""Offline checks at the model boundary for both conversation routes."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.core.memory import planning_context, reply_context
from doppio.domain.actions import Plan
from doppio.domain.context import Conversation, Frame
from doppio.domain.events import SavedTask
from doppio.domain.tasks import TaskBook
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session
from doppio.services.tasks.admission import amend_task
from tests.test_backend import config


class SessionMemoryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.policy = DesktopModels(config(), Mock())
        self.policy.ask = AsyncMock()
        self.policy._reasoning = AsyncMock()
        self.interpret = self.policy._reasoning.interpret_turn
        self.policy.reason = AsyncMock()
        self.policy.select = AsyncMock(side_effect=lambda p, *_: p.alternatives[0])
        self.s = Session(self.policy, self.events.append)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True)
        self.send("frame", seq=1, app="editor", window="one", image="synthetic")

    def send(self, event, **fields):
        self.s.accept(dict(event=event, epoch=1, **fields))

    async def request(
        self, text, route="semantic", *, kind="reply", summary="summary", terminal="done", **fields
    ):
        self.events.clear()
        self.policy.ask.return_value = {"intent": route}
        self.interpret.return_value = json.dumps({"intents": [dict(kind=kind, text=text, **fields)]})
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": terminal}], say="Response", memory=summary
        )
        self.send("say", text=text)
        for _ in range(20):
            await asyncio.sleep(0)
        self.assertFalse(any(e["event"] in {"error", "action"} for e in self.events))

    async def test_idle_replies_commit_once_across_routes(self):
        await self.request("first", "reply_only", summary="first topic")
        self.assertEqual(self.s.state.memory, "first topic")
        await self.request("second", summary="second topic")
        self.assertEqual(self.policy.reason.await_args.args[0]["memory"], "first topic")
        self.assertEqual(self.s.state.memory, "second topic")
        self.assertEqual([x["text"] for x in self.s.spans], ["first", "second"])
        self.assertFalse(self.s.tasks.records)

    async def test_failed_reply_and_aside_do_not_replace_work(self):
        self.s.state.memory = "main"
        await self.request("unsuccessful", "reply_only", terminal="fail")
        self.assertEqual(self.s.state.memory, "main")
        task = self.s.tasks.begin("report", self.s.frame)
        self.s.state.ask("report", "Year?", None)
        self.s.tasks.finish(self.s.state, failed=False)
        question = self.s.state.clarification
        for route in ("semantic", "reply_only"):
            await self.request("aside", route)
            self.assertIs(self.s.state.clarification, question)
            self.assertIs(self.s.tasks.current, task)
            self.assertEqual(self.s.state.memory, "main")
            self.assertFalse(self.s.spans)

    async def test_saved_goals_are_local_even_in_followup_choices(self):
        self.send_note("a", "Project alpha")
        self.send_note("b", "Project beta")
        await self.request("Pause Project", kind="pause_task", reference="name", mention="Project")
        self.assertIsNotNone(self.s.turns.pending)
        self.assertIn("Project alpha", self.s.turns.pending.question(local=True))
        self.assertEqual(self.s.turns.capture().matches("alpha"), (1,))
        await self.request("Which tasks?", kind="query_tasks", view="list")
        self.assertEqual(self.interpret.await_count, 2)
        followup = self.interpret.await_args.args[0]
        self.assertEqual([n for n, _ in followup["task_options"]], [1, 2])
        for call in self.interpret.await_args_list:
            for private in ("alpha", "beta", "private detail", "remaining text"):
                self.assertNotIn(private, str(call.args))

    def send_note(self, key, goal):
        self.s.tasks.restore(
            [
                SavedTask(
                    key=key * 32,
                    goal=goal,
                    steps=0,
                    proposals=0,
                    constraints="private detail",
                    remaining="remaining text",
                )
            ]
        )

    async def test_explicit_resume_only_exposes_note_to_its_own_guidance(self):
        self.send_note("a", "Project alpha")
        self.send_note("b", "Project beta")
        await self.request("/resume 1", summary="Project alpha")
        state = self.policy.reason.await_args.args[0]
        self.assertIn("Project alpha", state["current_request"])
        self.assertNotIn("Project beta", str(state))
        self.assertFalse(self.s.state.memory or self.s.spans)
        await self.request("other conversation")
        for call in (
            self.interpret.await_args,
            self.policy.reason.await_args,
            self.policy.ask.await_args,
        ):
            self.assertNotIn("Project alpha", str(call))
            self.assertNotIn("Project beta", str(call))

    async def test_stale_read_cannot_publish_even_when_summary_suffix_matches(self):
        suffix = "x" * 500
        self.s.state.summarize("old" + suffix)

        async def update(*args, **kwargs):
            self.s.state.summarize("new" + suffix)
            return Plan(alternatives=[{"op": "done"}], say="obsolete", memory="obsolete")

        self.policy.reason.side_effect = update
        self.policy.ask.return_value = {"intent": "reply_only"}
        self.send("say", text="question")
        for _ in range(20):
            await asyncio.sleep(0)
        self.assertEqual(self.policy.ask.await_args.args[0]["context"], suffix)
        self.assertTrue(any(e["event"] == "error" for e in self.events))
        self.assertFalse(any(e["event"] in {"reply", "action"} for e in self.events))
        self.assertFalse(self.s.spans)
        self.assertEqual(self.s.state.memory, "new" + suffix)

    async def test_changed_task_invalidates_plan_before_review(self):
        async def change(*args, **kwargs):
            self.s.tasks.current.amend("updated", "")
            return Plan(alternatives=[{"op": "done"}], say="obsolete", memory="obsolete")

        self.policy.reason.side_effect = change
        self.policy.ask.return_value = {"intent": "command"}
        self.send("say", text="initial")
        for _ in range(20):
            await asyncio.sleep(0)
        self.policy.reason.assert_awaited_once()
        self.policy.select.assert_not_awaited()
        self.assertFalse(any(e["event"] in {"reply", "action"} for e in self.events))
        self.assertFalse(self.s.state.memory)
        self.assertEqual(self.s.tasks.records[1].revision, "updated")

    async def test_read_only_recall_uses_no_extra_calls_or_hidden_metadata(self):
        self.s.state.remember(1, "speech", "使用蓝色标签")
        for n in range(2, 8):
            self.s.state.remember(n, "typed", f"unrelated event {n}")
        await self.request("刚才“蓝色”用在哪？", "reply_only")
        self.policy.reason.assert_awaited_once()
        self.policy.ask.assert_awaited_once()
        self.interpret.assert_not_awaited()
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "")
        self.assertEqual(state["available_ops"], ["done", "fail"])
        spans = state["recent_user_spans"]
        self.assertEqual(len(spans), 6)
        self.assertEqual(spans[0], dict(turn=1, source="speech", text="使用蓝色标签"))
        self.assertEqual(spans[-1]["turn"], 7)
        self.assertEqual(len(self.s.spans), 8)

    async def test_ordinary_prefetch_detects_changed_then_restored_summary(self):
        self.s.intents.delay = 0
        self.policy.ask.return_value = {"intent": "ignore"}
        self.s.state.summarize("original")
        self.s.intents.prepare("question")
        for _ in range(10):
            await asyncio.sleep(0)
        self.policy.ask.assert_awaited_once()
        self.s.state.summarize("other")
        self.s.state.summarize("original")
        self.policy.ask.return_value = {"intent": "reply_only"}
        result = await self.s.intents.resolve_turn("question", "speech")
        self.assertEqual(result[0], "reply_only")
        self.assertEqual(self.policy.ask.await_count, 2)


class MemoryProjectionTests(unittest.TestCase):
    def test_scope_ambiguity_and_warnings_limit_recall(self):
        state = Conversation()
        state.remember(1, "typed", "star", task_id=2)
        state.remember(2, "typed", "star", task_id=1)
        for n in range(3, 9):
            state.remember(n, "typed", f"event {n}", task_id=1)
        state.spans[2]["unconfirmed_operation"] = True

        def recalled(text):
            view = reply_context(state, task_id=1, quote_request=text)
            return [x["turn"] for x in planning_context(view)["recent_user_spans"]]

        self.assertEqual(recalled('about "star"'), [2, 3, 5, 6, 7, 8])
        self.assertEqual(recalled('about "star" and "moon"'), [3, 4, 5, 6, 7, 8])
        self.assertEqual(recalled('about "event"'), [3, 4, 5, 6, 7, 8])
        state.spans[1]["interrupted"] = True
        self.assertEqual(recalled('about "star"'), [3, 4, 5, 6, 7, 8])
        self.assertEqual(len(state.spans), 8)

    def test_grouped_revision_invalidates_live_and_checkpoint_summaries(self):
        state = Conversation(memory="old")
        book = TaskBook()
        frame = Frame(1, "target", "editor", "synthetic", 1.0)
        task = book.begin("draft", frame)
        book.interrupt(state, 1, frame, manual=False)
        self.assertEqual(task.summary, "old")
        amend_task(book, state, frame, task, "revise_task", "new", control=False, grouped=True)
        self.assertFalse(task.summary or state.memory)
        self.assertEqual(task.spec.revision, "new")
        self.assertTrue(task.guidance_only)
        self.assertEqual(book.timeline.events[-1].kind, "revision")

    def test_chat_is_not_replayed_as_a_command_or_allowed_to_displace_a_warning(self):
        state = Conversation()
        state.remember(1, "typed", "some unusually long quoted detail")
        for n in range(2, 8):
            state.remember(n, "typed", str(n))
        self.assertFalse(planning_context(state)["recent_user_spans"])
        view = reply_context(state, task_id=None, quote_request='about "detail"')
        self.assertEqual([s["turn"] for s in view.spans], list(range(2, 8)))
        state.spans[0]["text"] = "xy"
        for item in list(state.spans)[1:]:
            item["unconfirmed_operation"] = True
        view = reply_context(state, task_id=None, quote_request='about "xy"')
        self.assertEqual([s["turn"] for s in view.spans], list(range(2, 8)))

    def test_detached_views_and_clear_preserve_bounds(self):
        state = Conversation()
        for n in range(30):
            state.remember(n, "typed", str(n))
            state.history.append({"action": {"op": "wait", "ms": n}})
        self.assertEqual((len(state.spans), len(state.history)), (20, 12))
        snapshot = planning_context(state)
        self.assertEqual(len(snapshot["recent_operations"]), 6)
        snapshot["recent_operations"][0]["action"]["ms"] = -1
        self.assertEqual(state.history[-6]["action"]["ms"], 24)
        state.suspend()
        self.assertTrue(state.spans)
        stamp = state.memory_stamp
        state.forget()
        self.assertFalse(state.spans or state.history)
        self.assertNotEqual(stamp, state.memory_stamp)
