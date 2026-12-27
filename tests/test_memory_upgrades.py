"""Session memory acceptance checks. No desktop, shared configuration or live model access."""

import asyncio
import json
import os
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from doppio.adapters.saved_memory import HintFile
from doppio.core.memory import RecallContext, compact_reply
from doppio.core.saved_memory import SavedMemory, audience_id
from doppio.domain.actions import Plan
from doppio.domain.context import Frame
from doppio.domain.memory import RecallQuery, Timeline
from doppio.domain.saved_memory import HintBook
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session
from tests.test_backend import config
from tests.test_episodic_memory import answer, paint, recall


class PersonalMemoryTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "Memory"
        self.store = HintFile(self.path)
        self.memory = SavedMemory(self.store, audience_id("test", "one"))

    def test_no_implicit_creation_and_persistent_explicit_sharing(self):
        self.assertFalse(self.memory.selected("editor"))
        self.assertFalse(self.path.exists())
        self.memory.command("save preference global 中文短答", None)
        self.memory.command("save experience app Check the footer", "editor")
        self.assertFalse(self.memory.selected("editor"))
        self.assertNotIn("中文短答", self.memory.command("list", None))
        self.assertIn("中文短答", self.memory.command("show 1", None))
        self.memory.command("enable 1", None)
        self.memory.command("enable 2", "wrong")
        self.assertEqual(len(self.memory.selected("editor")), 1)
        self.memory.command("enable 2", "editor")
        other = SavedMemory(HintFile(self.path), self.memory.audience)
        self.assertEqual(len(other.selected("editor")), 2)
        self.assertEqual(other.selected("browser"), [{"kind": "preference", "text": "中文短答"}])
        self.assertEqual(os.stat(self.store.path).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(self.path).st_mode & 0o777, 0o700)
        self.assertNotIn("中文短答", repr(self.store.load()))
        other.command("edit 1 Updated", None)
        self.assertFalse(self.memory.selected(None))
        other.command("disable 2", "editor")
        self.assertFalse(self.memory.selected("editor"))
        other.command("delete 2", None)
        self.assertNotIn("footer", self.store.path.read_text())
        other.command("save preference global new", None)
        self.assertEqual([i.id for i in self.store.load().items], [1, 3])

    def test_recipient_change_and_stale_writers(self):
        self.memory.command("save preference global short", None)
        previous = self.store.load()
        self.memory.command("enable 1", None)
        changed = SavedMemory(self.store, audience_id("test", "two"))
        self.assertFalse(changed.selected(None))
        self.assertIn("recipient changed", changed.command("list", None))
        with self.assertRaises(ValueError):
            self.store.replace(previous, HintBook())
        self.assertEqual(len(self.memory.selected(None)), 1)
        changed.command("enable 1", None)
        self.assertFalse(self.memory.selected(None))
        self.assertEqual(len(changed.selected(None)), 1)

    def test_malformed_oversized_untrusted_or_linked_file_fails_closed(self):
        self.path.mkdir(mode=0o700)
        for payload in (b"not json", b" " * 140000, b'{"version":2}', b'{"version":1,"items":[{}]}'):
            self.store.path.write_bytes(payload)
            self.store.path.chmod(0o600)
            self.assertFalse(self.memory.selected("editor"))
            self.assertIn("unavailable", self.memory.command("save preference global hello", None))
            self.assertEqual(self.store.path.read_bytes(), payload)
        self.store.path.write_text("{}")
        self.store.path.chmod(0o644)
        self.assertIn("unavailable", self.memory.command("list", None))
        target = self.store.path.rename(self.path / "unrelated")
        self.store.path.symlink_to(target)
        self.assertIn("unavailable", self.memory.command("save preference global hello", None))
        self.assertEqual(target.read_text(), "{}")

    def test_scope_and_capacity(self):
        for bad in (
            "save experience global note",
            "save preference app note",
            "save preference global " + "x" * 241,
            "save preference global a\nb",
        ):
            self.memory.command(bad, None)
        self.assertFalse(self.path.exists())
        for i in range(25):
            self.memory.command(f"save preference global note {i}", None)
            self.memory.command(f"enable {i + 1}", None)
        self.assertEqual(len(self.store.load().items), 24)
        self.assertEqual(len(self.memory.selected(None)), 4)

    def test_compression_pins_quote_warning_and_most_recent(self):
        spans = [dict(turn=i, text=str(i) * 600) for i in range(6)]
        spans[1]["unconfirmed_operation"] = True
        state = dict(
            quoted_turn=0,
            recent_user_spans=spans,
            preferences=["", ""],
            marks=[],
            current_request="question",
            current_requirements={"changes": ["original"]},
        )
        compact_reply(state)
        self.assertEqual([s["turn"] for s in state["recent_user_spans"]], [0, 1, 5])
        self.assertEqual(state["current_requirements"], {"changes": ["original"]})
        self.assertNotIn("preferences", state)
        self.assertNotIn("marks", state)

    def test_position_counts_filtered_events_in_either_direction(self):
        log = Timeline()
        for i in range(5):
            log.record(None, "request", f"request {i}")
            log.record(None, "reply", f"answer {i}")
        ctx = RecallContext.capture(log, None)
        for earliest, number in ((True, 1), (False, 3)):
            result = ctx.search(RecallQuery(kinds=["reply"], position=2, earliest=earliest))
            self.assertEqual([e["text"] for e in result], [f"answer {number}"])
        self.assertFalse(ctx.search(RecallQuery(kinds=["reply"], position=6)))


class SessionUpgradeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = HintFile(Path(folder.name) / "memory")
        self.policy = DesktopModels(config(), Mock())
        self.policy._reasoning = AsyncMock()
        self.policy.ask = AsyncMock(return_value={"intent": "reply_only"})
        self.policy.reason = AsyncMock(return_value=answer())
        self.policy.select = AsyncMock(side_effect=lambda plan, *args: plan.alternatives[0])
        self.events = []
        self.start()

    def start(self, *, voice=False):
        self.s = Session(self.policy, self.events.append, hint_store=self.store)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True, voice=voice)
        self.send("frame", seq=1, window="one", app="editor", image="synthetic")

    def send(self, event, **values):
        self.s.accept(dict(event=event, epoch=1, **values))

    def local(self, text):
        self.events.clear()
        self.send("say", text="/memory " + text)
        self.assertNotIn("work", self.s.jobs)
        return next(e["text"] for e in self.events if e["event"] == "reply")

    async def ask(self, route="reply_only", *, failed=False, text="question"):
        self.events.clear()
        self.policy.ask.return_value = {"intent": route}
        self.send("say", text=text)
        await asyncio.gather(self.s.jobs["work"], return_exceptions=True)
        await asyncio.sleep(0)
        self.assertEqual(any(e["event"] == "error" for e in self.events), failed)
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def frames(self):
        for n, color in enumerate(("red", "green", "blue"), 2):
            self.send("frame", seq=n, app="editor", window="one", image=paint(color))
            await self.s.visual_memory.drain()

    async def test_first_pass_comparison_on_both_routes(self):
        await self.frames()
        self.policy._reasoning.interpret_turn.return_value = json.dumps(
            {"intents": [dict(kind="ask_screen", scope="recent", text="question")]}
        )
        current = self.s.frame
        for route in ("screen_history", "semantic"):
            self.policy.reason.reset_mock()
            await self.ask(route)
            self.policy.reason.assert_awaited_once()
            state, sheet = self.policy.reason.await_args.args
            self.assertNotIn("recall_available", state)
            self.assertEqual(len(state["historical_view_ages_ms"]), 2)
            self.assertNotEqual(sheet, current.image)
            self.assertEqual(self.policy.select.await_args.args[2], sheet)
            self.assertEqual(state["available_ops"], ["done", "fail"])
            self.assertIs(self.s.frame, current)
        await self.ask("screen_reply")
        self.assertEqual(self.policy.reason.await_args.args[1], current.image)

    async def test_no_stale_history_at_admission_or_unbounded_answer(self):
        await self.frames()
        for f in self.s.visual_memory.frames:
            self.assertIsInstance(f, Frame)
        self.s.visual_memory.clear()
        await self.ask("screen_history")
        state, image = self.policy.reason.await_args.args
        self.assertFalse(state["historical_view_ages_ms"])
        self.assertEqual(image, self.s.frame.image)
        await self.frames_after_clear()
        clock = Mock(monotonic=Mock(return_value=time.monotonic()))

        async def expire(*args, **kwargs):
            clock.monotonic.return_value += 11
            return answer()

        self.policy.reason.side_effect = expire
        self.policy.select.reset_mock()
        with patch("doppio.core.memory.time", clock):
            await self.ask("screen_history", failed=True)
        self.policy.select.assert_not_awaited()

    async def frames_after_clear(self):
        for seq, color in enumerate(("black", "orange"), 5):
            self.send("frame", seq=seq, app="editor", window="one", image=paint(color))
            await self.s.visual_memory.drain()

    async def test_inflight_answer_survives_eviction_but_not_a_repaint(self):
        await self.frames()
        clock = Mock(monotonic=Mock(return_value=time.monotonic()))

        async def slow(*args, **kwargs):
            clock.monotonic.return_value += 3
            self.s.visual_memory.clear()
            return answer()

        self.policy.reason.side_effect = slow
        with patch("doppio.core.memory.time", clock):
            await self.ask("screen_history")
        self.assertTrue(any(e["event"] == "reply" for e in self.events))

        async def repaint(*args, **kwargs):
            self.send("frame", seq=7, app="editor", window="one", image=paint("pink"))
            return answer()

        await self.frames_after_clear()
        self.policy.reason.side_effect = repaint
        self.policy.select.reset_mock()
        await self.ask("screen_history", failed=True)
        self.policy.select.assert_not_awaited()

    async def test_recall_or_effect_cannot_follow_a_comparison(self):
        await self.frames()
        for invalid in (recall(), Plan(alternatives=[{"op": "click", "x": 0.2, "y": 0.3}])):
            self.policy.reason.return_value = invalid
            await self.ask("screen_history", failed=True)
        self.policy.select.assert_not_awaited()

    async def test_only_read_questions_receive_enabled_hints_across_restart(self):
        self.local("save experience app tutorial private-note")
        self.local("enable 1")
        self.assertFalse(self.s.tasks.timeline.events or self.s.state.spans)
        self.policy.ask.assert_not_awaited()
        await self.s.close()
        self.start()
        await self.ask(text="tutorial")
        self.assertEqual(
            self.policy.reason.await_args.args[0]["saved_hints"],
            [dict(kind="experience", text="tutorial private-note")],
        )
        self.assertNotIn("private-note", str(self.policy.ask.await_args))
        self.assertFalse(self.s.state.memory or self.s.tasks.timeline.events or self.s.spans)
        self.send("frame", seq=2, app="other", window="two", image="different")
        await self.ask(text="tutorial")
        self.assertNotIn("saved_hints", self.policy.reason.await_args.args[0])
        self.send("frame", seq=3, app="editor", window="one", image="again")
        await self.ask("command", text="tutorial")
        self.assertNotIn("saved_hints", self.policy.reason.await_args.args[0])

    async def test_personal_answer_stays_out_of_speech_and_rechecks_sharing_after_review(self):
        await self.s.close()
        self.start(voice=True)
        self.assertTrue(self.s.settings.voice)
        self.local("save preference global short")
        self.local("enable 1")
        with patch.object(self.s, "_speak") as speak:
            await self.ask()
            speak.assert_not_called()
            reply = next(e for e in self.events if e["event"] == "reply")
            self.assertFalse(reply["spoken"])

            async def disable(plan, *args):
                self.s.saved_memory.command("disable 1", None)
                return plan.alternatives[0]

            self.policy.select.side_effect = disable
            await self.ask(failed=True)
            self.assertFalse(any(e["event"] == "reply" for e in self.events))
            speak.assert_not_called()

    async def test_revocation_before_review_and_literal_dictation(self):
        self.s.turns.dictating = True
        self.send("say", text="/memory save preference global never")
        self.assertFalse(self.store.path.exists())
        self.policy.ask.assert_not_awaited()
        self.s.turns.dictating = False
        self.local("save preference global saved")
        self.local("enable 1")

        async def disable(*args, **kwargs):
            self.s.saved_memory.command("disable 1", None)
            return answer()

        self.policy.reason.side_effect = disable
        await self.ask(failed=True)
        self.policy.select.assert_not_awaited()
        self.assertFalse(any(e["event"] == "reply" for e in self.events))
