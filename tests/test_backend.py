"""Controller contracts, cancellation races, privacy and provider isolation."""

import asyncio
import errno
import json
import os
import unittest
from dataclasses import replace
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

import yaml
from pydantic import ValidationError

from doppio.config import Config
from doppio.core.selection import select
from doppio.core.targeting import pick_target
from doppio.domain.actions import OutcomeOutline, Plan
from doppio.domain.capabilities import available
from doppio.domain.decisions import Rejected, Uncertain
from doppio.domain.events import MESSAGES
from doppio.providers.gateway import Models
from doppio.providers.http import read_json
from doppio.runtime import Session, describe
from doppio.services.jobs import Jobs
from doppio.services.tasks import review_pending


def config():
    return Config.model_validate(yaml.safe_load(Path("config/credentials.example.yaml").read_text()))


def plan(op="done", **args):
    return Plan.model_validate({"alternatives": [{"op": op, **args}]})


class WireTests(unittest.IsolatedAsyncioTestCase):
    def test_route_error_is_specific_and_content_free(self):
        diagnostic = describe(OSError(errno.EHOSTUNREACH, "private-host"))
        self.assertIn("Local Network", diagnostic)
        self.assertNotIn("private-host", diagnostic)

    async def test_all_roles_use_direct_connections_even_with_stale_environment(self):
        with patch.dict(
            os.environ, {"HTTPS_PROXY": "http://127.0.0.1:1", "DOPPIO_MODEL_PROXY_PORT": "1"}
        ):
            async with Models(config()) as models:
                self.assertEqual(set(models.pool), {"reasoning", "decision", "asr", "tts"})
                for client in models.pool.values():
                    self.assertFalse(client.trust_env)
                    self.assertIsNone(client._default_proxy)

    def test_questions_and_browser_operations_are_bounded(self):
        for params in [
            {"alternatives": [{"op": "ask"}]},
            {"alternatives": [{"op": "ask"}], "more": True, "say": "Where?"},
            {"alternatives": [{"op": "ask"}, {"op": "open", "target": "chrome"}], "say": "Where?"},
            {"alternatives": [{"op": "search", "query": " "}]},
            {"alternatives": [{"op": "search", "query": "x", "url": "https://example.org"}]},
            {"alternatives": [{"op": "send"}], "more": True},
            {"alternatives": [{"op": "done"}], "subgoals": []},
            {"alternatives": [{"op": "done"}], "subgoals": ["x"] * 7},
            {"alternatives": [{"op": "done"}], "subgoals": ["a", "b" * 121]},
            {"alternatives": [{"op": "done"}], "subgoals": ["a", {"op": "click"}]},
        ]:
            with self.assertRaises(ValidationError):
                Plan.model_validate(params)
        for source in ("content", "proactive"):
            self.assertFalse(
                available("com.google.Chrome", False, False, source) & {"ask", "search", "send_visible"}
            )
        self.assertNotIn("send_visible", available("test", False, False, "typed"))
        self.assertNotIn("search", available("com.google.Chrome", True, False, "speech"))

    async def test_answer_is_never_a_send_receipt(self):
        policy = AsyncMock()
        policy.ask.return_value = {"pick": "a0", "check_a0": "allow", "release": "no"}
        for action in (
            plan("send"),
            plan("send_visible", x=0.2, y=0.9, recipient="Test", subject="Update"),
        ):
            with self.assertRaises(Rejected):
                await select(policy, action, {"current_request": "The second one", "source": "speech"})
            self.assertIn("release", policy.ask.await_args.args[1])

    def test_no_authority_from_coercion_or_unrecognized_fields(self):
        for value in [
            dict(event="control", mode="start", control="true"),
            dict(event="control", mode="start", control=1),
            dict(event="control", mode="approve"),
            dict(event="receipt", id="x", result="ok", action={"op": "send"}),
            dict(event="timing", name="prompt", ms=12),
            dict(event="timing", name="stop_ms", ms=-1),
            dict(event="controls", window="a", items=[dict(id="x", label="x", role="Button")]),
        ]:
            with self.subTest(value=value), self.assertRaises(ValidationError):
                MESSAGES.validate_json(json.dumps({"epoch": 1, **value}))

    def test_browser_canvas_uses_normal_desktop_authority(self):
        gui = {"click", "drag", "type", "open", "press", "key"}
        for assisted in (False, True):
            allowed = available("com.google.Chrome", False, assisted, "speech")
            self.assertLessEqual(gui, allowed)
            self.assertNotIn("diagram", allowed)
            for source in ("proactive", "content"):
                self.assertFalse(gui & available("com.google.Chrome", False, assisted, source))
            self.assertFalse(gui & available("com.google.Chrome", True, assisted, "typed"))
        with self.assertRaises(ValidationError):
            plan("diagram", nodes=[], edges=[])
        with self.assertRaises(ValidationError):
            plan("open", target="excalidraw", url="https://example.org")

    async def test_provider_payload_is_bounded(self):
        async def blocks(_):
            yield b'{"text":"'
            yield b"x" * 256
            yield b'"}'

        response = Mock()
        response.content.iter_chunked = blocks
        with self.assertRaises(Rejected):
            await read_json(response, limit=128)
        self.assertEqual((await read_json(response, limit=512))["text"], "x" * 256)

    async def test_retired_jobs_are_drained_without_late_status(self):
        finished = Mock()
        scheduler = Jobs(finished)
        running, cleaned = asyncio.Event(), asyncio.Event()

        async def previous():
            running.set()
            try:
                await asyncio.Event().wait()
            finally:
                await asyncio.sleep(0)
                cleaned.set()

        scheduler.start("work", previous())
        await running.wait()
        scheduler.start("work", asyncio.sleep(10))
        await scheduler.close()
        self.assertTrue(cleaned.is_set())
        self.assertFalse(scheduler.active)
        finished.assert_not_called()

    async def test_target_selection_tracks_appearance_without_exposing_position(self):
        target = {"x": 0.321, "y": 0.679, "rgb": [241, 44, 31], "pixels": 78, "width": 10, "height": 10}
        models = AsyncMock()
        models.ask.return_value = {"match": "yes"}
        self.assertIs(await pick_target(models, "click red disk", [target]), target)
        self.assertIn("red disk", models.ask.await_args.args[0]["visible"])
        self.assertNotIn("0.321", str(models.ask.await_args))
        models.ask.return_value = {"match": "no"}
        self.assertIsNone(await pick_target(models, "click blue disk", [target]))


class LifetimeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.policy = AsyncMock()
        self.policy.ask.return_value = {"intent": "command"}
        self.policy.config = config()
        self.policy.metric = Mock()
        self.policy.reason.return_value = plan("click", x=0.5, y=0.5)
        self.policy.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.reply_ready = asyncio.Event()
        self.action_ready = asyncio.Event()

        def receive(event):
            self.events.append(event)
            if event["event"] == "action":
                self.action_ready.set()
            if event["event"] == "reply":
                self.reply_ready.set()

        self.session = Session(self.policy, receive)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True)
        self.send("frame", app="a", window="scope", seq=1, image="first")

    def send(self, event, epoch=1, **payload):
        self.session.accept({"event": event, "epoch": epoch, **payload})

    def output(self, kind):
        return [event for event in self.events if event["event"] == kind]

    async def settle(self):
        for _ in range(4):
            await asyncio.sleep(0)

    async def test_spoken_answer_cannot_take_label_or_press_shortcuts(self):
        self.session.state.marks["tag"] = {"id": "tag", "text": "tag", "x": 0.4, "y": 0.5}
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which color?"}
        )
        self.policy.ask.return_value = {"intent": "command", "constraint_check": "within"}
        self.send("say", text="Find me a shirt")
        await self.settle()
        self.assertTrue(self.output("question"))
        self.assertFalse(self.output("action"))
        self.send(
            "controls",
            window="scope",
            seq=1,
            items=[{"id": "a" * 16, "label": "Blue", "role": "AXButton"}],
        )
        self.policy.reason.return_value = plan("search", query="blue shirt")
        self.session.heard("start", "")
        self.session.heard("final", "Blue")
        await asyncio.wait_for(self.action_ready.wait(), 1)
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(
            state["pending_question"], {"request": "Find me a shirt", "question": "Which color?"}
        )
        self.assertEqual(self.output("action")[0]["action"], {"op": "search", "query": "blue shirt"})
        self.assertIsNone(self.session.state.clarification)

    async def test_questions_are_forgotten_on_cancel_and_new_intent_wins(self):
        self.session.state.clarification = {"request": "mail", "question": "Who?"}
        self.send("say", text="Actually open a browser")
        await self.settle()
        self.assertIsNone(self.session.state.clarification)
        self.session.state.clarification = {"request": "mail", "question": "Who?"}
        self.send("cancel")
        self.assertIsNone(self.session.state.clarification)

    async def test_unknown_target_can_only_yield_a_question(self):
        self.policy.select.side_effect = Uncertain("uncertain")
        self.send("say", text="Open that one")
        await self.settle()
        self.assertTrue(self.policy.reason.await_args.args[0]["needs_clarification"])
        self.assertEqual(self.policy.reason.await_args.args[1], "")
        self.assertFalse(self.output("action"))

    async def test_no_browser_search_if_chrome_not_installed(self):
        self.send("control", epoch=2, mode="start", control=True, apps=[])
        self.send("frame", epoch=2, app="other", window="new", seq=2, image="second")
        self.policy.reason.return_value = plan("search", query="flower")
        self.send("say", epoch=2, text="Search flowers")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertNotIn("search", self.policy.reason.await_args.args[0]["available_ops"])

    async def test_stale_timing_and_mismatched_surface_reuse(self):
        self.send("timing", epoch=2, name="stop_ms", ms=1)
        self.assertNotIn("stop_ms", str(self.policy.metric.call_args_list))
        self.send("timing", name="stop_ms", ms=1)
        self.policy.metric.assert_called_with("stop_ms", 1)
        with self.assertRaises(ValueError):
            self.send("frame", app="b", window="scope", seq=2, image="")

    async def test_cancel_wins_against_same_tick_success_receipt(self):
        self.send("say", text="click")
        await self.settle()
        token = self.output("action")[0]["id"]
        self.send("receipt", id=token, result="ok", info="sensitive")
        self.send("cancel")
        await self.settle()
        self.assertFalse(self.session.history)
        self.assertFalse(self.session.pending)
        self.assertFalse(self.session.spans)

    async def test_receipt_rejection_does_not_echo_sensitive_data(self):
        self.send("say", text="click")
        await self.settle()
        token = self.output("action")[0]["id"]
        self.send("receipt", id=token, result="blocked PRIVATE-DATA", info="PRIVATE-DATA")
        await self.settle()
        self.assertTrue(self.output("error"))
        self.assertNotIn("PRIVATE-DATA", json.dumps(self.events))

    async def test_noncooperative_provider_cannot_publish_after_stop(self):
        ready = asyncio.Event()

        async def stale(*args, **kwargs):
            ready.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return plan("click", x=0.75, y=0.1)

        self.policy.reason.side_effect = stale
        self.send("say", text="click")
        await ready.wait()
        self.send("control", epoch=2, mode="stop")
        await self.settle()
        self.policy.select.assert_not_awaited()
        self.assertFalse(self.output("action"))
        self.assertFalse(self.output("error"))

    async def test_excalidraw_needs_an_installed_launch_target(self):
        self.send("control", epoch=2, mode="start", control=True, apps=["safari"])
        self.send("frame", epoch=2, app="com.apple.Safari", window="A", seq=1, image="browser")
        self.policy.reason.return_value = plan("open", target="excalidraw")
        self.send("say", epoch=2, text="Open Excalidraw")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertNotIn("excalidraw", self.policy.reason.await_args.args[0]["applications"])

    async def test_excalidraw_waits_for_changed_chrome_pixels_before_gui_input(self):
        self.session.settings = replace(self.session.settings, pace=0)
        self.send("frame", app="com.google.Chrome", window="A", seq=2, image="old")
        launch = plan("open", target="excalidraw")
        launch.more = True
        self.policy.reason.side_effect = [
            launch,
            plan("drag", x=0.2, y=0.3, end={"x": 0.6, "y": 0.7}),
        ]
        self.send("say", text="Open Excalidraw and draw a line")
        await self.settle()
        request = self.output("action")[0]
        self.assertEqual(request["action"], {"op": "open", "target": "excalidraw"})
        self.send("receipt", id=request["id"], result="ok")
        await self.settle()
        self.send("frame", app="com.google.Chrome", window="A", seq=3, image="")
        await self.settle()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.send("frame", app="com.google.Chrome", window="A", seq=4, image="canvas")
        await self.settle()
        request = self.output("action")[1]
        self.assertEqual(request["action"]["op"], "drag")
        self.assertEqual(request["seq"], 4)
        self.assertEqual(self.policy.reason.await_args.args[1], "canvas")

    async def test_pause_drops_visible_marks_but_keeps_task_context(self):
        result = plan("overlay", marks=[{"id": "a", "x": 0.1, "y": 0.2, "text": "A"}])
        result.memory = "retain context"
        self.policy.reason.return_value = result
        self.send("say", text="show")
        await self.settle()
        self.assertTrue(self.session.marks)
        self.send("control", epoch=2, mode="pause")
        self.assertFalse(self.session.marks)
        self.assertEqual(self.session.state.memory, "retain context")
        self.send("control", epoch=3, mode="stop")
        self.assertEqual(self.session.state.memory, "")
        self.assertNotIn("limit", self.session.jobs)

    async def test_paused_context_expires_silently_without_another_command(self):
        with patch("doppio.services.session.time") as clock:
            clock.monotonic.return_value = 100
            self.send("control", epoch=2, mode="start")
            state = self.session.state
            state.memory = "diagram"
            state.spans.append({"turn": 1})
            state.history.append({"action": {"op": "wait"}})
            state.scores["round"] = 1
            state.ask("edit", "Which shape?", None)
            limit = self.session.jobs["limit"]
            self.send("control", epoch=3, mode="pause")
            self.assertEqual(self.session.jobs, {"limit": limit})
            self.assertIsNotNone(state.clarification)
            self.events.clear()
            clock.monotonic.return_value += self.session.cfg.runtime.session_minutes * 60
            await self.settle()
        self.assertFalse(self.session.active)
        self.assertFalse(self.session.jobs)
        self.assertFalse(state.spans or state.history or state.scores or state.memory)
        self.assertIsNone(state.clarification)
        self.assertFalse(self.events)

    async def test_resume_checks_deadline_even_if_expiry_callback_has_not_run(self):
        with patch("doppio.services.session.time") as clock:
            clock.monotonic.return_value = 100
            self.send("control", epoch=2, mode="start")
            self.session.state.memory = "retained"
            self.session.state.ask("edit", "Which shape?", None)
            self.send("control", epoch=3, mode="pause")
            original_limit = self.session.jobs["limit"]
            clock.monotonic.return_value += 1
            self.send("control", epoch=4, mode="start")
            await self.settle()
            self.assertTrue(original_limit.cancelled())
            self.assertEqual(self.session.state.memory, "retained")
            self.assertIsNotNone(self.session.state.clarification)
            self.send("control", epoch=5, mode="pause")
            clock.monotonic.return_value += self.session.cfg.runtime.session_minutes * 60
            self.send("control", epoch=6, mode="start")
        self.assertTrue(self.session.active)
        self.assertFalse(self.session.state.memory)
        self.assertIsNone(self.session.state.clarification)

    async def test_active_session_limit_stops_work_and_discards_context(self):
        with patch("doppio.services.session.time") as clock:
            clock.monotonic.return_value = 100
            self.send("control", epoch=2, mode="start")
            self.session.state.memory = "diagram"
            clock.monotonic.return_value += self.session.cfg.runtime.session_minutes * 60
            await self.settle()
        self.assertEqual(len(self.output("pause")), 1)
        self.assertFalse(self.session.active)
        self.assertFalse(self.session.state.memory)
        self.assertFalse(self.session.jobs)

    async def test_uncertain_prefetch_never_retries_the_same_committed_text(self):
        self.policy.ask.side_effect = Uncertain("uncertain")
        self.session.heard("start", "")
        self.session.heard("partial", "maybe")
        self.session.heard("partial", "maybe")
        await asyncio.sleep(0.12)
        self.assertEqual(self.policy.ask.await_count, 1)
        self.assertFalse(self.output("error"))
        self.session.heard("final", "maybe")
        await self.settle()
        self.assertEqual(self.policy.ask.await_count, 1)
        self.policy.reason.assert_not_awaited()
        self.assertTrue(self.output("error"))

    async def test_old_asr_callback_cannot_reactivate_new_session(self):
        ready = asyncio.Event()

        async def recognize(queue, emit, *, short_turn):
            ready.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                emit("final", "old command")

        self.session.speech = AsyncMock()
        self.session.speech.recognize.side_effect = recognize
        self.send("control", epoch=2, mode="start", mic=True)
        await ready.wait()
        self.send("control", epoch=3, mode="start")
        await self.settle()
        self.policy.ask.assert_not_awaited()
        self.assertFalse(self.output("action"))
        self.assertFalse(self.output("error"))

    async def test_proactive_skips_playback_and_unchanged_views(self):
        self.session.cfg.runtime.proactive_seconds = 0.01
        self.policy.reason.return_value = plan()
        self.send("control", epoch=2, mode="start", proactive=True)
        self.send("frame", epoch=2, app="a", window="w", image="first", seq=1)
        self.session.scheduler.start("tts", asyncio.sleep(100))
        await asyncio.sleep(0.04)
        self.policy.reason.assert_not_awaited()
        self.session.scheduler.cancel("tts")
        await asyncio.sleep(0.05)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.send("frame", epoch=2, app="a", window="w", image="second", seq=2)
        await asyncio.sleep(0.04)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(self.policy.reason.await_args.args[0]["source"], "proactive")

    async def test_superseded_or_unresolved_admission_never_creates_a_record(self):
        started = asyncio.Event()

        async def late(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return {"intent": "command"}

        self.session.task_updates = True
        self.policy.ask.side_effect = late
        self.send("say", text="Prepare a report")
        await asyncio.wait_for(started.wait(), 1)
        self.assertFalse(self.session.tasks.records)
        self.policy.ask.side_effect = Uncertain("Unresolved")
        self.send("say", text="Another request")
        await self.settle()
        self.assertFalse(self.session.tasks.records)
        self.assertFalse(any(event["items"] for event in self.output("tasks")))
        self.assertTrue(self.output("error"))
        self.policy.reason.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_ambiguous_update_cannot_modify_either_paused_goal(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which page?")
        for text in ("Check the report", "/new Check the budget", "/pause"):
            self.send("say", text=text)
            await self.settle()
        self.policy.ask.return_value = {"intent": "unclear_task"}
        self.send("say", text="Only the first section")
        await self.settle()
        state, questions = self.policy.ask.await_args.args
        self.assertEqual(state["interrupted_task"], {"ambiguous": True})
        self.assertNotIn("revise_task", questions["intent"]["criteria"])
        self.assertIn("/resume", self.output("reply")[-1]["text"])
        self.assertEqual(
            [(t.status, t.changes) for t in self.session.tasks.records.values()],
            [("paused", []), ("paused", [])],
        )
        self.assertFalse(self.output("action"))

    async def test_reply_only_turns_preserve_task_identity_and_cannot_dispatch(self):
        self.session.task_updates = True
        self.policy.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Hello")
        self.policy.ask.return_value = {"intent": "reply_only"}
        self.send("say", text="Hello")
        await self.settle()
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual((state["available_ops"], image), (["done", "fail"], ""))
        self.assertEqual(self.output("reply")[-1]["text"], "Hello")
        self.assertFalse(any(row["items"] for row in self.output("tasks")))
        self.policy.ask.return_value = {"intent": "screen_reply"}
        self.policy.reason.return_value = plan("click", x=0.5, y=0.5)
        self.session.heard("start", "")
        self.session.heard("final", "Which item is highlighted?")
        await self.settle()
        self.assertEqual(self.policy.reason.await_args.args[1], "first")
        self.assertTrue(self.output("error"))
        self.assertFalse(self.output("action"))
        self.assertFalse(self.session.tasks.records)

    async def test_aside_answer_and_independent_request_while_waiting(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which year?")
        self.send("say", text="Prepare the report")
        await self.settle()
        question = self.session.state.clarification
        self.policy.ask.return_value = {"intent": "reply_only"}
        self.policy.reason.return_value = Plan(alternatives=[{"op": "done"}], say="I am waiting.")
        self.send("say", text="What are you doing?")
        await self.settle()
        self.assertIs(self.session.state.clarification, question)
        self.assertEqual(self.session.tasks.current.status, "waiting")
        self.assertEqual(self.session.tasks.current.changes, [])
        self.policy.ask.return_value = {"intent": "separate_task"}
        self.send("say", text="Make a shopping list")
        await self.settle()
        self.assertEqual([t.status for t in self.session.tasks.records.values()], ["paused", "finished"])
        self.assertNotIn("pending_question", self.policy.reason.await_args.args[0])
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(self.output("reply")[-1]["text"], "Which year?")
        self.policy.ask.return_value = {"intent": "command"}
        self.send("say", text="2025")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].supplements, ["2025"])
        self.assertEqual(len(self.session.tasks.records), 2)

    async def test_paused_goal_keeps_ordered_corrections_until_explicit_resume(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which format?")
        for text in ("Draft a report", "/pause"):
            self.send("say", text=text)
            await self.settle()
        for kind, value in (
            ("revise_task", "Use French"),
            ("supplement_task", "For investors"),
            ("revise_task", "Limit to two pages"),
        ):
            self.policy.ask.side_effect = [{"intent": kind}, {"task_number": "implicit"}]
            self.send("say", text=value)
            await self.settle()
            self.policy.ask.side_effect = None
            self.assertIn("task_number", self.policy.ask.await_args.args[1])
            state, questions = self.policy.ask.await_args_list[-2].args[:2]
            self.assertEqual(state["interrupted_task"]["goal"], "Draft a report")
            self.assertIn(kind, questions["intent"]["criteria"])
        self.assertEqual(self.session.tasks.records[1].status, "paused")
        self.assertEqual(len(self.session.tasks.records), 1)
        self.policy.reason.assert_awaited_once()
        self.policy.ask.return_value = {"intent": "unclear_task"}
        self.send("say", text="Change that too")
        await self.settle()
        self.assertIn("/resume", self.output("reply")[-1]["text"])
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.return_value = plan()
        self.policy.ask.return_value = {"intent": "command"}
        self.send("say", text="Slides")
        await self.settle()
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(
            state["resumed_task"]["changes"],
            [
                {"revision": "Use French"},
                {"detail": "For investors"},
                {"revision": "Limit to two pages"},
                {"detail": "Slides"},
            ],
        )
        self.assertNotIn("Change that too", str(state))
        self.assertEqual(self.session.tasks.records[1].status, "finished")

    async def test_proactive_suggestion_requires_explicit_current_acceptance(self):
        self.session.cfg.runtime.proactive_seconds = 0.01
        self.send("control", mode="start", epoch=2, control=True, proactive=True)
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "done"}], say="Review the warning", suggest_task=True
        )
        self.send("frame", epoch=2, seq=1, app="a", window="scope", image="warning")
        await asyncio.wait_for(self.wait_for_reply(), 1)
        self.assertIn("/accept", self.output("reply")[-1]["text"])
        self.assertFalse(self.session.tasks.records)
        self.send("frame", epoch=2, seq=2, app="a", window="scope", image="changed")
        self.send("say", epoch=2, text="/accept")
        await self.settle()
        self.assertFalse(self.session.tasks.records)
        await asyncio.wait_for(self.wait_for_reply(3), 1)
        self.send("say", epoch=2, text="/accept")
        await self.settle()
        task = self.session.tasks.records[1]
        self.assertEqual(task.status, "paused")
        self.assertTrue(task.guidance_only)
        self.send("say", epoch=2, text="/accept")
        await self.settle()
        self.assertEqual(len(self.session.tasks.records), 1)
        self.policy.reason.return_value = plan("click", x=0.3, y=0.1)
        self.send("say", epoch=2, text="/resume 1")
        await self.settle()
        self.assertNotIn("click", self.policy.reason.await_args.args[0]["available_ops"])
        self.assertFalse(self.output("action"))

    async def wait_for_reply(self, count=1):
        while len(self.output("reply")) < count:
            self.reply_ready.clear()
            await self.reply_ready.wait()

    async def test_background_batch_updates_only_verified_goals_and_watches(self):
        self.session.cfg.runtime.proactive_seconds = 0.05
        self.send("control", mode="start", epoch=2, control=True, proactive=True)
        self.send("frame", epoch=2, seq=1, app="a", window="scope", image="original")
        pending = asyncio.Event()
        release = asyncio.Event()

        async def decide(state, questions, image=""):
            if "intent" in questions:
                return {"intent": "command"}
            if "pending_goals" not in state:
                return {"progress": "remaining", "g1": "remaining"}
            if image == "stale":
                pending.set()
                await release.wait()
                return {"t0_progress": "done", "t0_g1": "visible", "w0": "yes"}
            return {
                "t0_progress": "done",
                "t0_g1": "unknown",
                "t1_progress": "done",
                "t1_g1": "visible",
                "w0": "yes",
            }

        self.policy.ask.side_effect = decide
        for goal in ("Show totals", "Hide comments"):
            self.policy.reason.return_value = Plan(
                alternatives=[{"op": "done"}], say="Done", subgoals=[goal]
            )
            self.send("say", epoch=2, text=goal)
            await self.settle()
        self.assertEqual([t.status for t in self.session.tasks.records.values()], ["review", "review"])
        self.assertNotIn("Done", str(self.output("reply")))
        self.send("say", epoch=2, text="/watch Export complete")
        await self.settle()
        self.send("frame", epoch=2, seq=2, app="a", window="scope", image="stale")
        await asyncio.wait_for(pending.wait(), 1)
        self.send("frame", epoch=2, seq=3, app="a", window="scope", image="fresh")
        release.set()
        await self.settle()
        self.assertEqual(
            [t.status for t in self.session.tasks.records.values()], ["review", "review", "watching"]
        )
        await asyncio.wait_for(self.wait_for_reply(4), 1)
        self.assertEqual(
            [t.status for t in self.session.tasks.records.values()], ["finished", "review", "finished"]
        )
        state, questions, image = self.policy.ask.await_args.args
        self.assertEqual(image, "fresh")
        self.assertEqual(set(questions), {"w0", "t0_progress", "t0_g1", "t1_progress", "t1_g1"})
        self.assertEqual(state["pending_goals"]["t1_"]["current_request"], "Show totals")
        self.assertFalse(self.output("action"))
        self.assertFalse(self.output("reply")[-1]["spoken"])
        self.policy.ask.side_effect = None
        self.policy.ask.return_value = {"t0_progress": "obsolete", "t0_g1": "unknown"}
        self.send("frame", epoch=2, seq=4, app="a", window="scope", image="document retired")
        await asyncio.wait_for(self.wait_for_reply(5), 1)
        self.assertIn("no longer apply", self.output("reply")[-1]["text"])
        self.assertFalse(self.session.tasks.records[2].snapshot()["resumable"])
        self.send("say", epoch=2, text="/resume 2")
        await self.settle()
        self.assertIn("no longer apply", self.output("reply")[-1]["text"])
        self.assertFalse(self.output("action"))

    async def test_clarification_does_not_replace_the_original_literal_on_resume(self):
        self.session.task_updates = True
        self.policy.reason.side_effect = [
            Plan(alternatives=[{"op": "ask"}], say="Which page?"),
            Plan(alternatives=[{"op": "ask"}], say="Which column?"),
        ]
        for text in ("Underline Heading", "First", "/pause", "/resume 1"):
            self.send("say", text=text)
            await self.settle()
        self.policy.reason.side_effect = None
        self.policy.ask.return_value = {"intent": "command", "constraint_check": "within"}
        self.policy.reason.return_value = plan("select_text", text="Heading")
        self.send("say", text="Left")
        await asyncio.wait_for(self.action_ready.wait(), 1)
        task = self.session.tasks.records[1]
        self.assertEqual(task.revision, "")
        self.assertEqual(task.supplements, ["First", "Left"])
        self.assertEqual([r["action"]["text"] for r in self.output("action")], ["Heading"])
        self.assert_task_binding_before_action(task.id)

    def assert_task_binding_before_action(self, task_id):
        (action,) = self.output("action")
        bindings = [
            event["resumed"]
            for event in self.events[: self.events.index(action)]
            if event["turn"] == action["turn"] and "resumed" in event
        ]
        self.assertEqual(bindings, [task_id])

    async def test_detail_continuation_binds_the_task_before_selecting(self):
        self.session.task_updates = True
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which column?")
        self.send("say", text="Underline Heading")
        await self.settle()
        item = self.session.tasks.records[1]
        self.assertEqual(item.status, "waiting")
        self.policy.ask.return_value = {"intent": "command", "constraint_check": "within"}
        self.policy.reason.return_value = plan("select_text", text="Heading")
        self.send("say", text="/detail Left")
        await asyncio.wait_for(self.action_ready.wait(), 1)
        self.assertEqual(item.supplements, ["Left"])
        self.assert_task_binding_before_action(item.id)

    async def test_verified_style_can_finish_a_checklist(self):
        self.policy.reason.return_value = Plan(
            alternatives=[
                {
                    "op": "select_text",
                    "text": "Heading",
                    "then": {"op": "style_text", "style": "bold", "enabled": True},
                }
            ],
            subgoals=["Make Heading bold"],
        )
        self.policy.ask.return_value = {"intent": "command", "progress": "done", "g1": "visible"}
        self.send("say", text="Make Heading bold")
        await self.settle()
        item = self.session.tasks.records[1]
        (selection,) = self.output("action")
        self.send("receipt", id=selection["id"], result="ok", info="Exact selection verified.")
        await self.settle()
        self.send("frame", app="a", window="scope", seq=2, image="selected")
        await self.settle()
        _, style = self.output("action")
        self.assertEqual(style["action"]["op"], "style_text")
        self.send("receipt", id=style["id"], result="ok", info="Style verified.")
        await self.settle()
        self.assertIsNone(item.completion)
        self.send("frame", app="a", window="scope", seq=3, image="formatted")
        await self.settle()
        self.assertEqual((item.status, item.completion), ("finished", "checklist"))

    async def test_resume_selects_a_literal_from_the_original_request(self):
        item = self.session.tasks.begin("Make Heading bold", self.session.frame)
        self.policy.reason.return_value = plan(
            "select_text", text="Heading", then={"op": "style_text", "style": "bold", "enabled": True}
        )
        self.send("say", text=f"/resume {item.id}")
        await self.settle()
        (proposal,) = self.output("action")
        self.assertEqual(proposal["action"]["text"], "Heading")
        self.assertEqual(proposal["action"]["then"]["style"], "bold")
        self.assertTrue(item.resumed)

    async def test_resume_only_accepts_the_latest_revision_for_exact_text(self):
        self.session.task_updates = True
        item = self.session.tasks.begin("Underline Heading", self.session.frame)
        self.send("takeover", serial=1)
        self.send("say", text="/revise Underline Summary")
        await self.settle()
        self.assertTrue(item.handoff)
        self.assertFalse(self.output("action"))
        self.assertEqual([r["revised"] for r in self.output("tasks") if "revised" in r], [item.id])
        self.send("frame", app="a", window="scope", seq=2, image="updated")
        self.policy.ask.return_value = {"progress": "remaining", "constraint_check": "within"}
        self.policy.reason.return_value = plan("select_text", text="Summary")
        self.send("say", text="/resume 1")
        await asyncio.wait_for(self.action_ready.wait(), 1)
        self.assertEqual([a["action"]["text"] for a in self.output("action")], ["Summary"])

    async def test_partial_revision_preserves_verified_original_literal(self):
        item = self.session.tasks.begin("Underline Summary", self.session.frame)
        self.session.task_updates = True
        self.policy.ask.return_value = {"literal_scope": "active", "constraint_check": "within"}
        self.policy.reason.return_value = plan(
            "select_text", text="Summary", then={"op": "style_text", "style": "bold", "enabled": True}
        )
        self.send("say", text="/revise Make it bold instead")
        await asyncio.wait_for(self.action_ready.wait(), 1)
        (proposal,) = self.output("action")
        self.assertEqual(proposal["literal_task"], item.id)
        self.assertEqual(proposal["action"]["text"], "Summary")
        self.assertEqual(
            self.policy.ask.await_args_list[-2].args[0]["revisions"], ["Make it bold instead"]
        )

    async def test_partial_revision_can_preserve_a_revised_literal(self):
        item = self.session.tasks.begin("Underline Heading", self.session.frame)
        item.amend("Select Summary instead", "")
        item.amend("In the second paragraph", "Footnote")
        self.session.task_updates = True
        self.policy.ask.return_value = {"literal_scope": "active", "constraint_check": "within"}
        self.policy.reason.return_value = plan("select_text", text="Summary")
        self.send("say", text="/resume 1")
        await asyncio.wait_for(self.action_ready.wait(), 1)
        (proposal,) = self.output("action")
        self.assertEqual(proposal["literal_task"], item.id)
        self.assertNotIn("Footnote", str(self.policy.ask.await_args_list[-2].args[0]))

    async def test_replaced_literal_is_denied_even_when_present_in_original(self):
        item = self.session.tasks.begin("Underline Heading", self.session.frame)
        item.amend("Select Summary instead", "")
        self.policy.ask.return_value = {"literal_scope": "reject"}
        self.policy.reason.return_value = plan("select_text", text="Heading")
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertIn("Exact text requires", self.output("error")[-1]["message"])

    async def test_resume_rejects_old_supplemental_screen_and_generated_literals(self):
        for literal in ("Heading", "Footnote", "first", "Resume", "Paused goal"):
            with self.subTest(literal=literal):
                item = self.session.tasks.begin("Underline Heading", self.session.frame)
                item.amend("Underline Summary", "Footnote")
                self.policy.reason.return_value = plan("select_text", text=literal)
                self.send("say", text=f"/resume {item.id}")
                await self.settle()
                self.assertFalse(self.output("action"))
                self.assertIn("Exact text requires", self.output("error")[-1]["message"])

    def interrupt_observed_edit(self):
        self.send("frame", app="a", window="scope", seq=2, image="filled", captured_at_ns=100)
        item = self.session.tasks.begin("Fill the form", self.session.frame)
        item.propose({"op": "fill"}, False)
        item.acknowledge(True)
        item.observed()
        self.session.tasks.interrupt(
            self.session.state, self.session.epoch, self.session.frame, manual=False
        )
        return item

    async def test_live_heartbeat_allows_read_only_resume_after_an_observed_edit(self):
        item = self.interrupt_observed_edit()
        self.send("frame", app="a", window="scope", seq=3, image="", captured_at_ns=120)
        self.policy.ask.return_value = {"progress": "done"}
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(item.status, "finished")
        self.assertEqual(self.policy.ask.await_args.args[2], "filled")
        self.policy.reason.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_auto_return_can_review_a_heartbeat_but_cannot_replay_an_edit(self):
        item = self.interrupt_observed_edit()
        self.session.tasks.automatic = True
        self.policy.reason.return_value = plan()
        self.policy.ask.return_value = {"progress": "unknown"}
        self.send("say", text="/new Read the title")
        await self.settle()
        self.send("frame", app="a", window="scope", seq=3, image="")
        await self.settle()
        self.policy.ask.assert_awaited_once()
        self.assertEqual(self.policy.ask.await_args.args[2], "filled")
        self.assertEqual(item.status, "paused")
        self.policy.reason.assert_awaited_once()
        self.assertFalse(self.output("action"))

    async def test_live_heartbeat_cannot_confirm_an_unobserved_edit(self):
        item = self.session.tasks.begin("Fill the form", self.session.frame)
        item.propose({"op": "fill"}, False)
        item.acknowledge(True)
        self.session.tasks.interrupt(
            self.session.state, self.session.epoch, self.session.frame, manual=False
        )
        self.send("frame", app="a", window="scope", seq=2, image="")
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(item.needs_review)
        self.assertIn("needs review", self.output("reply")[-1]["text"])
        self.policy.ask.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_live_heartbeat_cannot_bypass_manual_takeover(self):
        item = self.interrupt_observed_edit()
        self.send("takeover", serial=1)
        self.send("frame", app="a", window="scope", seq=3, image="", captured_at_ns=120)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(item.handoff)
        self.assertIn("fresh view", self.output("reply")[-1]["text"])
        self.policy.ask.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_resume_supplement_uses_original_goal_and_latest_view(self):
        started = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.policy.reason.side_effect = hold
        self.send("say", text="Summarize the budget")
        await asyncio.wait_for(started.wait(), 1)
        self.session.heard("start", "")
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = plan()
        self.policy.ask.side_effect = lambda state, questions: (
            {"interruption": "interrupt"}
            if "interruption" in questions
            else {"task_number": "implicit"}
            if "task_number" in questions
            else {"intent": "supplement_task"}
        )
        self.send("frame", app="a", window="scope", seq=2, image="updated")
        self.session.heard("final", "Figures are in euros")
        await self.settle()
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "updated")
        self.assertEqual(state["resumed_task"]["goal"], "Summarize the budget")
        self.assertIn("Figures are in euros", state["current_request"])
        intent_state, questions = self.policy.ask.await_args_list[-2].args[:2]
        self.assertEqual(intent_state["interrupted_task"]["goal"], "Summarize the budget")
        self.assertIn("supplement_task", questions["intent"]["criteria"])
        self.assertEqual(list(self.session.tasks.records), [1])

    async def test_task_nested_returns_prompt_and_automatic_unwind(self):
        self.session.task_updates = True
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which page?"}
        )
        for text in ("Check report", "/new Check calendar"):
            self.send("say", text=text)
            await self.settle()
        self.policy.reason.return_value = plan()
        self.send("say", text="/new Read header")
        await self.settle()
        self.assertIn("/resume 2", self.output("reply")[-1]["text"])
        self.assertEqual(self.output("tasks")[-1]["items"][0]["parent"], 2)
        self.send("say", text="/auto on")
        await self.settle()
        self.send("say", text="/resume 2")
        await self.settle()
        self.assertEqual(self.output("reply")[-1]["text"], "Which page?")
        self.send("say", text="Monday")
        await self.settle()
        self.assertEqual(self.session.tasks.records[2].status, "finished")
        self.assertEqual(self.session.tasks.current.id, 1)
        self.assertEqual(self.session.state.clarification["request"], "Check report")
        self.assertFalse(self.output("action"))

    async def test_takeover_keeps_typed_answers_with_the_question_until_explicit_handback(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which month?")
        self.send("say", text="Fill the report")
        await self.settle()
        self.send("takeover", serial=1)
        item = self.session.tasks.interrupted
        self.policy.reason.return_value = plan("click", x=0.4, y=0.5)
        self.send("say", text="January")
        await self.settle()
        self.assertEqual(list(self.session.tasks.records), [item.id])
        self.assertTrue(item.handoff)
        self.assertIsNone(self.session.tasks.current)
        self.assertFalse(self.output("action") or self.output("target_window"))
        self.assertIn("/resume 1", self.output("reply")[-1]["text"])
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(item.handoff)
        self.assertTrue(all("intent" in call.args[1] for call in self.policy.ask.await_args_list))
        self.assertFalse(any("progress" in call.args[1] for call in self.policy.ask.await_args_list))
        self.policy.ask.reset_mock()
        self.send("frame", app="a", window="scope", seq=2, image="manual")
        self.policy.ask.return_value = {"progress": "remaining", "constraint_check": "within"}
        self.send("say", text="/resume 1")
        await asyncio.wait_for(self.action_ready.wait(), 1)
        self.assertEqual(self.policy.ask.await_count, 2)
        self.assertIn("constraint_check", self.policy.ask.await_args.args[1])
        self.assertEqual(
            self.policy.ask.await_args_list[0].args[0]["checkpoint"]["details"], ["January"]
        )
        state = self.policy.reason.await_args.args[0]
        self.assertIn("January", state["current_request"])
        self.assertEqual(state["pending_question"]["question"], "Which month?")
        self.assertTrue(state["resumed_task"]["manual_handoff"])
        self.assertEqual(len(self.output("action")), 1)

    async def test_handoff_answer_cannot_follow_a_different_window_or_leak_into_new_task(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which page?")
        self.send("say", text="Update report")
        await self.settle()
        self.send("takeover", serial=1)
        self.send("frame", app="other", window="wrong", seq=2, image="other")
        self.send("say", text="Third")
        await self.settle()
        self.policy.reason.assert_awaited_once()
        self.assertTrue(self.session.tasks.interrupted.handoff)
        self.assertIn("original", self.output("reply")[-1]["text"])
        self.policy.reason.return_value = plan()
        self.send("say", text="/new Explain this page")
        await self.settle()
        state = self.policy.reason.await_args.args[0]
        self.assertNotIn("pending_question", state)
        self.assertNotIn("Third", str(state))
        self.assertTrue(self.session.tasks.records[1].handoff)
        self.assertFalse(self.output("action"))

    async def test_handback_rejects_a_modal_even_with_an_unchanged_image(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which page?")
        self.send("say", text="Update report")
        await self.settle()
        self.send("takeover", serial=1)
        self.send("frame", app="a", window="scope", seq=2, image="manual")
        self.send(
            "controls",
            window="scope",
            seq=self.session.frame.seq,
            items=[{"id": "c" * 16, "role": "AXButton", "label": "Dismiss", "modal": True}],
        )
        self.policy.ask.return_value = {"progress": "done"}
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(all("intent" in call.args[1] for call in self.policy.ask.await_args_list))
        self.policy.ask.reset_mock()
        self.assertTrue(self.session.tasks.records[1].handoff)

    async def test_handback_cannot_use_a_heartbeat_or_a_modal_appearing_during_review(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which page?")
        self.send("say", text="Update report")
        await self.settle()
        self.send("takeover", serial=1)
        self.send("frame", app="a", window="scope", seq=2, image="")
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(all("intent" in call.args[1] for call in self.policy.ask.await_args_list))
        self.policy.ask.reset_mock()
        self.assertTrue(self.session.tasks.interrupted.handoff)

        async def modal(*args):
            self.send(
                "controls",
                window="scope",
                seq=self.session.frame.seq,
                items=[{"id": "c" * 16, "role": "AXButton", "label": "Dismiss", "modal": True}],
            )
            return {"progress": "done"}

        self.policy.ask.side_effect = modal
        self.send("frame", app="a", window="scope", seq=3, image="current")
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.ask.assert_awaited_once()
        self.assertTrue(self.session.tasks.interrupted.handoff)
        self.assertFalse(self.output("action"))

    async def test_spoken_answer_is_retained_across_a_failed_handback_without_dispatch(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which month?")
        self.send("say", text="Update report")
        await self.settle()
        self.send("takeover", serial=1)
        self.policy.ask.side_effect = [
            {"intent": "command"},
            {"progress": "unknown"},
            {"progress": "done"},
        ]
        self.session.heard("start", "")
        self.session.heard("final", "January")
        await self.settle()
        self.assertTrue(self.session.tasks.interrupted.handoff)
        self.send("frame", app="a", window="scope", seq=2, image="current")
        for expected in ("paused", "finished"):
            self.send("say", text="/resume 1")
            await self.settle()
            self.assertEqual(self.session.tasks.records[1].status, expected)
            self.assertEqual(self.policy.ask.await_args.args[0]["checkpoint"]["details"], ["January"])
        self.policy.reason.assert_awaited_once()
        self.assertFalse(self.output("action"))

    async def test_manual_handoff_needs_new_frame_and_rechecks_completion(self):
        started = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.policy.reason.side_effect = hold
        self.send("say", text="Arrange columns")
        await asyncio.wait_for(started.wait(), 1)
        self.send("takeover", serial=1)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertIn("fresh", self.output("reply")[-1]["text"])
        self.policy.ask.assert_awaited_once()
        self.assertEqual(set(self.policy.ask.await_args.args[1]), {"intent"})
        self.send("frame", app="a", window="scope", seq=2, image="manual")
        self.policy.ask.return_value = {"progress": "done"}
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(self.policy.ask.await_args.args[2], "manual")
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertFalse(self.output("action"))

    async def test_restart_imports_only_selected_memory_once_without_effect_authority(self):
        note = {
            "key": "a" * 32,
            "goal": "Inspect totals",
            "steps": 5,
            "proposals": 2,
            "constraints": "Read only",
            "remaining": "Last row",
            "priority": "high",
        }
        self.session.task_updates = True
        self.send("control", mode="stop", epoch=2)
        for epoch in (3, 4):
            self.send("control", mode="start", epoch=epoch, control=True, saved=[note])
        (row,) = self.output("tasks")[-1]["items"]
        self.assertEqual((row["status"], row["steps"], row["bookmark"]), ("paused", 5, note["key"]))
        self.policy.ask.assert_not_awaited()
        self.policy.reason.assert_not_awaited()
        self.send("frame", epoch=4, app="a", window="new", seq=1, image="fresh")
        self.policy.reason.return_value = plan("click", x=0.3, y=0.3)
        self.send("say", epoch=4, text="/resume 1")
        await self.settle()
        state = self.policy.reason.await_args.args[0]
        self.assertIn("Inspect totals", state["current_request"])
        self.assertIn("Read only", state["current_request"])
        self.assertEqual(state["resumed_task"]["remaining_guidance"], "Last row")
        self.assertEqual(self.session.tasks.records[1].priority, "high")
        self.assertNotIn("click", state["available_ops"])
        self.assertFalse(self.output("action"))
        self.assertNotIn("Inspect totals", str(self.policy.metric.call_args_list))

    async def test_auto_return_after_background_speech_never_plans_the_ignored_words(self):
        self.session.cfg.runtime.speech_interruption = "immediate"
        started = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.send("say", text="/auto on")
        await self.settle()
        self.policy.reason.side_effect = hold
        self.send("say", text="Read the chart")
        await asyncio.wait_for(started.wait(), 1)
        self.session.heard("start", "")
        self.send("frame", app="a", window="scope", seq=2, image="latest")
        self.policy.ask.side_effect = [{"intent": "ignore"}, {"progress": "remaining"}]
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = plan()
        self.session.heard("final", "Unrelated conversation")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(self.policy.reason.await_count, 2)
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "latest")
        self.assertIn("Read the chart", state["current_request"])
        self.assertNotIn("Unrelated conversation", str(state))
        self.assertFalse(self.output("action"))
        self.send("control", epoch=2, mode="pause")
        self.send("control", epoch=3, mode="start")
        self.assertFalse(self.session.tasks.automatic)

    async def test_handoff_rejects_stale_reconciliation_and_accepts_only_explicit_return(self):
        started = asyncio.Event()
        pending = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await pending.wait()
            return {"progress": "remaining"}

        self.policy.reason.side_effect = hold
        self.send("say", text="Review the chart")
        await asyncio.wait_for(started.wait(), 1)
        self.send("takeover", serial=1)
        await self.settle()
        self.send("frame", app="a", window="scope", seq=2, image="edited")
        self.policy.ask.side_effect = hold
        started.clear()
        self.send("say", text="/resume 1")
        await asyncio.wait_for(started.wait(), 1)
        self.send("frame", app="a", window="scope", seq=3, image="changed again")
        pending.set()
        await self.settle()
        self.assertIn("View changed", self.output("reply")[-1]["text"])
        self.assertTrue(self.session.tasks.records[1].handoff)
        self.policy.ask.side_effect = [
            {"intent": "supplement_task"},
            {"task_number": "implicit"},
            {"intent": "handback_task"},
            {"task_number": "implicit"},
            {"progress": "remaining"},
        ]
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = plan()
        self.session.heard("start", "")
        self.session.heard("final", "The chart is in euros")
        await self.settle()
        self.assertEqual(self.policy.ask.await_count, 4)
        self.assertTrue(self.session.tasks.records[1].handoff)
        self.session.heard("start", "")
        self.session.heard("final", "I'm done, take over")
        await self.settle()
        state = self.policy.reason.await_args.args[0]
        self.assertTrue(state["resumed_task"]["manual_handoff"])
        self.assertIn("The chart is in euros", state["current_request"])
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertFalse(self.output("action"))

    async def start_sequence(self, more, review, *, second_x=0.8):
        first = Plan(alternatives=[{"op": "click", "x": 0.2, "y": 0.3}], more=more)
        first._goal = "sequence"
        self.policy.outline.return_value = OutcomeOutline(subgoals=["Show totals", "hide notes"])
        self.policy.reason.side_effect = [first, plan("click", x=second_x, y=0.3)]
        self.policy.ask.side_effect = [
            {"intent": "command"},
            review,
            {"progress": "done", "g1": "visible", "g2": "visible"},
        ]
        self.send("say", text="Show totals and hide notes")
        await self.settle()
        job = self.session.jobs["work"]
        (action,) = self.output("action")
        self.send("receipt", id=action["id"], result="ok")
        self.send("frame", app="a", window="scope", seq=2, image="totals")
        await self.settle()
        return job

    async def test_remaining_result_can_continue_after_a_terminal_sequence_step(self):
        job = await self.start_sequence(
            False, {"progress": "remaining", "g1": "visible", "g2": "remaining"}
        )
        self.policy.outline.assert_awaited_once()
        self.assertEqual(self.policy.reason.await_args.args[0]["task_plan"]["next"], 2)
        _, second = self.output("action")
        self.send("receipt", id=second["id"], result="ok")
        self.send("frame", app="a", window="scope", seq=3, image="both")
        await asyncio.wait_for(job, 2)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(self.session.tasks.records[1].status, "finished")

    async def test_continuation_after_a_terminal_step_cannot_repeat_the_same_click(self):
        job = await self.start_sequence(
            False, {"progress": "remaining", "g1": "visible", "g2": "remaining"}, second_x=0.2
        )
        with self.assertRaisesRegex(Rejected, "repeat an earlier operation"):
            await asyncio.wait_for(job, 2)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(len(self.output("action")), 1)
        self.assertNotEqual(self.session.tasks.records[1].status, "finished")

    async def test_unknown_result_stops_even_when_sequence_proposes_more(self):
        job = await self.start_sequence(
            True, {"progress": "unknown", "g1": "unknown", "g2": "remaining"}
        )
        await asyncio.wait_for(job, 2)
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual(self.session.tasks.records[1].status, "review")

    async def test_subgoals_require_independent_evidence_and_survive_resume(self):
        self.policy.reason.side_effect = [
            Plan(
                alternatives=[{"op": "click", "x": 0.2, "y": 0.3}],
                subgoals=["Show totals", "hide notes"],
                stages=[[1], [2]],
                focus=[1],
                more=True,
            ),
            Plan(alternatives=[{"op": "done"}], say="Both changes are visible."),
        ]
        self.policy.ask.side_effect = [
            {"intent": "command"},
            {"progress": "remaining", "g1": "visible", "g2": "remaining"},
        ]
        self.send("say", text="Show totals and hide notes")
        await self.settle()
        action = self.output("action")[0]
        self.send("receipt", id=action["id"], result="ok")
        self.send("frame", app="a", window="scope", seq=2, image="totals")
        await asyncio.wait_for(self.session.jobs["work"], 2)
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["task_plan"]["next"], 2)
        task = self.session.tasks.records[1]
        self.assertEqual(task.progress[0].outcomes, (1,))
        self.assertEqual(task.evidence[0].milestones, (1,))
        self.assertEqual(task.evidence[1].milestones, ())
        self.assertEqual(
            state["subgoals"],
            [
                {"title": "Show totals", "status": "visible"},
                {"title": "hide notes", "status": "remaining"},
            ],
        )
        self.assertEqual(self.policy.ask.await_count, 2)
        self.assertEqual(self.session.tasks.records[1].status, "review")
        self.assertNotIn("Both changes", str(self.output("reply")))
        self.send("say", text="/tasks 1")
        await self.settle()
        self.assertIn("1/2", self.output("reply")[-1]["text"])
        self.assertIn("remaining · hide notes", self.output("reply")[-1]["text"])
        self.send("frame", app="a", window="scope", seq=3, image="both results")
        self.policy.ask.side_effect = None
        self.policy.ask.return_value = {"progress": "done", "g1": "visible", "g2": "visible"}
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(self.policy.ask.await_count, 3)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(len(self.output("action")), 1)

    async def test_resume_keeps_only_the_current_steps_routine_verdict(self):
        self.session.settings = replace(self.session.settings, continuous=True)
        item = self.session.tasks.begin("Check the next page", self.session.frame)
        self.session.tasks.interrupt(self.session.state, 1, self.session.frame, manual=False)
        self.send("frame", app="a", window="scope", seq=2, image="fresh")

        def reviewed(proposal, *_):
            proposal._routine = proposal.alternatives[0]
            return proposal._routine

        self.policy.select.side_effect = reviewed
        self.send("say", text=f"/resume {item.id}")
        await self.settle()
        (action,) = self.output("action")
        self.assertTrue(item.resumed)
        self.assertTrue(action["routine"])
        self.assertNotIn("approval", action)

    async def test_resume_does_not_grant_an_unreviewed_step_routine_authority(self):
        self.session.settings = replace(self.session.settings, continuous=True)
        item = self.session.tasks.begin("Check the next page", self.session.frame)
        self.session.tasks.interrupt(self.session.state, 1, self.session.frame, manual=False)
        self.send("say", text=f"/resume {item.id}")
        await self.settle()
        (action,) = self.output("action")
        self.assertNotIn("routine", action)
        self.assertNotIn("approval", action)

    async def test_checklist_verifies_observed_gestures_without_enabling_resume(self):
        from doppio.core.workflows.checklist import review_checklist

        work = replace(self.session._work(), ui=Mock(turn=1))
        self.policy.ask.return_value = {"progress": "done", "g1": "visible", "g2": "visible"}
        for op in ("key", "canvas_text", "drag"):
            with self.subTest(operation=op):
                task = self.session.tasks.create("Show totals and hide notes", self.session.frame)
                task.set_subgoals(["Show totals", "hide notes"])
                task.propose({"op": op}, False)
                task.acknowledge(True)
                self.assertEqual(await review_checklist(work, task), "unknown")
                task.observed()
                self.assertEqual(await review_checklist(work, task), "done")
                self.assertTrue(task.needs_review)
        self.assertEqual(self.policy.ask.await_count, 3)

    async def test_checklist_cannot_certify_protected_or_unresolved_effects(self):
        from doppio.core.workflows.checklist import review_checklist

        for op, protected in (("key", True), ("send", False), ("click", False)):
            task = self.session.tasks.create("Show totals and hide notes", self.session.frame)
            task.set_subgoals(["Show totals", "hide notes"])
            task.propose({"op": op}, protected)
            task.acknowledge(op != "click")
            task.observed()
            task.propose({"op": "key"}, False)
            task.acknowledge(True)
            task.observed()
            self.assertEqual(
                await review_checklist(replace(self.session._work(), ui=Mock(turn=1)), task), "unknown"
            )
        self.policy.ask.assert_not_awaited()

    async def test_final_key_checks_the_changed_view_before_closing_the_checklist(self):
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "key", "key": "tab"}], subgoals=["Show totals", "hide notes"]
        )
        self.policy.ask.side_effect = [
            {"intent": "command"},
            {"progress": "done", "g1": "visible", "g2": "visible"},
        ]
        self.send("say", text="Show totals and hide notes")
        await self.settle()
        self.send("receipt", id=self.output("action")[0]["id"], result="ok")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "running")
        self.send("frame", app="a", window="scope", seq=2, image="new view")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(self.policy.ask.await_args.args[2], "new view")

    async def test_checklisted_fill_can_settle_before_readback_but_not_before_last_key(self):
        fields = [{"id": "a" * 16, "text": "May"}, {"id": "b" * 16, "text": "June"}]
        self.send(
            "controls",
            window="scope",
            seq=1,
            items=[
                {"id": entry["id"], "role": "AXEmptyField", "label": label}
                for entry, label in zip(fields, ("Start", "End"), strict=True)
            ],
        )
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "fill", "fields": fields}], subgoals=["Start May", "End June"]
        )
        self.policy.ask.side_effect = [
            {"intent": "command"},
            {"target": "plan", "scope": "other"},
            {"progress": "done", "g1": "visible", "g2": "visible"},
        ]
        self.send("say", text="Fill Start May and End June")
        await self.settle()
        self.send("frame", app="a", window="scope", seq=2, image="partial", captured_at_ns=90)
        self.send("frame", app="a", window="scope", seq=3, image="complete", captured_at_ns=120)
        self.send("frame", app="a", window="scope", seq=4, image="", captured_at_ns=140)
        self.assertEqual(self.policy.ask.await_count, 2)
        self.send("receipt", id=self.output("action")[0]["id"], result="ok", posted_at_ns=100)
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(self.policy.ask.await_args.args[2], "complete")
        self.assertEqual(len(self.output("action")), 1)

    async def test_checklisted_insert_ignores_a_partial_paint_and_heartbeat(self):
        self.send(
            "frame", app="com.google.Chrome", window="scope", seq=2, image="editor", captured_at_ns=50
        )
        field = {"id": "a" * 16, "role": "AXInsertField", "label": "Notes"}
        self.send("controls", window="scope", seq=2, items=[field])
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "insert", "id": field["id"], "text": "May and June"}],
            subgoals=["May", "June"],
        )
        self.policy.ask.side_effect = [
            {"intent": "command"},
            {"progress": "done", "g1": "visible", "g2": "visible"},
        ]
        self.send("say", text="Insert May and June")
        await self.settle()
        (action,) = self.output("action")
        self.send(
            "frame", app="com.google.Chrome", window="scope", seq=3, image="partial", captured_at_ns=99
        )
        self.send("receipt", id=action["id"], result="ok", posted_at_ns=100)
        self.send("frame", app="com.google.Chrome", window="scope", seq=4, image="", captured_at_ns=120)
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "running")
        self.send(
            "frame", app="com.google.Chrome", window="scope", seq=5, image="complete", captured_at_ns=130
        )
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(self.policy.ask.await_args.args[2], "complete")
        self.assertEqual(len(self.output("action")), 1)

    async def test_subgoals_final_fill_needs_a_new_view_after_receipt(self):
        fields = [
            {"id": "a" * 16, "text": "May"},
            {"id": "b" * 16, "text": "June"},
        ]
        self.send(
            "controls",
            window="scope",
            seq=1,
            items=[
                {"id": entry["id"], "role": "AXEmptyField", "label": label}
                for entry, label in zip(fields, ("Start", "End"), strict=True)
            ],
        )
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "fill", "fields": fields}], subgoals=["Start May", "End June"]
        )
        self.policy.ask.side_effect = [
            {"intent": "command"},
            {"target": "plan", "scope": "other"},
            {"progress": "done", "g1": "visible", "g2": "visible"},
        ]
        self.send("say", text="Fill Start May and End June")
        await self.settle()
        self.send("receipt", id=self.output("action")[0]["id"], result="ok")
        self.send("frame", app="a", window="scope", seq=2, image="")
        await self.settle()
        self.assertEqual(self.policy.ask.await_count, 2)  # Intent and initial control nomination only.
        self.assertEqual(self.session.tasks.records[1].status, "running")
        self.send("frame", app="a", window="scope", seq=3, image="filled form")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        evidence, questions, image = self.policy.ask.await_args.args
        self.assertEqual(image, "filled form")
        self.assertEqual(set(questions), {"progress", "g1", "g2"})
        self.assertNotIn(fields[0]["id"], str(evidence))
        self.assertEqual(self.policy.ask.await_count, 3)
        self.assertEqual(len(self.output("action")), 1)

    async def test_subgoals_bad_excerpts_cannot_become_a_plan(self):
        for excerpts in (["B", "A"], ["A", "A"], ["A", "invented"], ["A", " "], ["AB", "B"]):
            with self.subTest(excerpts=excerpts):
                self.policy.reason.return_value = Plan(
                    alternatives=[{"op": "click", "x": 0.5, "y": 0.5}], subgoals=excerpts
                )
                self.send("say", text="Apply AB")
                await self.settle()
                self.assertIn("do not match", self.output("error")[-1]["message"])
                self.assertFalse(self.output("action"))
                self.assertTrue(
                    all(set(c.args[1]) == {"intent"} for c in self.policy.ask.await_args_list)
                )
        self.send("say", text="/tasks 99")
        await self.settle()
        self.assertIn("Unknown task", self.output("reply")[-1]["text"])
        self.send("say", text="/tasks")
        await self.settle()
        self.assertNotIn("invented", self.output("reply")[-1]["text"])

    async def test_subgoals_disagreement_or_missing_vote_prevents_parent_return(self):
        self.send("say", text="/auto on")
        await self.settle()
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which sheet?")
        self.send("say", text="Inspect the workbook")
        await self.settle()
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "done"}], subgoals=["显示总计", "隐藏备注"], say="已完成"
        )
        self.policy.ask.return_value = {"progress": "done", "g1": "visible"}
        self.send("say", text="/new 显示总计并隐藏备注")
        await self.settle()
        self.assertEqual(self.session.tasks.records[2].status, "review")
        self.assertEqual(self.session.tasks.records[1].status, "paused")
        self.assertNotIn("已完成", str(self.output("reply")))
        self.send("say", text="/tasks 2")
        await self.settle()
        self.assertIn("unknown · 隐藏备注", self.output("reply")[-1]["text"])
        self.policy.ask.return_value = {"progress": "remaining", "g1": "visible", "g2": "visible"}
        self.send("say", text="/resume 2")
        await self.settle()
        self.assertIn("needs review", self.output("reply")[-1]["text"])
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertIsNone(self.session.tasks.current)
        self.assertFalse(self.output("action"))

    async def test_subgoals_discard_stale_and_cancelled_visual_results(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def pending(*args):
            if "intent" in args[1]:
                return {"intent": "command"}
            started.set()
            try:
                await release.wait()
            except asyncio.CancelledError:
                pass  # Simulate a provider that returns a late answer.
            return {"progress": "done", "g1": "visible", "g2": "visible"}

        self.policy.ask.side_effect = pending
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "done"}], subgoals=["Show totals", "hide notes"], say="All visible"
        )
        self.send("say", text="Show totals and hide notes")
        await asyncio.wait_for(started.wait(), 1)
        self.send("frame", app="a", window="scope", seq=2, image="changed")
        self.send("frame", app="a", window="scope", seq=3, image="first")
        release.set()
        await self.settle()
        self.assertIn("View changed", self.output("error")[-1]["message"])
        self.assertEqual(self.session.tasks.records[1].status, "paused")
        self.send("frame", app="a", window="scope", seq=4, image="newer")
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        started.clear()
        release.clear()
        self.send("say", text="Show totals and hide notes")
        await asyncio.wait_for(started.wait(), 1)
        self.send("say", text="/cancel 2")
        await self.settle()
        self.assertEqual(self.session.tasks.records[2].status, "cancelled")
        self.assertNotIn("All visible", str(self.output("reply")))
        self.send("say", text="/tasks 2")
        await self.settle()
        self.assertIn("unchecked · Show totals", self.output("reply")[-1]["text"])
        self.assertFalse(self.output("action"))

    async def test_subgoals_answer_rechecks_and_revision_retires_old_conditions(self):
        self.policy.reason.return_value = Plan(
            alternatives=[{"op": "ask"}], subgoals=["Show totals", "hide notes"], say="Which sheet?"
        )
        self.send("say", text="Show totals and hide notes")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "waiting")
        self.policy.ask.side_effect = [
            {"intent": "command"},
            {"progress": "remaining", "g1": "remaining", "g2": "visible"},
        ]
        self.policy.reason.return_value = plan()
        self.send("say", text="January")
        await self.settle()
        evidence = self.policy.ask.await_args.args[0]
        self.assertEqual(evidence["details"], ["January"])
        self.assertEqual(self.policy.reason.await_args.args[0]["subgoals"][1]["status"], "visible")
        self.assertEqual(self.session.tasks.records[1].status, "review")
        self.send("say", text="/revise Only show totals")
        await self.settle()
        self.assertNotIn("subgoals", self.policy.reason.await_args.args[0])
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(self.policy.ask.await_count, 3)
        self.assertFalse(self.output("action"))

    async def test_observed_checkpoint_replans_remaining_steps_and_blocks_replay(self):
        self.session.task_updates = True
        planning = asyncio.Event()
        click = {"op": "click", "x": 0.5, "y": 0.5}

        async def steps(*args, **kwargs):
            if not self.output("action"):
                return Plan.model_validate({"alternatives": [click], "more": True})
            planning.set()
            await asyncio.Event().wait()

        self.policy.reason.side_effect = steps
        self.send("say", text="Read the next page")
        await self.settle()
        action = self.output("action")[0]
        self.send("receipt", id=action["id"], result="ok")
        self.send("frame", app="a", window="scope", seq=2, image="next page")
        await asyncio.wait_for(planning.wait(), 2)
        self.send("say", text="/pause")
        await self.settle()
        row = self.output("tasks")[-1]["items"][0]
        self.assertTrue(row["resumable"])
        self.assertEqual(row["progress"], [{"step": 1, "operation": "click", "outcome": "observed"}])
        self.send("frame", app="a", window="scope", seq=3, image="current page")
        self.policy.ask.return_value = {"progress": "remaining"}
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = Plan.model_validate({"alternatives": [click]})
        self.send("say", text="/resume 1")
        await self.settle()
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "current page")
        self.assertEqual(state["resumed_task"]["progress"], row["progress"])
        self.assertEqual(len(self.output("action")), 1)
        self.assertIn("repeat", self.output("error")[-1]["message"].lower())

    async def test_failed_child_and_cancelled_parent_never_auto_return(self):
        self.send("say", text="/auto on")
        await self.settle()
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which account?"}
        )
        self.send("say", text="Inspect budget")
        await self.settle()
        self.policy.reason.return_value = plan("fail")
        self.send("say", text="/new Check dates")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "paused")
        self.assertEqual(self.session.tasks.records[2].status, "failed")
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which month?"}
        )
        self.send("say", text="/new Check dates")
        await self.settle()
        self.send("say", text="/cancel 1")
        await self.settle()
        self.policy.reason.return_value = plan()
        self.send("say", text="April")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "cancelled")
        self.assertEqual(self.session.tasks.records[3].status, "finished")
        self.assertIsNone(self.session.tasks.current)
        self.assertFalse(self.output("action"))

    async def test_clarification_does_not_replace_the_original_goal_on_resume(self):
        self.session.task_updates = True
        self.policy.reason.side_effect = [
            Plan(alternatives=[{"op": "ask"}], say="Which page?"),
            Plan(alternatives=[{"op": "ask"}], say="Which column?"),
        ]
        for text in ("Underline Heading", "First", "/pause", "/resume 1"):
            self.send("say", text=text)
            await self.settle()
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Reviewed")
        self.send("say", text="Left")
        await self.settle()
        task = self.session.tasks.records[1]
        self.assertEqual(task.revision, "")
        self.assertEqual(task.supplements, ["First", "Left"])
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["resumed_task"]["goal"], "Underline Heading")
        self.assertEqual(state["resumed_task"]["details"], ["First", "Left"])
        self.assertFalse(self.output("action"))

    async def test_resume_revision_cannot_turn_a_how_to_question_into_input(self):
        item = self.session.tasks.begin("Update the report", self.session.frame)
        self.send("say", text="/revise How do I update the report?")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertTrue(item.guidance_only)
        self.assertNotIn("click", self.policy.reason.await_args.args[0]["available_ops"])

    async def test_resume_keeps_reviewed_pixels_through_control_discovery(self):
        self.send("control", epoch=2, mode="start", control=True, continuous=True)
        app = "com.google.Chrome"
        self.send("frame", epoch=2, app=app, window="scope", seq=1, image="first")
        item = self.session.tasks.begin("Select the next page", self.session.frame)

        async def discover(*args, **kwargs):
            self.send("frame", epoch=2, app=app, window="scope", seq=2, image="different")

        self.session.desktop.visible_controls = AsyncMock(side_effect=discover)
        self.send("say", epoch=2, text="/resume 1")
        await self.settle()
        self.session.desktop.visible_controls.assert_awaited_once()
        self.policy.reason.assert_not_awaited()
        self.assertFalse(self.output("action"))
        self.assertEqual(item.status, "paused")

    async def test_resume_rejects_a_transient_repaint_during_planning(self):
        async def repaint(*args, **kwargs):
            self.send("frame", app="a", window="scope", seq=2, image="other")
            self.send("frame", app="a", window="scope", seq=3, image="first")
            return plan("click", x=0.2, y=0.3)

        item = self.session.tasks.begin("Select the next page", self.session.frame)
        self.policy.reason.side_effect = repaint
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertEqual(item.status, "paused")

    async def test_resume_rejects_a_dialog_that_appears_during_planning(self):
        async def show_modal(*args, **kwargs):
            self.send(
                "controls",
                window="scope",
                items=[{"id": "a" * 16, "label": "Confirm", "role": "AXButton", "modal": True}],
            )
            return plan("click", x=0.2, y=0.3)

        item = self.session.tasks.begin("Select the next page", self.session.frame)
        self.policy.reason.side_effect = show_modal
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(self.session.desktop.modal_active)
        self.assertFalse(self.output("action"))
        self.assertEqual(item.status, "paused")

    async def test_resume_cannot_finish_from_a_scan_that_failed_and_recovered(self):
        self.send("controls", window="scope", seq=1, items=[])
        item = self.session.tasks.begin("Inspect the chart", self.session.frame)

        async def recover_scan(*args, **kwargs):
            self.send("controls", window="scope", seq=1, items=[], incomplete=True)
            self.send("frame", app="a", window="scope", seq=2, image="")
            self.send("controls", window="scope", seq=2, items=[])
            return Plan(alternatives=[{"op": "done"}], say="Reviewed")

        self.policy.reason.side_effect = recover_scan
        self.send("say", text="/resume 1")
        await self.settle()
        self.policy.reason.assert_awaited_once()
        self.assertTrue(self.session.desktop.perception.snapshot().controls_complete)
        self.assertEqual(item.status, "paused")
        self.assertIsNone(item.completion)
        self.assertFalse(self.output("action") or self.output("reply"))

    async def test_resume_rechecks_the_view_after_the_speech_fence(self):
        async def repaint():
            self.send("frame", app="a", window="scope", seq=2, image="other")
            self.send("frame", app="a", window="scope", seq=3, image="first")

        item = self.session.tasks.begin("Select the next page", self.session.frame)
        self.session.desktop.before_input = repaint
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(self.session.frame.seq, 3)
        self.assertFalse(self.output("action"))
        self.assertEqual(item.status, "paused")

    async def test_resume_rejects_changed_controls_during_speech_wait_on_identical_pixels(self):
        self.send("controls", window="scope", seq=1, items=[])
        item = self.session.tasks.begin("Inspect the chart", self.session.frame)

        async def controls_changed():
            self.send(
                "controls",
                window="scope",
                seq=1,
                items=[{"id": "b" * 16, "label": "Chart", "role": "AXButton"}],
            )

        self.session.desktop.before_input = controls_changed
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(self.session.desktop.controls)
        self.assertEqual(item.status, "paused")
        self.assertFalse(self.output("action"))

    async def test_resume_uncertain_reply_keeps_question_and_never_acts(self):
        self.policy.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which month?")
        self.send("say", text="Fill the report")
        await self.settle()
        self.policy.reason.return_value = plan("click", x=0.1, y=0.2)
        self.policy.ask.side_effect = Uncertain("Ambiguous")
        for resumed in (False, True):
            if resumed:
                self.send("say", text="/resume 1")
                await self.settle()
            self.assertEqual(self.session.tasks.current.resumed, resumed)
            self.session.heard("start", "")
            self.session.heard("final", "Maybe")
            await self.settle()
            self.assertFalse(self.output("action"))
            self.assertEqual(self.session.tasks.current.status, "waiting")
            self.assertEqual(self.session.tasks.current.supplements, [])
            self.assertEqual(self.output("reply")[-1]["text"], "Which month?")
            self.policy.reason.assert_awaited_once()

    async def test_resume_takeover_during_detached_review_requires_new_capture(self):
        started = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        item = self.interrupt_observed_edit()
        self.send("say", text="/pause")
        await self.settle()
        self.send("frame", app="a", window="scope", seq=3, image="third", captured_at_ns=120)
        self.policy.ask.side_effect = hold
        self.send("say", text="/resume 1")
        await asyncio.wait_for(started.wait(), 1)
        self.send("takeover", serial=1)
        await self.settle()
        self.policy.ask.side_effect = None
        self.policy.ask.return_value = {"progress": "done"}
        self.send("frame", app="a", window="scope", seq=4, image="", captured_at_ns=130)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(item.handoff)
        self.assertEqual(item.status, "paused")
        self.policy.ask.assert_awaited_once()
        self.assertIn("fresh view", self.output("reply")[-1]["text"])
        self.send("frame", app="a", window="scope", seq=5, image="third", captured_at_ns=140)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(item.status, "finished")
        self.assertFalse(self.output("action"))

    async def test_takeover_new_command_drops_the_old_tasks_memory(self):
        item = self.session.tasks.begin("Update the report", self.session.frame)
        self.session.state.memory = "Report context"
        self.send("takeover", serial=1)
        self.policy.reason.return_value = plan()
        self.send("say", text="Describe this chart")
        await self.settle()
        self.assertEqual(item.summary, "Report context")
        self.assertEqual(self.policy.reason.await_args.args[0]["memory"], "")

    async def test_watch_requires_visual_decisions(self):
        self.session.cfg.decision.images = False
        self.send("control", epoch=2, mode="start", proactive=True, control=True)
        self.send("frame", epoch=2, app="a", window="scope", seq=1, image="waiting")
        self.send("say", epoch=2, text="/watch Download finished")
        await self.settle()
        self.assertFalse(self.session.tasks.records)
        self.assertIn("Visual", self.output("reply")[-1]["text"])

    async def test_watch_ignores_an_expired_visual_result(self):
        frame = self.session.frame
        item = self.session.tasks.create("Download finished", frame, watch=True)
        self.policy.ask.return_value = {"w0": "yes"}
        with patch("doppio.core.evidence.time") as clock:
            clock.monotonic.side_effect = [frame.received, frame.received + 13]
            await self.session.scheduler.start(
                "work", review_pending(self.session._work(), self.session.tasks, frame, [])
            )
        self.policy.ask.assert_awaited_once()
        self.assertEqual(item.status, "watching")
        self.assertFalse(self.output("reply"))

    async def test_typed_revision_is_bound_to_the_view_through_planning(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await release.wait()
            return plan("click", x=0.2, y=0.3)

        self.policy.reason.side_effect = hold
        self.send("say", text="Select the next page")
        await asyncio.wait_for(started.wait(), 1)
        self.send("say", text="/pause")
        await self.settle()
        started.clear()
        self.send("say", text="/revise Select the last page instead")
        await asyncio.wait_for(started.wait(), 1)
        self.send("frame", app="a", window="scope", seq=2, image="repaint")
        release.set()
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertEqual(self.session.tasks.records[1].status, "paused")
        self.assertIn("view changed", self.output("error")[-1]["message"].lower())
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = plan()
        self.send("say", text="/detail There are three pages")
        await self.settle()
        state = self.policy.reason.await_args.args[0]
        self.assertIn("Select the last page instead", state["current_request"])
        self.assertIn("There are three pages", state["current_request"])

    async def test_saved_clarification_stays_guidance_only_on_the_bound_surface(self):
        saved = {"key": "b" * 32, "goal": "Inspect page", "steps": 2, "proposals": 0}
        self.send("control", epoch=2, mode="start", control=True, saved=[saved])
        self.send("frame", epoch=2, app="a", window="scope", seq=1, image="document")
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which section?"}
        )
        self.send("say", epoch=2, text="/resume 1")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "waiting")
        self.send("frame", epoch=2, app="b", window="other", seq=2, image="other")
        self.send("say", epoch=2, text="Third")
        await self.settle()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.send("frame", epoch=2, app="a", window="scope", seq=3, image="document")
        self.policy.reason.return_value = plan()
        self.send("say", epoch=2, text="Third")
        await self.settle()
        state = self.policy.reason.await_args.args[0]
        self.assertEqual(state["pending_question"]["question"], "Which section?")
        self.assertIn("Third", state["current_request"])
        self.assertNotIn("click", state["available_ops"])
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertFalse(self.output("action") or self.output("target_window"))

    async def test_auto_return_uncertain_view_never_resumes_parent(self):
        started = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.send("say", text="/auto on")
        await self.settle()
        self.policy.reason.side_effect = hold
        self.send("say", text="Review new entries")
        await asyncio.wait_for(started.wait(), 1)
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = plan()
        self.policy.ask.return_value = {"progress": "unknown"}
        self.send("say", text="/new Read the clock")
        await self.settle()
        self.send("frame", app="a", window="scope", seq=2, image="later")
        await self.settle()
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(self.session.tasks.records[1].status, "paused")
        self.assertEqual(self.session.tasks.records[2].status, "finished")
        self.assertIn("review", self.output("reply")[-1]["text"])
        self.assertFalse(self.output("action"))

    async def test_task_insert_and_resume_restore_only_the_original_question(self):
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which sheet?", "memory": "Check totals"}
        )
        self.send("say", text="Review the workbook")
        await self.settle()
        self.policy.reason.return_value = plan()
        self.send("say", text="/new Explain this icon")
        await self.settle()
        self.assertNotIn("pending_question", self.policy.reason.await_args.args[0])
        self.assertEqual(self.policy.reason.await_args.args[0]["memory"], "")
        self.send("say", text="/tasks")
        await self.settle()
        listing = self.output("reply")[-1]["text"]
        self.assertIn("#1 paused", listing)
        self.assertIn("#2 finished", listing)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertIn("Which sheet?", self.output("reply")[-1]["text"])
        self.send("say", text="April")
        await self.settle()
        snapshot = self.policy.reason.await_args.args[0]
        self.assertEqual(snapshot["pending_question"]["request"], "Review the workbook")
        self.assertEqual(snapshot["memory"], "Check totals")
        self.assertEqual(snapshot["resumed_task"]["details"], ["April"])
        self.assertNotIn("Explain this icon", str(snapshot))
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertEqual(len(self.session.tasks.records), 2)

    async def test_task_pause_replans_on_current_view_and_rejects_another_window(self):
        started = asyncio.Event()

        async def blocked(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.policy.reason.side_effect = blocked
        self.send("say", text="Describe the chart")
        await asyncio.wait_for(started.wait(), 1)
        self.send("say", text="/pause")
        await self.settle()
        self.assertFalse(self.session.pending)
        self.policy.reason.side_effect = None
        self.policy.reason.return_value = plan()
        self.send("frame", app="b", window="other", seq=2, image="elsewhere")
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.send("frame", app="a", window="scope", seq=3, image="latest")
        self.send("say", text="/resume 1")
        await self.settle()
        state, image = self.policy.reason.await_args.args[:2]
        self.assertEqual(image, "latest")
        self.assertEqual(state["resumed_task"]["goal"], "Describe the chart")
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertFalse(self.output("action"))

    async def test_task_panel_matches_only_the_live_receipt_and_clears_on_cancel(self):
        self.assertFalse(self.output("tasks"))
        self.session.task_updates = True
        self.send("say", text="Click next " + "x" * 100)
        await self.settle()
        token = self.output("action")[0]["id"]
        row = self.output("tasks")[-1]["items"][0]
        self.assertEqual(len(row["title"]), 72)
        self.assertEqual((row["steps"], row["proposals"], row["receipt"]), (1, 1, "pending"))
        self.send("receipt", id="unknown", result="ok")
        self.assertEqual(self.output("tasks")[-1]["items"][0], row)
        self.send("receipt", id=token, result="ok", info="private receipt")
        self.send("receipt", id=token, result="Declined or expired")
        self.assertEqual(self.output("tasks")[-1]["items"][0]["receipt"], "acknowledged")
        self.send("takeover", serial=1)
        self.assertEqual(self.output("tasks")[-1]["items"][0]["status"], "review")
        self.send("cancel")
        self.assertEqual(self.output("tasks")[-1]["items"], [])
        for value in (token, "private receipt", "scope", "first", "x" * 73):
            self.assertNotIn(value, str(self.output("tasks")))

    async def test_task_interruption_never_replays_a_pending_effect(self):
        self.session.task_updates = True
        self.send("say", text="Click next")
        await self.settle()
        first = self.output("action")[0]
        self.session.heard("start", "")
        self.policy.ask.side_effect = [{"intent": "pause_task"}, {"task_number": "implicit"}]
        self.session.heard("final", "Pause this task")
        await self.settle()
        self.send("receipt", id=first["id"], result="ok")
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(len(self.output("action")), 1)
        self.assertIn("review", self.output("reply")[-1]["text"].lower())
        self.assertEqual(self.output("tasks")[-1]["items"][0]["receipt"], "unconfirmed")
        self.assertFalse(self.session.pending)
        self.send("say", text="/cancel 1")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "cancelled")
        self.send("cancel")
        self.assertFalse(self.session.tasks.records)

    async def test_task_watches_are_independent_and_reject_stale_evidence(self):
        self.send("say", text="/watch Download finished")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertIn("Proactive", self.output("reply")[-1]["text"])
        self.session.cfg.runtime.proactive_seconds = 0.01
        self.send("control", epoch=2, mode="start", proactive=True, control=True)
        self.send("frame", epoch=2, app="a", window="scope", seq=1, image="waiting")
        for condition in ("Download finished", "Error dialog"):
            self.send("say", epoch=2, text="/watch " + condition)
            await self.settle()
        started = asyncio.Event()
        release = asyncio.Event()
        fresh = asyncio.Event()

        async def observe(state, questions, image):
            started.set()
            await release.wait()
            if image == "new":
                fresh.set()
            return {
                key: "yes" if image == "old" or index == 1 else "no"
                for index, key in enumerate(questions)
            }

        self.policy.ask.side_effect = observe
        self.send("frame", epoch=2, app="a", window="scope", seq=2, image="old")
        await asyncio.wait_for(started.wait(), 1)
        self.send("frame", epoch=2, app="a", window="scope", seq=3, image="new")
        release.set()
        await asyncio.wait_for(fresh.wait(), 1)
        await self.settle()
        self.assertEqual(
            [r.status for r in self.session.tasks.records.values()], ["watching", "finished"]
        )
        self.assertFalse(self.output("action"))
        self.policy.reason.assert_not_awaited()
        self.send("control", epoch=3, mode="stop")
        self.assertFalse(self.session.tasks.records)

    async def test_task_list_distinguishes_failure_budget_and_ambiguous_resume(self):
        self.policy.reason.return_value = plan("fail")
        self.send("say", text="First")
        await self.settle()
        self.session.cfg.runtime.max_steps = 1
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "overlay", "clear": True, "marks": []}], "more": True}
        )
        self.send("say", text="Second")
        await self.settle()
        self.policy.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which file?"}
        )
        for text in ("Third", "/new Fourth", "/pause", "/tasks"):
            self.send("say", text=text)
            await self.settle()
        summary = self.output("reply")[-1]["text"]
        for expected in ("#1 failed", "#2 failed", "#3 paused", "#4 paused"):
            self.assertIn(expected, summary)
        self.policy.reason.reset_mock()
        self.session.heard("start", "")
        self.policy.ask.side_effect = [{"intent": "resume_task"}, {"task_number": "implicit"}]
        self.session.heard("final", "Continue")
        await self.settle()
        self.assertIn("number", self.output("reply")[-1]["text"])
        self.policy.reason.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_task_spoken_revision_and_cancellation_target_only_interrupted_work(self):
        self.session.cfg.runtime.speech_interruption = "immediate"
        started = asyncio.Event()

        async def hold(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.policy.reason.side_effect = hold
        self.send("say", text="Review the document")
        await asyncio.wait_for(started.wait(), 1)
        self.session.heard("start", "")
        started.clear()
        self.policy.ask.side_effect = [{"intent": "revise_task"}, {"task_number": "implicit"}]
        self.session.heard("partial", "Only the title")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "paused")
        self.session.heard("final", "Only the title")
        await asyncio.wait_for(started.wait(), 1)
        self.assertEqual(self.session.tasks.records[1].revision, "Only the title")
        self.assertEqual(self.session.tasks.records[1].status, "running")
        self.session.heard("start", "")
        self.policy.ask.side_effect = [{"intent": "cancel"}, {"task_number": "implicit"}]
        self.session.heard("final", "Cancel this task")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "cancelled")
        self.assertEqual(len(self.session.tasks.records), 1)
        self.assertFalse(self.output("action"))

    async def test_task_watch_checks_static_window_once_and_does_not_survive_pause(self):
        self.session.cfg.runtime.proactive_seconds = 0.01
        self.send("control", epoch=2, mode="start", proactive=True)
        checked = asyncio.Event()
        alerted = asyncio.Event()

        async def guidance(*args, **kwargs):
            checked.set()
            return plan()

        async def observe(state, questions, image):
            self.assertEqual(image, "stable")
            alerted.set()
            return {"w0": "yes"}

        self.policy.reason.side_effect = guidance
        self.policy.ask.side_effect = observe
        self.send("frame", epoch=2, app="a", window="scope", seq=1, image="stable")
        await asyncio.wait_for(checked.wait(), 1)
        self.send("say", epoch=2, text="/watch Check status")
        await asyncio.wait_for(alerted.wait(), 1)
        await self.settle()
        self.assertIn("#1 finished", self.output("reply")[-1]["text"])
        self.send("say", epoch=2, text="/watch New alert")
        await self.settle()
        self.send("control", epoch=3, mode="pause")
        self.assertEqual(self.session.tasks.records[2].status, "cancelled")
        self.assertNotIn("observe", self.session.jobs)
        self.assertFalse(self.output("action"))

    async def test_task_history_is_bounded_without_evicting_watches(self):
        self.send("control", epoch=2, mode="start", proactive=True)
        self.send("frame", epoch=2, app="a", window="scope", seq=1, image="same")
        self.policy.reason.return_value = plan()
        for i in range(5):
            self.send("say", epoch=2, text=f"/watch Condition {i}")
            await self.settle()
        self.assertIn("Four watches", self.output("reply")[-1]["text"])
        for i in range(18):
            self.send("say", epoch=2, text=f"Describe chart {i}")
            await self.settle()
        tasks = self.session.tasks.records
        self.assertEqual(len(tasks), 16)
        self.assertEqual([t.id for t in tasks.values() if t.status == "watching"], [1, 2, 3, 4])
        self.assertNotIn(5, tasks)
        self.assertEqual(tasks[22].goal, "Describe chart 17")
        self.assertNotIn("Condition", str(self.policy.metric.call_args_list))

    async def test_new_during_routing_preserves_the_typed_parent(self):
        routing = asyncio.Event()

        async def hold(*args, **kwargs):
            routing.set()
            await asyncio.Event().wait()

        self.policy.ask.side_effect = hold
        self.send("say", text="Review the report")
        await asyncio.wait_for(routing.wait(), 1)
        self.policy.ask.side_effect = None
        self.policy.reason.return_value = plan()
        self.send("say", text="/new Read the title")
        await self.settle()
        parent, child = self.session.tasks.records.values()
        self.assertEqual((parent.goal, parent.status), ("Review the report", "paused"))
        self.assertEqual(parent.target, ("a", "scope", None))
        self.assertEqual((child.goal, child.parent), ("Read the title", parent.id))
        self.assertEqual(self.session.tasks.offered, parent.id)
        self.assertFalse(self.output("action"))

    async def test_task_resume_during_routing_requires_new_review_for_original_goal(self):
        self.send("control", epoch=2, mode="start", control=True, continuous=True)
        self.send("frame", epoch=2, app="a", window="scope", seq=1, image="first")
        routing = asyncio.Event()

        async def hold(*args, **kwargs):
            routing.set()
            await asyncio.Event().wait()

        self.policy.ask.side_effect = hold
        self.send("say", epoch=2, text="Open Preview")
        await asyncio.wait_for(routing.wait(), 1)
        self.send("say", epoch=2, text="/pause")
        await self.settle()
        self.policy.ask.side_effect = None
        self.policy.reason.return_value = plan("open", target="preview")
        self.send("say", epoch=2, text="/resume 1")
        await self.settle()
        proposed, state, _ = self.policy.select.await_args.args
        self.assertIn("Open Preview", state["current_request"])
        self.assertNotIn("send", state["available_ops"])
        self.assertEqual(proposed.alternatives[0].op, "open")
        (action,) = self.output("action")
        self.assertEqual(action["action"], {"op": "open", "target": "preview"})
        self.send("receipt", epoch=2, id=action["id"], result="ok")
        await self.settle()
        self.assertEqual(self.session.tasks.records[1].status, "finished")

    async def test_queue_commands_stay_local_and_start_only_one_eligible_goal(self):
        self.session.task_updates = True
        for text in (
            "/queue Read chart",
            "/queue Read totals",
            "/priority 2 high",
            "/after 2 1",
            "/resume 2",
        ):
            self.send("say", text=text)
            await self.settle()
        self.policy.ask.assert_not_awaited()
        self.policy.reason.assert_not_awaited()
        self.assertIn("#1 paused", self.output("reply")[-1]["text"])
        self.assertFalse(self.output("tasks")[-1]["items"][0]["resumable"])
        self.policy.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Reviewed.")
        self.send("say", text="/next")
        await self.settle()
        self.assertEqual(self.policy.reason.await_args.args[0]["resumed_task"]["goal"], "Read chart")
        self.assertEqual([t.status for t in self.session.tasks.records.values()], ["finished", "paused"])
        self.assertTrue(self.output("tasks")[-1]["items"][0]["resumable"])
        self.policy.reason.assert_awaited_once()
        self.assertFalse(self.output("action"))
