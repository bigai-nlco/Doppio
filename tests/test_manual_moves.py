"""Closed-set direction selection, independent board evidence and one-shot dispatch."""

import asyncio
import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from doppio.core.intent import classify
from doppio.core.workflows.context import Work
from doppio.core.workflows.delegation import anchors, current_board, delegate, manual_move
from doppio.domain.actions import Play
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import BoardNotPosted, MissingTarget, Rejected, UnverifiedReaction
from doppio.domain.events import Control, WindowEntry
from doppio.providers.desktop import DesktopModels
from doppio.services.intent import IntentCache
from doppio.services.jobs import Jobs
from doppio.services.voice import VoiceInput
from tests.test_backend import config


class ShortTurnHints(unittest.IsolatedAsyncioTestCase):
    async def test_return_to_same_surface_cannot_reuse_a_prediction(self):
        self.intents.prepare("Left")
        await self.jobs.active["intent"]
        self.assertTrue(self.intents.short_turn("Left"))
        self.desktop.frame = replace(self.frame, seq=3, surface_seq=3)
        self.assertFalse(self.intents.short_turn("Left"))
        self.models.ask.return_value = {"intent": "right"}
        intent, _ = await self.intents.resolve("Left", "speech")
        self.assertEqual(intent, "right")
        self.assertEqual(self.models.ask.await_count, 2)

    async def asyncSetUp(self):
        self.jobs = Jobs(Mock())
        self.addAsyncCleanup(self.jobs.close)
        self.models = AsyncMock()
        self.models.ask.return_value = {"intent": "left"}
        key = "a" * 16
        self.frame = Frame(1, "one", "browser", "image", time.monotonic(), target=key)
        self.desktop = Mock(
            frame=self.frame, windows=(WindowEntry(key=key, name="Browser", front=True),)
        )
        self.state = Conversation(delegation="play", play_until=time.monotonic() + 30)
        self.intents = IntentCache(self.models, self.state, self.jobs, Mock(), True, self.desktop)
        self.voice = VoiceInput(Mock(), Mock(), self.intents, Mock(), Mock())

    async def test_speculation_can_only_shorten_the_exact_current_turn(self):
        self.voice.heard("start", "")
        self.voice.heard("partial", "Left")
        self.assertFalse(self.intents.short_turn("Left"))
        await self.jobs.active["intent"]
        self.assertTrue(self.intents.short_turn("Left"))
        self.assertFalse(self.intents.short_turn("Right"))
        self.state.clarification = {"request": "Move", "question": "Which field?"}
        self.assertFalse(self.intents.short_turn("Left"))
        self.state.clarification = None
        for changes in ({"foreground": False}, {"window": "two"}, {"target": "b" * 16}):
            self.desktop.frame = replace(self.frame, **changes)
            self.assertFalse(self.intents.short_turn("Left"))
        self.desktop.frame = self.frame
        self.state.play_until = time.monotonic() - 1
        self.assertFalse(self.intents.short_turn("Left"))
        self.voice.submit.assert_not_called()
        self.desktop.dispatch.assert_not_called()

    async def test_previous_navigation_does_not_slow_a_standalone_direction(self):
        self.intents.route_applications = True
        self.state.delegation = ""
        self.state.memory = "A new round was requested. Wait for directions."
        self.desktop.service = "other"
        self.desktop.controls = []
        self.desktop.editor = False
        intent, _ = await self.intents.resolve("Left", "typed")
        self.assertEqual(intent, "left")
        self.assertEqual(self.models.ask.await_count, 1)
        self.assertIn("left", self.models.ask.await_args.args[1]["intent"]["criteria"])
        self.desktop.controls = [{"role": "AXFocusedField"}]
        self.models.ask.return_value = {"routing": "general", "window": "w0", "visibility": "inspect"}
        self.assertEqual((await self.intents.resolve("Left", "typed"))[0], "command")
        self.assertNotIn("intent", self.models.ask.await_args.args[1])

    async def test_resume_and_typed_supersession_discard_the_ready_hint(self):
        self.voice.heard("start", "")
        self.voice.heard("partial", "Left")
        await self.jobs.active["intent"]
        self.assertTrue(self.intents.short_turn("Left"))
        self.voice.heard("resume", "")
        self.assertFalse(self.intents.short_turn("Left"))
        self.voice.heard("partial", "go left")
        await self.jobs.active["intent"]
        self.assertFalse(self.intents.short_turn("go left"))
        self.voice.supersede()
        self.voice.heard("final", "go left")
        self.voice.submit.assert_not_called()
        self.desktop.dispatch.assert_not_called()

    async def test_a_replaced_microphone_cannot_consume_the_next_prediction(self):
        ready = asyncio.Event()
        hints = []

        async def recognize(queue, emit, *, short_turn):
            hints.append(short_turn)
            ready.set()
            await asyncio.Event().wait()

        self.models.recognize.side_effect = recognize
        self.jobs.start("asr", self.voice.receive(self.models))
        await asyncio.wait_for(ready.wait(), 1)
        self.voice.reset()
        self.voice.heard("start", "")
        self.voice.heard("partial", "Left")
        await self.jobs.active["intent"]
        self.assertTrue(self.intents.short_turn("Left"))
        self.assertFalse(hints[0]("Left"))
        self.assertEqual((await self.intents.resolve("Left", "speech"))[0], "left")
        self.assertFalse(self.intents.short_turn("Left"))
        self.models.ask.assert_awaited_once()


