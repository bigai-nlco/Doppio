"""Decision latency, partial answers, and cancellation at the fallback boundary."""

import json
import unittest
from unittest.mock import AsyncMock, Mock, patch

from doppio.core.live.intent import classify
from doppio.core.live.shortcuts import DirectChoices
from doppio.core.live.windows import WindowRoute
from doppio.domain.context import Frame
from doppio.domain.decisions import Rejected, question
from doppio.domain.events import WindowEntry
from doppio.providers.choices import Abstained
from doppio.providers.live import LiveModels as DesktopModels
from doppio.providers.live_responses import Responses
from tests.test_backend import config


class ReasoningEscalation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gateway = DesktopModels(config(), Mock())
        self.gateway._decision = AsyncMock()
        self.gateway._reasoning = AsyncMock()
        self.questions = {
            "pick": question("Which?", {"a0": "Visible button", "none": "No target"}),
            "check_a0": question("Safe?", {"allow": "Safe", "deny": "Unsafe"}),
        }

    async def test_chat_discards_window_and_direct_votes_without_resolving_them(self):
        entry = WindowEntry(key="a" * 16, name="Studio", front=True)
        frame = Frame(1, "w", "studio", "private image", 1, target=entry.key)
        route = WindowRoute.snapshot(frame, (entry,), None)
        text = "Can you hear me?"
        direct = DirectChoices(frame, {"d0": "chrome"}, None)
        self.gateway._decision.ask.side_effect = Abstained(
            {"intent": "chat", "routing": "launch", "direct_target": "d0", "direct_scope": "single"}
        )
        intent = await classify(
            self.gateway, text, "speech", "", False, [], continuous=True, windows=route, direct=direct
        )
        self.assertEqual(intent, "chat")
        _, questions, *_ = self.gateway._decision.ask.await_args.args
        self.assertIn("window", questions)
        self.assertIn("direct_target", questions)
        choices = questions["intent"]["criteria"]
        self.assertIn("greetings", choices["chat"])
        self.assertNotIn("greeting", choices)
        self.assertFalse(route.choice)
        self.assertIsNone(direct.action)
        self.gateway._reasoning.resolve.assert_not_awaited()

    async def test_chat_accepts_only_a_bounded_text_reply(self):
        client = Responses(Mock(), config().reasoning, 8, Mock())
        with patch.object(Responses, "_json", new_callable=AsyncMock) as generate:
            generate.return_value = '{"reply":" Hello. "}'
            self.assertEqual(await client.chat({"current_request": "Hi"}), "Hello.")
            _, request, image, *_ = generate.await_args.args
            self.assertIn("JSON", request)
            self.assertFalse(image)
            self.assertNotIn("available_ops", request)
            for bad in (
                "not json",
                '{"reply":" "}',
                '{"reply":false}',
                '{"alternatives":[{"op":"done"}]}',
                '{"reply":"private","op":"send"}',
                json.dumps({"reply": "x" * 501}),
            ):
                generate.return_value = bad
                with self.assertRaises(Rejected) as error:
                    await client.chat({})
                self.assertNotIn("private", str(error.exception))

    async def test_json_mode_explicit_in_user_message(self):
        fake = Mock()
        fake._json = AsyncMock(return_value='{"pick":"none"}')
        await Responses.resolve(fake, {}, self.questions, "", "jpg")
        self.assertIn("JSON", fake._json.await_args.args[1])
        self.assertEqual(
            fake._json.await_args.kwargs["choices"],
            {key: list(spec["criteria"]) for key, spec in self.questions.items()},
        )
