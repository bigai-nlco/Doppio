"""Post-input screen evidence. Race cases adapted from Freefall's tests/test_settle_race.py.

See mac/Resources/Freefall-LICENSE.txt. All frames, decisions and receipts are synthetic.
"""

import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from doppio.runtime import LiveSession as Session
from tests.test_backend import config, plan


class SettleRaces(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.policy = AsyncMock()
        self.policy.config = config()
        self.policy.metric = Mock()
        self.policy.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.session = Session(self.policy, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True)
        self.session.settings = replace(self.session.settings, pace=0)
        self.frame(1, "before", 100)

    def send(self, event, **payload):
        self.session.accept(dict(event=event, epoch=1, **payload))

    def frame(self, seq, image, captured=None, app="test", window="w"):
        self.send("frame", seq=seq, image=image, app=app, window=window, captured_at_ns=captured)

    def output(self, event):
        return [e for e in self.events if e["event"] == event]

    async def drain(self):
        for _ in range(8):
            await asyncio.sleep(0)

    async def start(self, first=None, *, more=True):
        first = first or plan("click", x=0.1, y=0.2)
        first.more = more
        self.policy.reason.side_effect = [first, plan()]
        self.send("say", text="Continue")
        await self.drain()
        (action,) = self.output("action")
        self.token = action["id"]

    def ack(self, posted=200, result="ok"):
        self.send("receipt", id=self.token, result=result, posted_at_ns=posted)

    async def assert_waiting(self):
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertIn("work", self.session.jobs)
        self.assertFalse(self.output("error"))

    async def assert_planned_on(self, image):
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 2)
        self.assertEqual(self.policy.reason.await_args.args[1], image)
        self.assertEqual(len(self.output("action")), 1)
        self.assertFalse(self.output("error"))

    async def test_only_confirmed_cancel_during_pacing_preserves_uncertainty(self):
        self.session.settings = replace(self.session.settings, pace=0.55)
        await self.start()
        self.frame(2, "after", 230)
        self.ack()
        await self.assert_waiting()
        self.session.heard("start", "")
        await self.drain()
        self.assertEqual(self.policy.reason.await_count, 1)
        self.assertIn("work", self.session.jobs)
        self.policy.ask.return_value = {"intent": "cancel", "task_effect": "cancel"}
        self.session.heard("final", "Cancel the current task")
        await self.drain()
        self.assertNotIn("work", self.session.jobs)
        self.assertTrue(self.session.spans[-1]["unconfirmed_operation"])
        self.assertFalse(self.session.desktop.awaiting_evidence)
        self.assertNotIn("settle_ms", [c.args[0] for c in self.policy.metric.call_args_list])
