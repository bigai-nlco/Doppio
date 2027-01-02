import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

import yaml

from doppio.actions import Plan
from doppio.config import Config
from doppio.runtime import LiveSession as Session


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with open("config/credentials.example.yaml") as f:
            self.config = Config.model_validate(yaml.safe_load(f))
        self.models = AsyncMock()
        self.models.config = self.config
        self.models.metric = Mock()
        self.models.select.side_effect = lambda p, state, image: p.alternatives[0]
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "key", "key": "left"}]}
        )
        self.events = []
        self.session = Session(self.models, self.events.append)

    async def asyncSetUp(self):
        self.send("control", mode="start", control=True)
        self.send("frame", app="Test", window="A", seq=1, image="abc")
        self.addAsyncCleanup(self.session.close)

    def send(self, event, epoch=1, **fields):
        self.session.accept(dict(event=event, epoch=epoch, **fields))

    def actions(self):
        return [m for m in self.events if m["event"] == "action"]

    async def settle(self):
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def test_only_newest_frame_can_ground(self):
        for seq in (2, 8, 3, 7):
            self.send("frame", app="test", seq=seq, window="A", image=str(seq))
        self.assertEqual(self.session.frame.image, "8")
        self.send("say", text="left")
        await self.settle()
        self.assertEqual(self.actions()[0]["seq"], 8)
        self.session.heard("start", "")
        self.assertTrue(self.session.pending)
        self.send("receipt", id=self.actions()[0]["id"], result="ok")
        await self.settle()
        self.assertEqual(len(self.session.history), 1)

    async def test_voice_onset_holds_speech_and_preserves_pending_input(self):
        self.send("say", text="left")
        await self.settle()
        speaker = self.session.start("tts", asyncio.sleep(120))
        self.session.heard("start", "")
        await self.settle()
        self.assertFalse(speaker.done())
        self.assertTrue(self.session.pending)
        self.assertFalse(self.session.interruptions.playing.is_set())
        self.assertTrue(self.session.active)

    async def test_new_speech_replaces_pending_input_and_preserves_context(self):
        self.models.ask.return_value = {"intent": "command"}
        self.session.heard("start", "")
        self.session.heard("final", "move left")
        await self.settle()
        first = self.actions()[0]
        self.session.heard("start", "")
        self.assertTrue(self.session.pending)
        self.models.ask.return_value = {"intent": "command", "task_effect": "amend"}
        self.session.heard("partial", "stop")
        self.session.heard("resume", "")
        self.session.heard("partial", "actually move right")
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "key", "key": "right"}]}
        )
        self.session.heard("final", "actually move right")
        await self.session.jobs[self.session.microphone.intents.job]
        await self.settle()
        self.send("receipt", id=first["id"], result="ok")
        actions = self.actions()
        self.assertEqual([m["action"]["key"] for m in actions], ["left", "right"])
        self.assertGreater(actions[1]["turn"], first["turn"])
        self.assertFalse(self.session.history)
        commits = [m for m in self.events if m["event"] == "utterance"]
        self.assertEqual([m["text"] for m in commits], ["move left", "actually move right"])
        self.assertEqual([m["turn"] for m in commits], [m["turn"] for m in actions])
        snapshot = self.models.reason.await_args.args[0]
        old, new = snapshot["recent_user_spans"]
        self.assertEqual(new["text"], "actually move right")
        self.assertTrue(old["interrupted"] and old["unconfirmed_operation"])
        self.send("receipt", id=actions[1]["id"], result="ok")
        await self.settle()
        self.assertEqual([m["action"]["key"] for m in self.session.history], ["right"])
        self.send("cancel")
        self.assertFalse(self.session.spans)

    async def test_speech_during_tts_corrects_same_mark_without_restarting_work(self):
        self.models.ask.side_effect = [{"intent": "command"}, {"intent": "blue", "task_effect": "amend"}]
        mark = {"text": "Oslo", "x": 0.6, "y": 0.3, "color": "red", "id": "city"}
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "overlay", "marks": [mark]}]}
        )
        self.session.heard("start", "")
        self.session.heard("final", "show Oslo in red")
        await self.settle()
        speaker = self.session.start("tts", asyncio.sleep(60))
        self.session.heard("start", "")
        self.session.heard("final", "make it blue instead")
        await self.settle()
        self.assertTrue(speaker.cancelled())
        old, new = [e["marks"][0] for e in self.events if e["event"] == "overlay"]
        self.assertEqual(new, dict(old, color="blue"))
        self.assertTrue(self.session.spans[0]["interrupted"])
        self.assertFalse(self.session.spans[0]["unconfirmed_operation"])
        self.assertEqual(self.models.reason.await_count, 1)
        self.assertTrue(self.session.active)
