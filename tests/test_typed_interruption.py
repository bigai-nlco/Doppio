"""Typed submissions and the paired client's same-turn barrier."""

import asyncio
import json
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

from doppio.runtime import Session
from tests.test_backend import config

TYPED_HOLD = json.loads(Path("protocol/fixtures/scenarios.json").read_text())["typed_hold"]


class TypedInterruption(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.model = AsyncMock()
        self.model.config = config()
        self.model.metric = Mock()
        self.s = Session(self.model, self.events.append)
        self.addAsyncCleanup(self.s.close)
        self.s.accept(dict(event="control", epoch=1, mode="start", control=True))
        self.s.accept(dict(event="frame", epoch=1, seq=1, window="A", app="Test", image="abc"))
        self.s.run = AsyncMock()
        self.work = self.s.start("work", asyncio.Event().wait())
        self.turn = self.s.turn

    def submit(self, vote, serial=7):
        self.model.ask.return_value = {"interruption": vote}
        self.s.accept(dict(event="say", epoch=1, text="Test", submission=serial))
        return self.s.jobs["interruption"]

    async def test_same_turn_acknowledgement(self):
        case = TYPED_HOLD
        await self.submit("backchannel", case["submission"])
        self.assertEqual([e for e in self.events if "playback" in e], case["events"])
        self.assertFalse(self.work.done())
        self.assertEqual(self.turn, self.s.turn)
        self.s.run.assert_not_called()
        self.assertEqual(self.model.ask.await_args.args[0]["source"], "typed")

    async def test_mute_only_discards_audio(self):
        speaker = self.s.start("tts", asyncio.Event().wait())
        await self.submit("mute")
        await asyncio.sleep(0)
        self.assertTrue(speaker.cancelled())
        self.assertFalse(self.work.done())
        self.assertEqual(self.events[-1]["playback"], "discard")

    async def test_redirect_keeps_provenance(self):
        await self.submit("interrupt")
        await asyncio.sleep(0)
        self.assertTrue(self.work.cancelled())
        self.s.run.assert_awaited_once_with("Test", "typed")
        self.assertEqual(
            [e["submission"] for e in self.events if e["event"] == "invalidate" and "submission" in e],
            [7],
        )
        self.assertFalse(any(e["event"] == "utterance" for e in self.events))

    async def test_superseded_decision_cannot_release_another_submission(self):
        async def delayed(*args):
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return {"interruption": "backchannel"}

        self.model.ask.side_effect = delayed
        decision = self.submit("backchannel")
        await asyncio.sleep(0)
        self.s.accept(dict(event="say", epoch=1, text="Next", submission=8))
        await decision
        self.assertTrue(self.work.cancelled())
        self.assertFalse(any(e.get("playback") == "resume" for e in self.events))
        self.assertEqual([e for e in self.events if e["event"] == "invalidate"][-1]["submission"], 8)

    async def test_timeout_does_not_release_pending_dispatch(self):
        self.s.start("work", self.s.desktop.dispatch({"op": "key", "key": "left"}, self.s.frame))
        self.submit("backchannel")
        self.s._expire_hold()
        await asyncio.sleep(0)
        self.assertFalse(any(e["event"] == "action" for e in self.events))
        self.assertEqual(self.events[-1]["event"], "error")

    async def test_changed_frame_blocks_resume(self):
        decision = self.submit("backchannel")
        self.s.accept(dict(event="frame", epoch=1, seq=2, window="A", app="Test", image="xyz"))
        await decision
        self.assertTrue(self.work.cancelled())
        self.assertFalse(any(e.get("playback") == "resume" for e in self.events))
