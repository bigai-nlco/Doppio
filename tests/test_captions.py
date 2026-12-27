"""Exercise local presentation, revocation and provider boundaries without a device."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

import yaml
from pydantic import ValidationError

from doppio.actions import Captions, Mark, Overlay, Plan
from doppio.config import Config
from doppio.core.selection import select
from doppio.domain.actions import CAPTION_ID
from doppio.domain.captions import CaptionSurface
from doppio.domain.context import Conversation
from doppio.domain.decisions import Rejected
from doppio.runtime import Session


def answer(reply, op="done", **params):
    return Plan.model_validate({"alternatives": [{"op": op, **params}], "say": reply})


class Presentation(unittest.IsolatedAsyncioTestCase):
    async def test_unchanged_visible_subtitle_still_reviews_answer_and_safety(self):
        state = dict(
            source="typed",
            current_request="Explain a mask",
            available_ops=["captions", "done"],
            assistant_captions=CaptionSurface(enabled=True, silent=True).describe(),
        )
        plan = answer("It controls visibility.", "captions", enabled=True, silent=True)
        self.model.ask.return_value = {"useful": "yes", "safe": "allow"}
        self.assertEqual((await select(self.model, plan, state)).op, "done")
        self.assertIn("useful", self.model.ask.await_args.args[1])
        self.model.ask.return_value = {"useful": "yes", "safe": "deny"}
        with self.assertRaises(Rejected):
            await select(self.model, plan, state)
        self.model.ask.return_value = {"matches": "yes", "safe": "allow"}
        changed = answer("Hidden", "captions", enabled=False)
        self.assertEqual((await select(self.model, changed, state)).op, "captions")
        self.assertIn("matches", self.model.ask.await_args.args[1])
        state["source"] = "proactive"
        with self.assertRaises(Rejected):
            await select(self.model, plan, state)

    def setUp(self):
        self.model = AsyncMock()
        with open("config/credentials.example.yaml") as f:
            self.model.config = Config.model_validate(yaml.safe_load(f))
        # This suite drives synchronous replacement at onset with scripted caption choices.
        self.model.config.runtime.speech_interruption = "immediate"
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
        await self.session.jobs["work"]
        await asyncio.sleep(0)
        return [m for m in self.messages if m["turn"] == self.session.turn]

    async def test_repeated_local_caption_edits_do_not_fill_the_task_book(self):
        self.session.state.caption_reply("Title", Captions(op="captions", enabled=True, silent=True))
        self.model.reason.return_value = answer("Updated")
        for i in range(17):
            intent = "larger" if i % 2 == 0 else "smaller"
            self.model.ask.return_value = {"intent": intent}
            events = await self.speak(intent)
            self.assertTrue(any(event["event"] == "overlay" for event in events))
        self.assertTrue(all(t.status == "finished" for t in self.session.tasks.records.values()))
        self.assertEqual(self.model.reason.await_count, 17)

    async def test_local_annotation_edit_finishes_with_guidance_only(self):
        self.session.accept(dict(event="frame", epoch=1, seq=1, window="a", app="editor", image="img"))
        self.session.overlay(Overlay(op="overlay", marks=[Mark(id="a", x=0.1, y=0.2, shape="ring")]))
        self.model.ask.return_value = {"intent": "yellow"}
        events = await self.speak("Make it yellow")
        self.assertEqual(self.session.state.marks["a"]["color"], "yellow")
        self.assertFalse(any(event["event"] == "action" for event in events))
        (task,) = self.session.tasks.records.values()
        self.assertEqual((task.status, task.completion), ("finished", "guidance"))

    async def test_text_only_is_applied_before_tts_and_retained_during_edits(self):
        self.model.ask.side_effect = [
            {"intent": intent}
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
        self.model.ask.return_value = {"intent": "command"}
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
        self.model.ask.return_value = {"intent": "command"}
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

    async def test_focus_switch_cancels_previous_work_and_retains_only_captions(self):
        self.session.accept(dict(event="frame", epoch=1, seq=1, window="a", app="first", image="old"))
        self.session.state.caption_reply("Local", Captions(op="captions", enabled=True))
        self.session.overlay(Overlay(op="overlay", marks=[Mark(id="a", x=0.1, y=0.2, shape="check")]))
        pending = asyncio.Event()

        async def blocked(*args, **kwargs):
            pending.set()
            await asyncio.Event().wait()

        self.model.reason.side_effect = blocked
        self.session.submit("Point to that button", "typed")
        old = self.session.jobs["work"]
        await asyncio.wait_for(pending.wait(), 1)
        self.session.accept(dict(event="view_changed", epoch=1))
        await asyncio.gather(old, return_exceptions=True)
        self.assertTrue(old.cancelled())
        self.assertTrue(self.session.active)
        self.assertIsNone(self.session.frame)
        self.assertEqual(self.session.state.caption.text, "Local")
        self.assertFalse(self.session.state.marks)
        self.assertFalse(self.session.desktop.controls)
        self.session.accept(dict(event="frame", epoch=1, seq=2, window="b", app="second", image="new"))
        self.assertEqual(self.session.frame.app, "second")

    async def test_greeting_interrupt_subtitle_and_followup(self):
        self.model.ask.side_effect = [
            {"intent": i} for i in ["command", "command", "larger", "command", "clear"]
        ]
        self.model.reason.side_effect = [
            answer("I can hear you."),
            answer("I'll display each reply.", "captions", enabled=True),
            answer("It's larger now."),
            answer("Three more stops."),
            answer("Subtitles off."),
        ]
        await self.speak("Hello!")
        await asyncio.wait_for(self.stream.wait(), 1)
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
        self.assertFalse(any(m["event"] == "pcm_end" and m["turn"] == 3 for m in self.messages))

    async def test_style_responds_before_reasoning_and_cannot_dispatch(self):
        self.session.state.caption_reply("Already visible", Captions(op="captions", enabled=True))
        self.model.ask.return_value = {"intent": "larger"}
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

    async def test_review_is_local_and_requires_a_direct_request(self):
        state = {
            "current_request": "Subtitle your replies",
            "source": "speech",
            "available_ops": ["captions"],
        }
        plan = answer("I'll show subtitles.", "captions", enabled=True)
        self.model.ask.return_value = {"matches": "yes", "safe": "allow"}
        self.assertEqual(await select(self.model, plan, state, "untrusted pixels"), plan.alternatives[0])
        self.assertNotIn("untrusted pixels", str(self.model.ask.await_args))
        for source in ("proactive", "content"):
            with self.assertRaises(Rejected):
                await select(self.model, plan, dict(state, source=source))
        self.model.ask.return_value = {"matches": "no", "safe": "allow"}
        with self.assertRaises(Rejected):
            await select(self.model, plan, state)

    async def test_caption_readback_contains_only_verified_settings_in_display_units(self):
        surface = CaptionSurface(enabled=True, x=0.9, y=0.5, background_opacity=0.6, text="Private")
        self.model.ask.return_value = {"useful": "yes", "safe": "allow"}
        state = {
            "source": "typed",
            "current_request": "Where is the subtitle?",
            "assistant_captions": surface.describe(),
        }
        await select(self.model, answer("90% from the left, halfway down."), state)
        evidence = self.model.ask.await_args.args[0]["verified_local_subtitle_settings"]
        self.assertEqual(evidence["x_percent_from_left"], 90)
        self.assertEqual(evidence["y_percent_from_top"], 50)
        self.assertEqual(evidence["background_opacity_percent"], 60)
        self.assertEqual(evidence["whole_opacity_percent"], 100)
        self.assertNotIn("Private", str(self.model.ask.await_args))
        self.model.ask.return_value = {"useful": "no", "safe": "allow"}
        with self.assertRaises(Rejected):
            await select(self.model, answer("Left edge."), state)

    async def test_conversational_review_only_confirms_live_speech(self):
        self.model.ask.return_value = {"useful": "yes", "safe": "allow"}
        for source, listening in (("speech", True), ("speech", False), ("typed", True)):
            state = {"source": source, "current_request": "Hello", "microphone_listening": listening}
            await select(self.model, answer("Hello"), state)
            reviewed = self.model.ask.await_args.args[0]
            self.assertEqual("input_receipt" in reviewed, source == "speech" and listening)
        self.model.ask.return_value = {"accurate": "yes", "safe": "deny"}
        with self.assertRaises(Rejected):
            await select(
                self.model,
                answer("Larger"),
                {
                    "completed_caption_edit": {"before": {"size": 28}, "after": {"size": 42}},
                    "current_request": "larger",
                },
            )

    def test_captions_are_scoped_and_cannot_be_forged(self):
        for change in ({"size": 121}, {"size": 0}, {"text": "different words"}, {"enabled": 1}):
            with self.assertRaises(ValidationError):
                answer("ok", "captions", **({"enabled": True} | change))
        with self.assertRaises(ValidationError):
            answer("   ", "captions", enabled=True)
        with self.assertRaises(ValidationError):
            Overlay(op="overlay", marks=[Mark(id=CAPTION_ID, text="Spoof", x=0.5, y=0.5)])
        state = Conversation()
        state.update(Overlay(op="overlay", marks=[Mark(id="a", text="Content", x=0.2, y=0.1)]))
        state.caption_reply("Reply", Captions(op="captions", enabled=True))
        self.assertEqual([m["id"] for m in state.visible()], ["a", CAPTION_ID])
        self.assertEqual(len(state.caption_reply("", Captions(op="captions", enabled=False))), 1)
        state.caption_reply("Reply", Captions(op="captions", enabled=True))
        state.suspend()
        self.assertEqual(state.visible(), [])

    def test_style_patch_domain_and_visibility(self):
        original = CaptionSurface()
        change = Captions(
            op="captions", enabled=True, x=0, y=1, opacity=0.65, background_opacity=0, color="blue"
        )
        active = original.change(change, "One")
        moved = active.change(Captions(op="captions", x=0.32), "")
        self.assertEqual(moved.describe(), active.describe() | {"x": 0.32})
        self.assertEqual(moved.mark().text, "One")
        self.assertEqual(moved.mark().background_opacity, 0)
        for hide in [Captions(op="captions", enabled=False), Captions(op="captions", opacity=0)]:
            hidden = moved.change(hide, "Private")
            self.assertIsNone(hidden.mark())
            self.assertEqual(hidden.text, "")
            self.assertEqual(hidden.follow("Unrelated"), hidden)
            restored = hidden.change(Captions(op="captions", enabled=True), "Back")
            self.assertEqual(restored.describe(), moved.describe())
            self.assertEqual(restored.mark().text, "Back")
            reset = restored.change(Captions(op="captions", reset=True), "Default")
            self.assertEqual(reset.describe(), original.describe() | {"enabled": True})
        for field in ("x", "y", "opacity", "background_opacity"):
            for invalid in (-0.01, 1.001, float("nan"), float("inf"), "0.5", True):
                with self.assertRaises(ValidationError):
                    Captions(op="captions", **{field: invalid})
        for bad in [{}, {"reset": False}, {"enabled": True, "opacity": 0}, {"hidden": True}]:
            with self.assertRaises(ValidationError):
                Captions(op="captions", **bad)
        with self.assertRaises(ValidationError):
            Plan(alternatives=[change, Overlay(op="overlay", marks=[])], say="Mixed")

    async def test_compound_task_inspects_updated_state_and_keeps_annotations_independent(self):
        self.model.ask.return_value = {"intent": "command"}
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
        self.model.ask.return_value = {"intent": "larger"}
        self.session.state.caption_reply("Original", Captions(op="captions", enabled=True, x=0.83))
        started = asyncio.Event()

        async def slow(state, *_, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.model.reason.side_effect = slow
        self.session.accept(dict(event="say", epoch=1, text="Enlarge it"))
        previous = self.session.jobs["work"]
        await asyncio.wait_for(started.wait(), 1)
        self.model.ask.return_value = {"intent": "command"}
        self.model.reason.side_effect = [answer("Moved", "captions", y=0.0)]
        await self.speak("Move it to the top instead")
        self.assertTrue(previous.cancelled())
        mark = self.session.state.caption
        self.assertEqual((mark.size, mark.x, mark.y, mark.text), (48, 0.83, 0.0, "Moved"))
        self.assertEqual(self.spoken, ["Moved"])
