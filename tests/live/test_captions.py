"""Exercise local presentation, revocation and provider boundaries without a device."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

import yaml

from doppio.actions import Captions, Plan
from doppio.config import Config
from doppio.domain.actions import CAPTION_ID
from doppio.domain.captions import CaptionSurface
from doppio.domain.decisions import Rejected
from doppio.runtime import LiveSession as Session


def answer(reply, op="done", **params):
    return Plan.model_validate({"alternatives": [{"op": op, **params}], "say": reply})


class Presentation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.model = AsyncMock()
        with open("config/credentials.example.yaml") as f:
            self.model.config = Config.model_validate(yaml.safe_load(f))
        self.model.metric = Mock()
        self.model.select.side_effect = lambda plan, *_: plan.alternatives[0]
        self.messages = []
        self.spoken = []
        self.stream = asyncio.Event()

        async def synthesize(text):
            self.spoken.append(text)
            yield bytes(960)
            if len(self.spoken) == 1:
                self.stream.set()
                await asyncio.Event().wait()

        self.session = Session(self.model, self.messages.append, voice=Mock(synthesize=synthesize))

    async def asyncSetUp(self):
        self.session.accept(dict(event="control", epoch=1, mode="start", voice=True))
        self.addAsyncCleanup(self.session.close)

    async def speak(self, prompt):
        self.session.heard("start", "")
        self.session.heard("final", prompt)
        votes = [job for name, job in self.session.jobs.items() if name.startswith("vote:")]
        if votes:
            await asyncio.gather(*votes)
        if work := self.session.jobs.get("work"):
            await asyncio.wait_for(work, 1)
        await asyncio.sleep(0)
        return [m for m in self.messages if m["turn"] == self.session.turn]

    async def test_text_only_is_applied_before_tts_and_retained_during_edits(self):
        self.model.ask.side_effect = [
            {"intent": intent, "task_effect": "amend"}
            for intent in ["command", "command", "yellow", "command", "command", "command"]
        ]
        self.model.reason.side_effect = [
            answer("One", "captions", enabled=True, silent=True, background="navy"),
            answer("Two"),
            answer("Yellow"),
            answer("Now teal", "captions", background="teal"),
            answer("Back", "captions", silent=False),
            answer("Here", "overlay", marks=[dict(id="a", x=0.1, y=0.7, shape="ring")], silent=True),
        ]
        for request in [
            "Answer only in on-screen text",
            "Continue",
            "Yellow text",
            "Just a teal background",
        ]:
            events = await self.speak(request)
            self.assertFalse(self.spoken)
            self.assertTrue(any(m["event"] == "overlay" for m in events))
        self.assertEqual(self.session.state.caption.color, "yellow")
        self.assertEqual(self.session.state.caption.background, "teal")
        await self.speak("Speak again")
        await self.speak("Silently draw a ring")
        self.assertEqual(self.spoken, ["Back"])
        self.assertEqual(self.session.state.caption.text, "Here")

    async def test_voice_setting_is_the_ceiling(self):
        self.session.accept(dict(event="control", epoch=2, mode="start", voice=False))
        self.model.ask.return_value = {"intent": "command", "task_effect": "amend"}
        self.model.reason.return_value = answer("Shown", "captions", enabled=True, silent=False)
        await self.speak("Enable voice and subtitles")
        self.assertFalse(self.spoken)
        self.assertEqual(self.session.state.caption.text, "Shown")

    async def test_window_bound_guidance_is_revoked_on_resize(self):
        self.session.state.caption_reply("Previous", Captions(op="captions", enabled=True))

        def frame(seq, window):
            self.session.accept(
                dict(event="frame", epoch=1, seq=seq, window=window, app="example.editor", image="img")
            )

        frame(1, "a")
        self.model.ask.return_value = {"intent": "command", "task_effect": "amend"}
        self.model.reason.return_value = answer(
            "Here", "overlay", marks=[dict(id="r", x=0.9, y=0.7, shape="ring")]
        )
        shown = await self.speak("Where should I click?")
        self.assertFalse(any(m["event"] == "action" for m in shown))
        self.assertEqual(next(m for m in shown if m["event"] == "overlay")["window"], "a")
        frame(2, "a")
        self.assertIn("r", self.session.state.marks)
        frame(3, "b")
        self.assertFalse(self.session.state.marks)
        self.assertEqual(self.messages[-1]["marks"][0]["id"], CAPTION_ID)
        self.assertNotIn("window", self.messages[-1])

    async def test_chat_respects_existing_text_only_captions(self):
        self.session.state.caption_reply("Old", Captions(op="captions", enabled=True, silent=True))
        self.model.ask.side_effect = [{"intent": "chat"}, {"useful": "yes", "safe": "allow"}]
        self.model.chat.return_value = "Welcome."
        shown = await self.speak("Good morning")
        self.assertEqual(self.session.state.caption.text, "Welcome.")
        self.assertTrue(any(m["event"] == "overlay" for m in shown))
        self.assertFalse(any(m["event"] in {"pcm", "action"} for m in shown))
        self.assertFalse(self.spoken)
        self.model.reason.assert_not_awaited()

    async def test_greeting_interrupt_subtitle_and_followup(self):
        self.model.ask.side_effect = [
            {"intent": "chat"},
            {"useful": "yes", "safe": "allow"},
            {"intent": "command", "task_effect": "amend"},
            {"intent": "larger", "task_effect": "amend"},
            {"intent": "command", "task_effect": "amend"},
            {"intent": "clear", "task_effect": "amend"},
        ]
        self.model.chat.return_value = "I can hear you."
        self.model.reason.side_effect = [
            answer("I'll display each reply.", "captions", enabled=True),
            answer("It's larger now."),
            answer("Three more stops."),
            answer("Subtitles off."),
        ]
        await self.speak("Hello!")
        await asyncio.wait_for(self.stream.wait(), 1)
        self.model.reason.assert_not_awaited()
        self.model.select.assert_not_awaited()
        original_turn = self.session.turn
        original = self.session.jobs["tts"]
        second = await self.speak("Put your words on screen")
        self.assertTrue(original.cancelled())
        self.assertTrue(self.session.state.spans[0]["interrupted"])
        third = await self.speak("Could you make it bigger?")
        fourth = await self.speak("How many stops?")
        for messages, expected_size in [(second, 32), (third, 48), (fourth, 48)]:
            overlay = [m["marks"] for m in messages if m["event"] == "overlay"][-1]
            reply = next(m["text"] for m in messages if m["event"] == "reply")
            self.assertEqual(len(overlay), 1)
            self.assertEqual(overlay[0]["id"], CAPTION_ID)
            self.assertEqual(overlay[0]["text"], reply)
            self.assertEqual(overlay[0]["size"], expected_size)
            self.assertIn(reply, self.spoken)
            events = [m["event"] for m in messages]
            self.assertLess(events.index("overlay"), events.index("pcm"))
            self.assertGreater(events.index("pcm_end"), events.index("pcm"))
        self.assertEqual(
            next(m["marks"][0]["text"] for m in third if m["event"] == "overlay"), self.spoken[1]
        )
        fifth = await self.speak("Hide the subtitles")
        self.assertEqual([m["marks"] for m in fifth if m["event"] == "overlay"], [[]])
        self.assertFalse(any(m["event"] == "action" for m in self.messages))
        self.assertFalse(
            any(m["event"] == "pcm_end" and m["turn"] == original_turn for m in self.messages)
        )

    async def test_style_responds_before_reasoning_and_cannot_dispatch(self):
        self.session.state.caption_reply("Already visible", Captions(op="captions", enabled=True))
        self.model.ask.return_value = {"intent": "larger", "task_effect": "amend"}
        started = asyncio.Event()
        release = asyncio.Event()

        async def slow(state, **_):
            self.assertEqual(state["available_ops"], ["done"])
            started.set()
            await release.wait()
            return answer("Wrong operation", "key", key="enter")

        self.model.reason.side_effect = slow
        task = asyncio.create_task(self.speak("Larger"))
        await asyncio.wait_for(started.wait(), 1)
        self.assertEqual(self.session.state.caption.size, 48)
        self.assertEqual(self.session.state.caption.text, "Already visible")
        release.set()
        with self.assertRaises(Rejected):
            await task
        self.assertFalse(self.spoken)
        self.assertFalse(any(m["event"] == "action" for m in self.messages))

    async def test_compound_task_inspects_updated_state_and_keeps_annotations_independent(self):
        self.model.ask.return_value = {"intent": "command", "task_effect": "amend"}
        first = answer("Visible", "captions", enabled=True, x=0.92, y=0.12, background_opacity=0.4)
        first.more = True
        marker = dict(id="notes", x=0.5, y=0.5, text="Notes")
        self.model.reason.side_effect = [
            first,
            answer("Added", "overlay", marks=[marker]),
            answer("Hidden", "captions", enabled=False),
            answer("Shown", "captions", enabled=True),
            answer("Removed", "overlay", marks=[], clear=True),
        ]
        await self.speak("Show subtitles at top right and add a Notes label")
        next_step = self.model.reason.await_args.args[0]
        self.assertEqual(
            next_step["assistant_captions"], next_step["recent_operations"][-1]["caption_state"]
        )
        self.assertNotIn("Visible", str(next_step["recent_operations"]))
        self.assertEqual(self.session.state.caption.text, "Added")
        await self.speak("Hide just the subtitle")
        self.assertIsNone(self.session.state.caption)
        self.assertEqual(self.session.state.visible()[0]["id"], "notes")
        await self.speak("Bring the captions back")
        await self.speak("Clear the Notes annotation")
        self.assertFalse(self.session.state.marks)
        self.assertEqual(self.session.state.caption.text, "Removed")
        self.assertEqual(self.session.state.caption.x, 0.92)
        self.assertEqual(self.session.state.caption.background_opacity, 0.4)
        self.assertFalse(any(m["event"] == "action" for m in self.messages))
        self.session.accept(dict(event="cancel", epoch=1))
        self.assertEqual(self.session.state.captions, CaptionSurface())

    async def test_typed_and_spoken_corrections_share_one_surface_after_interruption(self):
        self.model.ask.return_value = {"intent": "larger", "task_effect": "amend"}
        self.session.state.caption_reply("Original", Captions(op="captions", enabled=True, x=0.83))
        started = asyncio.Event()

        async def slow(state, *_, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.model.reason.side_effect = slow
        self.session.accept(dict(event="say", epoch=1, text="Enlarge it"))
        previous = self.session.jobs["work"]
        await asyncio.wait_for(started.wait(), 1)
        self.model.ask.return_value = {"intent": "command", "task_effect": "amend"}
        self.model.reason.side_effect = [answer("Moved", "captions", y=0.0)]
        await self.speak("Move it to the top instead")
        self.assertTrue(previous.cancelled())
        mark = self.session.state.caption
        self.assertEqual((mark.size, mark.x, mark.y, mark.text), (48, 0.83, 0.0, "Moved"))
        self.assertEqual(self.spoken, ["Moved"])