class ManualMoves(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.frame = Frame(1, "one", "com.google.Chrome", "image", time.monotonic())
        self.desktop = Mock(
            frame=self.frame,
            editor=False,
            timed_input=False,
            service="other",
            controls=[{"id": i, "role": "AXButton"} for i in ("a", "b", "c")],
        )
        self.desktop.dispatch = AsyncMock()
        self.desktop.settle = AsyncMock()
        self.desktop.next_frame = AsyncMock(return_value=replace(self.frame, seq=2))
        self.desktop.visible_controls = AsyncMock()
        self.work = Work(
            AsyncMock(),
            self.desktop,
            Mock(),
            Conversation(),
            Settings.start(
                Control(event="control", epoch=1, mode="start", control=True, continuous=True)
            ),
            True,
            "",
            5,
            time.monotonic(),
        )
        self.work.models.ask.return_value = {"board": "ready"}

    def active(self):
        self.work.state.delegation = "play"
        self.work.state.play_until = time.monotonic() + 5

    def proposals(self):
        return [c.args[0] for c in self.desktop.dispatch.await_args_list]

    async def test_only_an_explicit_before_post_rejection_can_refresh_the_same_key(self):
        self.active()
        self.desktop.dispatch.side_effect = [BoardNotPosted(), "ok"]
        await manual_move(self.work, "up", "typed")
        self.assertEqual([p["direction"] for p in self.proposals()], ["up", "up"])
        self.assertEqual(self.desktop.dispatch.await_args.args[1].seq, 2)
        self.desktop.metric.assert_any_call("manual_move", 1)
        self.work.ui.emit.assert_called_once_with("status", message="Thinking…")
        self.desktop.dispatch.reset_mock()
        self.desktop.dispatch.side_effect = Rejected("Unknown delivery")
        with self.assertRaises(Rejected):
            await manual_move(self.work, "up", "typed")
        self.desktop.dispatch.assert_awaited_once()

    async def test_board_refresh_does_not_carry_permission_to_a_different_view(self):
        self.active()
        self.desktop.dispatch.side_effect = BoardNotPosted()
        self.desktop.next_frame.return_value = replace(self.frame, seq=2, window="other")
        with self.assertRaises(Rejected):
            await manual_move(self.work, "left", "speech")
        self.desktop.dispatch.assert_awaited_once()

    async def test_ordered_list_survives_blocked_edge_without_retry_or_autoplay(self):
        self.desktop.timed_input = True

        async def each_frame(before, *, pace, response_budget):
            self.assertEqual(pace, 0.12)
            self.desktop.frame = replace(before, seq=before.seq + 1)
            raise UnverifiedReaction()

        self.desktop.settle.side_effect = each_frame
        action = Play(op="play", directions=["up", "up", "right", "down"], interval_ms=120)
        await delegate(self.work, action, self.frame, routine=True)
        self.assertEqual([p["direction"] for p in self.proposals()[1:]], action.directions)
        self.assertFalse(self.proposals()[0]["autonomous"])
        self.work.models.ask.assert_not_called()
        self.work.ui.reply.assert_not_called()

    async def test_finite_list_stops_at_first_withdrawal_of_authority(self):
        action = Play(op="play", directions=["left", "right", "down"])
        for failure in ("cancel", "stalled", "stale", "focus", "editor"):
            with self.subTest(failure=failure):
                self.desktop.dispatch.reset_mock()
                self.desktop.editor = False
                self.desktop.frame = self.frame
                self.desktop.timed_input = True

                async def interrupted(before, *, failure=failure, **kwargs):
                    if failure == "cancel":
                        raise asyncio.CancelledError()
                    if failure == "editor":
                        self.desktop.editor = True
                        self.desktop.frame = replace(before, seq=3)
                    if failure == "focus":
                        self.desktop.frame = replace(before, seq=3, window="other")
                    if failure == "stale":
                        self.desktop.frame = replace(before, seq=3, image="changed", captured_at_ns=1)
                    raise UnverifiedReaction()

                self.desktop.settle.side_effect = interrupted
                expected = {"cancel": asyncio.CancelledError, "editor": MissingTarget}.get(
                    failure, Rejected
                )
                with self.assertRaises(expected):
                    await delegate(self.work, action, self.frame, routine=True)
                self.assertEqual([p["op"] for p in self.proposals()], ["play", "move"])

    async def test_first_move_separates_direction_from_visual_check_and_never_autoplays(self):
        await manual_move(self.work, "up", "speech")
        state, questions, image = self.work.models.ask.await_args.args
        self.assertEqual(set(questions), {"board"})
        self.assertNotIn("request", state)
        self.assertEqual(image, self.frame.image)
        first, key = self.proposals()
        self.assertEqual(first["directions"], ["up"])
        self.assertFalse(first["autonomous"])
        self.assertEqual(key, {"op": "move", "direction": "up"})
        self.assertTrue(self.desktop.dispatch.await_args_list[0].kwargs["routine"])
        await manual_move(self.work, "right", "typed")
        self.assertEqual(len(self.proposals()), 3)
        self.assertEqual(self.proposals()[-1], {"op": "move", "direction": "right"})
        self.work.models.ask.assert_awaited_once()
        self.work.ui.reply.assert_not_called()

    async def test_missing_board_is_resolved_by_terra_but_active_obstruction_is_final(self):
        gateway = DesktopModels(config(), Mock())
        gateway._decision = AsyncMock()
        gateway._reasoning = AsyncMock()
        gateway._decision.ask.return_value = {"board": "none"}
        gateway._reasoning.resolve.return_value = {"board": "ready"}
        work = replace(self.work, models=gateway)
        await manual_move(work, "left", "speech")
        gateway._reasoning.resolve.assert_awaited_once()
        work.state.play_until = time.monotonic() - 1
        gateway._decision.ask.return_value = {"board": "blocked"}
        with self.assertRaises(MissingTarget):
            await manual_move(work, "left", "speech")
        self.assertFalse(work.state.delegation)
        self.assertEqual(len(self.proposals()), 2)
        gateway._reasoning.resolve.assert_awaited_once()

    async def test_page_refresh_needs_two_current_chrome_controls_and_no_input_fields(self):
        prior = anchors(self.desktop.controls)
        self.desktop.frame = replace(self.frame, seq=5, image="animation")
        self.assertIs(await current_board(self.work, self.frame, prior), self.desktop.frame)
        self.desktop.controls.append({"role": "AXInsertField", "id": "d"})
        with self.assertRaises(Rejected):
            await current_board(self.work, self.frame, prior)
        self.desktop.controls = self.desktop.controls[:1]
        with self.assertRaises(Rejected):
            await current_board(self.work, self.frame, prior)
        self.desktop.frame = replace(self.frame, seq=8, window="two")
        with self.assertRaises(Rejected):
            await current_board(self.work, self.frame, prior)
        self.desktop.frame = self.frame
        with self.assertRaises(Rejected):
            await current_board(self.work, replace(self.frame, received=time.monotonic() - 9), prior)

    async def test_no_keys_for_background_editor_unconfirmed_board_or_interrupted_acquisition(self):
        self.desktop.frame = replace(self.frame, foreground=False)
        with self.assertRaises(MissingTarget):
            await manual_move(self.work, "right", "typed")
        self.desktop.frame = self.frame
        self.active()
        self.desktop.editor = True
        with self.assertRaises(MissingTarget):
            await manual_move(self.work, "up", "speech")
        self.assertFalse(self.work.state.delegation)
        self.desktop.editor = False
        self.work.models.ask.return_value = {"board": "none"}
        with self.assertRaises(MissingTarget):
            await manual_move(self.work, "down", "typed")
        self.assertEqual(self.proposals(), [])
        self.work.models.ask.return_value = {"board": "ready"}
        self.desktop.next_frame.side_effect = asyncio.CancelledError
        with self.assertRaises(asyncio.CancelledError):
            await manual_move(self.work, "down", "typed")
        self.assertEqual([p["op"] for p in self.proposals()], ["play"])
        self.assertFalse(self.work.state.delegation)

    async def test_one_manual_input_per_request_even_if_blocked_or_untimed(self):
        self.active()
        self.desktop.timed_input = True
        for i, (outcome, image) in enumerate(
            [("manual_unchanged", "image"), ("manual_unconfirmed", "new")]
        ):

            async def no_clock(*args, i=i, image=image, **kwargs):
                self.desktop.frame = replace(self.frame, seq=i + 2, image=image)
                raise UnverifiedReaction()

            self.desktop.settle.side_effect = no_clock
            await manual_move(self.work, "left", "typed")
            self.desktop.metric.assert_any_call(outcome, 1)
        self.desktop.settle.side_effect = UnverifiedReaction()
        with self.assertRaises(Rejected):
            await manual_move(self.work, "down", "speech")
        self.assertFalse(self.work.state.delegation)
        self.assertEqual(len(self.proposals()), 3)
        self.work.ui.reply.assert_not_called()

    async def test_an_explanation_is_never_classified_as_a_standalone_key(self):
        self.work.models.ask.return_value = {"intent": "command", "routing": "general"}
        intent = await classify(
            self.work.models, "What does Left mean?", "speech", "", True, [], continuous=True
        )
        self.assertEqual(intent, "command")
        questions = self.work.models.ask.await_args.args[1]
        self.assertNotIn("left", questions["intent"]["criteria"])

    async def test_editor_navigation_does_not_offer_game_moves_on_cold_start(self):
        self.work.models.ask.return_value = {"intent": "command", "routing": "general"}
        for text in ("Go back one frame", "按左方向键，退回一帧", "scroll down five lines"):
            with self.subTest(text=text):
                intent = await classify(self.work.models, text, "speech", "", False, [], continuous=True)
                self.assertEqual(intent, "command")
                questions = self.work.models.ask.await_args.args[1]
                self.assertNotIn("left", questions["intent"]["criteria"])
