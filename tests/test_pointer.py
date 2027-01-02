"""Host capabilities, review, and timestamp fences for Doppio's own pointer."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.adapters.workspace import NativeDesktop
from doppio.core.live.selection import select
from doppio.domain.context import Settings
from doppio.domain.decisions import MissingTarget, Rejected, UnverifiedReaction
from doppio.domain.events import Control, Observation, Receipt
from doppio.providers.live_prompts import instructions
from doppio.runtime import LiveSession as Session
from tests.test_backend import config, plan


class PointerReview(unittest.IsolatedAsyncioTestCase):
    def test_hover_is_optional_and_cannot_encode_a_click(self):
        start = dict(event="control", mode="start", epoch=1, continuous=True, control=True)
        for flags, enabled in [
            ({}, False),
            ({"pointer_hover": True}, True),
            ({"pointer_hover": True, "control": False}, False),
            ({"pointer_hover": True, "continuous": False}, False),
        ]:
            self.assertEqual(
                Settings.start(Control.model_validate(start | flags)).pointer_hover, enabled
            )
        for extra in ({"button": "left"}, {"lines": 1}, {"end": {"x": 0, "y": 0}}, {"x": 1.2}):
            with self.assertRaises(ValidationError):
                plan("hover", **({"x": 0.2, "y": 0.8} | extra))

    async def test_foreground_request_and_scope_are_required(self):
        state = dict(
            current_request="Point to the heading",
            source="speech",
            continuous=True,
            available_ops=["hover", "click"],
        )
        proposal = plan("hover", x=0.3, y=0.55)
        proposal._reasoned = True
        decider = AsyncMock()
        for change in [
            {"source": "proactive"},
            {"current_request": ""},
            {"continuous": False},
            {"background": True},
            {"empty_desktop": True},
            {"desktop_target": True},
            {"available_ops": ["click"]},
        ]:
            with self.assertRaises(Rejected):
                await select(decider, proposal, state | change, "image")
        with self.assertRaises(Rejected):
            await select(decider, proposal, state)
        decider.ask.assert_not_awaited()
        decider.ask.return_value = {"check_a0": "allow", "scope_a0": "routine"}
        result = await select(decider, proposal, state, "image")
        self.assertIs(proposal._routine, result)
        self.assertIn("hover(x,y)", instructions("mac", state))
        self.assertNotIn("hover(x,y)", instructions("mac", {}))
        self.assertEqual(decider.ask.await_count, 1)
        decider.ask.return_value = {"check_a0": "allow", "scope_a0": "unverified"}
        with self.assertRaises(MissingTarget):
            await select(decider, proposal, state, "image")
        self.assertIsNone(proposal._routine)

    async def test_no_dispatch_on_stale_or_unreviewed_view_and_no_untimed_success(self):
        send = Mock()
        desktop = NativeDesktop(send, Mock(), Mock(), lambda: True)
        action = {"op": "hover", "x": 0.5, "y": 0.1}
        frame = Observation(event="frame", epoch=1, window="a", app="fixture", seq=1, image="a")
        desktop.observe(frame)
        original = desktop.frame
        with self.assertRaises(Rejected):
            await desktop.dispatch(action, original)
        desktop.observe(frame.model_copy(update={"seq": 2, "image": "b"}))
        with self.assertRaises(Rejected):
            await desktop.dispatch(action, original, routine=True)
        send.assert_not_called()
        request = asyncio.create_task(desktop.dispatch(action, desktop.frame, routine=True))
        await asyncio.sleep(0)
        desktop.receive(Receipt(event="receipt", epoch=1, id=send.call_args.kwargs["id"], result="ok"))
        with self.assertRaises(UnverifiedReaction):
            await request
        send.assert_called_once()


class PointerSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.ask.return_value = {"routing": "general", "intent": "command"}

        def approved(proposal, *_):
            proposal._routine = proposal.alternatives[0]
            return proposal._routine

        self.models.select.side_effect = approved
        self.events = []
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send(
            "control", mode="start", control=True, continuous=True, pointer_hover=True, pace="fast"
        )
        self.frame(1, "before", 100)

    def send(self, event, **payload):
        self.session.accept(dict(event=event, epoch=1, **payload))

    def frame(self, seq, image, timestamp):
        self.send("frame", window="a", app="fixture", seq=seq, image=image, captured_at_ns=timestamp)

    async def dispatch(self, more):
        hover = plan("hover", x=0.25, y=0.6)
        hover.more = more
        self.models.reason.side_effect = [hover, plan()]
        self.send("say", text="Move to the menu")
        for _ in range(10):
            await asyncio.sleep(0)
        (action,) = [record for record in self.events if record["event"] == "action"]
        self.assertEqual(action["action"], hover.alternatives[0].model_dump())
        self.assertTrue(action["routine"])
        self.assertIn("hover", self.models.reason.await_args.args[0]["available_ops"])
        self.send("receipt", id=action["id"], result="ok", posted_at_ns=200)

    async def test_terminal_movement_needs_no_pixel_change_or_extra_planning(self):
        await self.dispatch(False)
        await asyncio.wait_for(self.session.jobs["work"], 0.5)
        self.assertEqual(self.models.reason.await_count, 1)
        self.models.metric.assert_any_call("pointer_hover", 1)
        self.assertFalse([record for record in self.events if record["event"] == "error"])

    async def test_follow_up_waits_for_a_new_view_after_hover(self):
        await self.dispatch(True)
        self.frame(2, "older", 199)
        await asyncio.sleep(0.1)
        self.assertEqual(self.models.reason.await_count, 1)
        self.frame(3, "menu", 220)
        await asyncio.wait_for(self.session.jobs["work"], 1)
        self.assertEqual(self.models.reason.await_args.args[1], "menu")
        self.assertEqual(sum(e["event"] == "action" for e in self.events), 1)
