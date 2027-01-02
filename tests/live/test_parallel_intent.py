"""Offline controller contracts. No live endpoints or desktop writer."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.domain.decisions import InvalidPlan
from doppio.providers.live import LiveModels as DesktopModels
from doppio.providers.live_responses import Responses
from doppio.runtime import LiveSession as Session
from tests.test_backend import config, plan

BUTTON = {"id": "a" * 16, "role": "AXButton", "label": "Next"}
STEP = {"source": "typed", "current_request": "Move to the next page.", "continuous": True}


class ProposalChecks(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.models = DesktopModels(config(), Mock())
        self.models._decision = AsyncMock()
        self.models._reasoning = AsyncMock()

    async def proposed(self, op="key", **fields):
        self.models._reasoning.reason.return_value = plan(op, **fields)
        return await self.models.reason(STEP)

    async def test_completed_invalid_output_is_classified_without_echoing_it(self):
        provider = Mock()
        provider._json = AsyncMock(return_value='{"alternatives":[{"op":"private-invalid"}]}')
        with self.assertRaises(InvalidPlan) as invalid:
            await Responses.reason(provider, STEP)
        self.assertNotIn("private-invalid", str(invalid.exception))
        provider.metric.assert_any_call("plan_invalid_operation", 1)
        provider.metric.assert_called_with("invalid_plan", 1)


class BatchedIntent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.reason.return_value = plan("done")
        self.models.select.side_effect = lambda p, *_: p.alternatives[0]
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, continuous=True, apps=["preview", "photobooth"])
        self.send("frame", app="example", window="w", seq=1, image="pixels")
        self.send("controls", window="w", seq=1, items=[BUTTON])

    def send(self, event, **fields):
        self.session.accept({"event": event, "epoch": 1, **fields})

    async def output(self):
        for _ in range(8):
            await asyncio.sleep(0)
        return [e for e in self.events if e["event"] == "action"]

    async def test_speech_chat_uses_only_conversation_context_and_no_actions(self):
        self.models.ask.side_effect = [
            {"intent": "chat", "routing": "launch", "direct_target": "d0", "direct_scope": "single"},
            {"useful": "yes", "safe": "allow"},
            {"intent": "chat"},
            {"useful": "yes", "safe": "allow"},
        ]
        self.models.chat.side_effect = ["Yes.", "I received your speech."]
        self.session.state.memory = "unrelated private document"
        self.session.heard("ready", "")
        self.session.heard("final", "Can you hear me?")
        self.assertFalse(await self.output())
        (state,) = self.models.chat.await_args.args
        self.assertFalse({"available_ops", "app", "memory", "recent_operations"} & state.keys())
        self.assertNotIn("pixels", str(state))
        review, questions, image, _ = self.models.ask.await_args.args
        self.assertIn("input_receipt", review)
        self.assertFalse(image)
        self.assertEqual(set(questions), {"useful", "safe"})
        self.session.heard("final", "How do you know?")
        self.assertFalse(await self.output())
        self.assertEqual(self.models.chat.await_args.args[0]["recent_chat"][0]["assistant"], "Yes.")
        self.models.reason.assert_not_awaited()
        self.models.select.assert_not_awaited()
        self.models.metric.assert_any_call("intent_chat", 1)
        self.assertEqual(
            [e["text"] for e in self.events if e["event"] == "reply"],
            ["Yes.", "I received your speech."],
        )
        self.session.state.forget()
        self.assertFalse(self.session.state.chat)

    async def test_interrupt_drops_even_a_late_chat_reply(self):
        started = asyncio.Event()

        async def late(*args, **kwargs):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return "Superseded reply"

        self.models.ask.return_value = {"intent": "chat"}
        self.models.chat.side_effect = late
        self.session.heard("final", "Good morning")
        await asyncio.wait_for(started.wait(), 1)
        self.session.heard("start", "")
        self.assertFalse(await self.output())
        self.models.ask.assert_awaited_once()
        self.assertFalse(any(e["event"] == "reply" for e in self.events))
        self.assertFalse(self.session.state.chat)

    async def test_chat_denial_cannot_fall_through_to_planning(self):
        self.models.ask.side_effect = [{"intent": "chat"}, {"useful": "yes", "safe": "deny"}]
        self.models.chat.return_value = "Unverified effect."
        self.session.heard("final", "Hello there")
        self.assertFalse(await self.output())
        self.assertFalse(any(e["event"] == "reply" for e in self.events))
        self.assertFalse(self.session.state.chat)
        self.models.reason.assert_not_awaited()

    async def test_greeting_with_task_can_still_launch_on_a_command_vote(self):
        self.models.ask.return_value = dict(
            intent="command", routing="launch", direct_target="d0", direct_scope="single"
        )
        self.session.heard("final", "Hello, open Preview")
        (action,) = await self.output()
        self.assertEqual(action["action"], {"op": "open", "target": "preview"})
        self.models.chat.assert_not_awaited()

    async def test_navigation_format_correction_never_uploads_unrelated_pixels(self):
        self.models.ask.return_value = dict(intent="command", routing="navigate")
        self.models.reason.side_effect = [InvalidPlan(), InvalidPlan()]
        self.send("say", text="Search the public web for trees")
        self.assertFalse(await self.output())
        self.assertEqual(self.models.reason.await_count, 2)
        self.assertTrue(self.models.reason.await_args.args[0]["correct_plan_format"])
        self.assertTrue(all(not call.args[1] for call in self.models.reason.await_args_list))
        self.models.select.assert_not_called()
