"""The live writer alone owns an action while the operator answers a question."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.runtime import Session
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
        self.assertNotIn("tts", self.s.jobs)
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

    async def test_selective_speech_leaves_confirmation_to_native_writer(self):
        self.s.cfg.runtime.speech_interruption = "selective"
        self.s.accept(self.request)
        self.s.heard("start", "")
        self.s.heard("final", "yes")
        await asyncio.sleep(0)
        self.assertEqual(self.output("confirmation_text")[0]["id"], self.token)
        self.assertFalse(self.job.done())
        self.policy.ask.assert_not_called()
        self.s.run.assert_not_called()

    async def test_redirect_supersedes_input_once_as_speech(self):
        self.s.accept(self.request)
        self.s.heard("start", "")
        self.s.heard("final", "change the style instead")
        self.phase("redirect")
        self.phase("redirect")
        await asyncio.sleep(0)
        self.s.run.assert_awaited_once_with("change the style instead", "speech")
        self.assertIsNone(self.s.confirmation)
        self.assertFalse(self.s.pending)
        self.assertTrue(self.job.cancelled())
        self.assertEqual(len(self.output("action")), 1)

    async def test_old_questions_and_unmatched_receipts_have_no_authority(self):
        for changes in ({"epoch": 2}, {"turn": self.turn + 1}, {"id": "unrelated"}):
            self.s.accept(self.request | changes)
        self.assertIsNone(self.s.confirmation)
        self.s.accept(self.request)
        self.s.accept(dict(event="receipt", epoch=1, id="unrelated", result="ok"))
        self.assertIsNotNone(self.s.confirmation)
        self.s.heard("start", "")
        self.s.accept(dict(event="receipt", epoch=1, id=self.token, result="Declined or expired"))
        self.assertIsNone(self.s.confirmation)
        self.s.heard("final", "late answer")
        self.s.accept(self.request)
        await asyncio.sleep(0)
        self.assertIsNone(self.s.confirmation)
        self.assertFalse(self.output("confirmation_text"))
        self.s.run.assert_not_called()

    async def test_typed_correction_discards_in_flight_voice(self):
        self.s.accept(self.request)
        self.s.heard("start", "")
        self.s.accept(dict(event="say", epoch=1, text="different instruction"))
        self.s.heard("final", "late answer")
        await asyncio.sleep(0)
        self.assertFalse(self.output("confirmation_text"))
        self.s.run.assert_awaited_once_with("different instruction", "typed")
        self.assertFalse(self.s.pending)

    async def test_takeover_and_new_view_revoke_authority(self):
        self.s.accept(self.request)
        self.s.heard("start", "")
        self.s.accept(dict(event="takeover", epoch=1, serial=1))
        self.s.accept(self.request)
        self.assertIsNone(self.s.confirmation)
        self.assertFalse(self.s.pending)
        self.assertFalse(self.output("confirmation_text"))

    async def test_rearm_and_empty_utterance_do_not_dispatch(self):
        self.s.accept(self.request)
        self.s.heard("start", "")
        self.s.heard("final", "")
        self.s.heard("start", "")
        self.s.heard("final", "yes")
        self.phase("close")
        self.s.accept(self.request)
        self.s.heard("start", "")
        self.s.heard("final", "取消")
        self.assertEqual([e["text"] for e in self.output("confirmation_text")], ["yes", "取消"])
        self.s.accept(dict(event="cancel", epoch=1))
        self.assertFalse(self.s.pending)
        self.s.run.assert_not_called()

    async def test_same_effect_rearms_without_speaking_or_execing_twice(self):
        self.s.accept(self.request)
        await asyncio.sleep(0)
        self.phase("close")
        self.s.accept(self.request)
        await asyncio.sleep(0)
        self.assertEqual(len(self.output("pcm")), 1)
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual(self.s.confirmation.id, self.token)
        self.assertFalse(self.output("confirmation_text"))

    async def test_ordinary_speech_still_revokes_immediately(self):
        self.s.heard("start", "")
        self.s.accept(self.request)
        self.assertIsNone(self.s.confirmation)
        self.assertFalse(self.s.pending)
        self.s.heard("final", "next")
        await asyncio.sleep(0)
        self.s.run.assert_awaited_once_with("next", "speech")
