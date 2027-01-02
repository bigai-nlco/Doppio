"""The live writer alone owns an action while the operator answers a question."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.runtime import LiveSession as Session
from tests.test_backend import config


class ConfirmationTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.policy = AsyncMock()
        self.policy.metric = Mock()
        self.policy.config = config()
        voice = Mock()

        async def recognize(queue, emit, **kwargs):
            await asyncio.Future()

        async def synthesize(text):
            yield b"\x01\x00" * 40
            await asyncio.Future()

        voice.synthesize = Mock(side_effect=synthesize)
        voice.recognize = recognize
        self.s = Session(self.policy, self.events.append, voice=voice)
        self.addAsyncCleanup(self.s.close)
        self.s.accept(
            dict(
                event="control",
                mode="start",
                epoch=1,
                control=True,
                continuous=True,
                mic=True,
                voice=True,
            )
        )
        self.s.heard("ready", "")
        self.s.accept(dict(event="frame", epoch=1, app="test", window="A", seq=1, image="pixels"))
        self.job = self.s.start(
            "work",
            self.s.desktop.dispatch({"op": "key", "key": "u", "modifiers": ["cmd"]}, self.s.frame),
        )
        await asyncio.sleep(0)
        (self.token,) = self.s.pending
        self.turn = self.s.turn
        self.request = dict(
            event="confirmation",
            epoch=1,
            turn=self.turn,
            id=self.token,
            phase="ask",
            question="Should I change this selection?",
        )
        self.s.run = AsyncMock()

    def output(self, kind):
        return [event for event in self.events if event["event"] == kind]

    def phase(self, phase):
        self.s.accept(dict(event="confirmation", epoch=1, turn=self.turn, id=self.token, phase=phase))

    async def test_one_fresh_mic_commit_preserves_receipt_and_stops_audio(self):
        self.s.accept(self.request)
        await asyncio.sleep(0)
        self.assertEqual(self.output("pcm")[0]["confirmation"], self.token)
        self.s.heard("final", "no onset")
        self.assertFalse(self.output("confirmation_text"))
        self.s.heard("start", "")
        self.assertEqual(self.output("confirmation_onset")[0]["id"], self.token)
        self.assertIn("tts", self.s.jobs)
        self.assertEqual(self.output("playback")[-1]["phase"], "pause")
        self.s.heard("partial", "partial answer")
        self.assertNotIn("intent", self.s.jobs)
        self.assertFalse(self.output("confirmation_text"))
        self.s.heard("final", "first answer")
        self.s.heard("final", "second answer")
        self.assertEqual(
            self.output("confirmation_text"),
            [
                dict(
                    event="confirmation_text",
                    id=self.token,
                    text="first answer",
                    turn=self.turn,
                    epoch=1,
                )
            ],
        )
        self.assertFalse(self.output("utterance"))
        self.assertNotIn("first answer", repr(self.s.confirmation))
        self.assertEqual(self.turn, self.s.turn)
        self.phase("close")
        self.assertIsNone(self.s.confirmation)
        self.s.run.assert_not_called()
        self.assertFalse(self.job.done())
        self.s.accept(dict(event="receipt", epoch=1, id=self.token, result="ok", info="one"))
        self.assertEqual(await self.job, "one")

    async def test_ordinary_speech_keeps_pending_until_intent(self):
        self.s.heard("start", "")
        self.s.accept(self.request)
        self.assertIsNone(self.s.confirmation)
        self.assertTrue(self.s.pending)
        self.policy.ask.return_value = {"intent": "command", "task_effect": "replace"}
        self.s.heard("final", "next")
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertFalse(self.s.pending)
        self.s.run.assert_awaited_once_with("next", "speech", ("command", None, None))
