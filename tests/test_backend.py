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
from doppio.domain.actions import Plan
from doppio.domain.capabilities import available
from doppio.domain.decisions import Rejected, Uncertain
from doppio.domain.events import MESSAGES
from doppio.providers.gateway import Models
from doppio.providers.http import read_json
from doppio.runtime import Session, describe
from doppio.services.jobs import Jobs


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
        self.policy.config = config()
        self.policy.metric = Mock()
        self.policy.reason.return_value = plan("click", x=0.5, y=0.5)
        self.policy.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.session = Session(self.policy, self.events.append)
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
        self.policy.ask.return_value = {"intent": "command"}
        self.send("say", text="Find me a shirt")
        await self.settle()
        self.assertTrue(self.output("question"))
        self.assertFalse(self.output("action"))
        self.send(
            "controls", window="scope", items=[{"id": "a" * 16, "label": "Blue", "role": "AXButton"}]
        )
        self.policy.reason.return_value = plan("search", query="blue shirt")
        self.session.heard("start", "")
        self.session.heard("final", "Blue")
        await self.settle()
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

    async def test_unknown_target_stops_without_operational_question(self):
        self.policy.select.side_effect = Uncertain("uncertain")
        self.send("say", text="Open that one")
        await self.settle()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertEqual(len(self.output("reply")), 1)
        self.assertFalse(self.output("question") or self.output("error"))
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
