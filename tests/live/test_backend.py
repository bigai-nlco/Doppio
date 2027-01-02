"""Controller contracts, cancellation races, privacy and provider isolation."""

import asyncio
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock

import yaml

from doppio.config import Config
from doppio.domain.actions import Plan
from doppio.domain.decisions import Uncertain
from doppio.runtime import LiveSession as Session


def config():
    return Config.model_validate(yaml.safe_load(Path("config/credentials.example.yaml").read_text()))


def plan(op="done", **args):
    return Plan.model_validate({"alternatives": [{"op": op, **args}]})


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
        self.policy.ask.return_value = {"intent": "command", "task_effect": "amend"}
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

    async def test_unknown_target_can_only_yield_a_question(self):
        self.policy.select.side_effect = Uncertain("uncertain")
        self.policy.clarify.return_value = "Which item?"
        self.policy.ask.return_value = {"clarify": "yes", "safe": "allow"}
        self.send("say", text="Open that one")
        await self.settle()
        self.policy.reason.assert_awaited_once()
        (state,) = self.policy.clarify.await_args.args
        self.assertEqual(state["verification"], "uncertain_step")
        self.assertNotIn("available_ops", state)
        self.assertTrue(self.output("question"))
        self.assertFalse(self.output("action"))
