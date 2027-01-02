"""Task window selection and lifecycle. No providers or live host operations."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.domain.events import Observation, WindowEntry
from doppio.runtime import LiveSession as Session
from tests.test_backend import config, plan

A, B, C = "a" * 16, "b" * 16, "c" * 16
WINDOWS = (
    WindowEntry(key=A, name="TextEdit", front=True),
    WindowEntry(key=B, name="Preview", front=False),
)


def frame(seq=1, key=A, *, foreground=True, windows=WINDOWS):
    return Observation(
        event="frame",
        epoch=1,
        app="example",
        window="window-" + key,
        seq=seq,
        image="image-" + str(seq),
        target=key,
        foreground=foreground,
        windows=list(windows),
    )


class WindowSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.ask.return_value = {
            "intent": "command",
            "routing": "general",
            "window": "w1",
            "visibility": "inspect",
        }
        self.models.reason.return_value = plan()
        self.models.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, continuous=True, apps=["preview"])
        self.session.accept(frame())

    def send(self, name, **fields):
        self.session.accept(dict(event=name, epoch=1, **fields))

    def emitted(self, name):
        return [e for e in self.events if e["event"] == name]

    async def drain(self):
        for _ in range(10):
            await asyncio.sleep(0)

    async def test_identical_app_labels_require_disambiguation(self):
        self.session.accept(
            frame(2, windows=WINDOWS + (WindowEntry(key=C, name="Preview", front=False),))
        )
        self.models.clarify.return_value = "Which window?"
        self.models.ask.side_effect = [self.models.ask.return_value, {"clarify": "yes", "safe": "allow"}]
        self.send("say", text="Read Preview")
        await self.drain()
        self.assertTrue(self.emitted("question"))
        self.assertFalse(self.emitted("target_window"))
        self.models.reason.assert_not_awaited()
        self.assertEqual(self.models.clarify.await_args.args[0]["verification"], "ambiguous_window")
