"""Application-neutral, bounded delegation and mixed navigation evidence."""

import asyncio
import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from doppio.adapters.workspace import NativeDesktop
from doppio.core.live.windows import WindowRoute
from doppio.core.workflows.context import Work
from doppio.core.workflows.delegation import delegate
from doppio.core.workflows.visual_links import current_link
from doppio.domain.actions import Play
from doppio.domain.context import ControlBinding, Conversation, Frame, Settings
from doppio.domain.decisions import BoardNotPosted, Rejected, UnverifiedReaction, question
from doppio.domain.events import Control, WindowEntry
from doppio.providers.live import LiveModels as DesktopModels
from tests.test_backend import config

READY = {"mandate": "delegate", "board": "ready"}
AUTO = Play(op="play", autonomous=True)
END = {"move": "complete"}


class Delegation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.start = Frame(
            1,
            "window",
            "com.google.Chrome",
            "one",
            time.monotonic(),
            100,
            target="a" * 16,
            surface_seq=1,
        )
        self.desktop = Mock(
            frame=self.start,
            controls=[],
            service="other",
            editor=False,
            timed_input=True,
            running=asyncio.Event(),
        )
        self.desktop.running.set()
        self.desktop.dispatch = AsyncMock()
        self.desktop.next_frame = AsyncMock(side_effect=lambda *_: self.publish())
        self.desktop.settle = AsyncMock(side_effect=lambda *a, **kw: self.publish(image="changed"))
        self.desktop.visible_controls = AsyncMock()
        settings = Settings.start(
            Control(event="control", epoch=1, mode="start", continuous=True, control=True)
        )
        self.work = Work(AsyncMock(), self.desktop, Mock(), Conversation(), settings, True, "", 6)
        self.ask = self.work.models.ask

    def publish(self, **fields):
        old = self.desktop.frame
        self.desktop.frame = replace(
            old, seq=old.seq + 1, captured_at_ns=old.captured_at_ns + 1, **fields
        )
        return self.desktop.frame

    async def play(self, action=AUTO):
        await delegate(
            self.work, action, self.start, routine=True, request="Choose moves for this round"
        )

    def keys(self):
        return [
            c.args[0]["direction"]
            for c in self.desktop.dispatch.await_args_list
            if c.args[0]["op"] == "move"
        ]

    def test_refinement_context_only_on_the_current_foreground_binding(self):
        self.work.state.remember_search(self.start, "public query")
        repaint = replace(self.start, seq=2, image="repaint")
        self.assertEqual(self.work.state.search_context(repaint), {"last_public_query": "public query"})
        for fields in (
            dict(surface_seq=2),
            dict(foreground=False),
            dict(window="other"),
            dict(target="b" * 16),
        ):
            self.assertFalse(self.work.state.search_context(replace(repaint, **fields)))
        self.work.state.forget_task()
        self.assertFalse(self.work.state.search_context(repaint))

    async def test_current_explicit_delegation_and_board_both_required(self):
        for vote in (
            {"board": "ready"},
            {"mandate": "no", "board": "ready"},
            READY | {"board": "blocked"},
        ):
            self.ask.return_value = vote
            with self.assertRaises(Rejected):
                await self.play()
        self.ask.return_value = READY
        with self.assertRaises(Rejected):
            await self.play(Play(op="play", autonomous=True, directions=["left"]))
        self.work = replace(self.work, visual_decisions=False)
        with self.assertRaises(Rejected):
            await self.play()
        self.desktop.dispatch.assert_not_called()

    async def test_pause_during_choice_discards_the_key_and_preserves_one_lease(self):
        paused = asyncio.Event()

        async def decide(*args):
            if self.ask.await_count == 1:
                return READY
            if self.ask.await_count == 2:
                self.work.state.pause_generation += 1
                self.desktop.running.clear()
                paused.set()
                return {"move": "left"}
            if self.ask.await_count == 3:
                return {"move": "up"}
            return END

        self.ask.side_effect = decide
        task = asyncio.create_task(self.play())
        await asyncio.wait_for(paused.wait(), 1)
        self.assertFalse(task.done())
        self.assertEqual(self.keys(), [])
        self.desktop.running.set()
        await asyncio.wait_for(task, 1)
        self.assertEqual(self.keys(), ["up"])
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(self.ask.await_args.args[2], "changed")
        self.assertFalse(self.work.state.delegation)
        self.work.ui.emit.assert_called_once_with("release")

    async def test_slow_delivery_overlaps_choice_and_rechecks_after_wait(self):
        # A large interval makes this independent of wall-clock precision.
        second = asyncio.Event()

        async def decide(*args):
            if self.ask.await_count == 1:
                return READY
            if self.ask.await_count == 2:
                return {"move": "left"}
            second.set()
            return {"move": "up"}

        self.ask.side_effect = decide
        task = asyncio.create_task(self.play(Play(op="play", autonomous=True, interval_ms=3000)))
        try:
            await asyncio.wait_for(second.wait(), 1)
            self.assertEqual(self.keys(), ["left"])
            self.assertFalse(self.desktop.settle.await_args.kwargs.get("pace"))
            self.assertEqual(self.ask.await_args.args[2], "changed")
            self.assertFalse(task.done())
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertEqual(self.keys(), ["left"])
        self.assertFalse(self.work.state.delegation)

    async def test_decision_cannot_outlive_binding_dialog_or_focus(self):
        for cause in ("roundtrip", "dialog", "editing", "background", "repaint"):
            with self.subTest(cause=cause):
                self.desktop.frame = self.start
                self.desktop.controls = []

                async def change(*args, cause=cause):
                    if "board" in args[1]:
                        return READY
                    if cause == "roundtrip":
                        self.publish(surface_seq=3)
                    if cause == "dialog":
                        self.desktop.controls = [{"role": "AXButton", "modal": True}]
                    if cause == "editing":
                        self.desktop.controls = [{"role": "AXFocusedField"}]
                    if cause == "background":
                        self.publish(foreground=False)
                    if cause == "repaint":
                        self.publish(image=str(self.desktop.frame.seq))
                    return {"move": "left"}

                self.ask.side_effect = change
                with self.assertRaises(Rejected):
                    await self.play()
                self.assertEqual(self.keys(), [])

    async def test_preflight_refusal_needs_new_choice_and_stalled_clock_stops(self):
        self.ask.side_effect = [READY, {"move": "down"}, {"move": "right"}]
        self.desktop.dispatch.side_effect = ["ok", BoardNotPosted(), "ok"]
        self.desktop.settle.side_effect = UnverifiedReaction("stalled")
        with self.assertRaises(UnverifiedReaction):
            await self.play()
        self.assertEqual(self.keys(), ["down", "right"])
        self.desktop.settle.assert_awaited_once()
        self.assertEqual(self.work.state.play_until, 0)

    async def test_no_repetition_on_verified_unchanged_board(self):
        def unchanged(*args, **kw):
            self.publish()
            raise UnverifiedReaction("unchanged")

        self.desktop.settle.side_effect = unchanged
        self.ask.side_effect = [READY, {"move": "up"}, {"move": "up"}]
        with self.assertRaises(Rejected):
            await self.play()
        self.assertEqual(self.keys(), ["up"])
        self.assertNotIn("up", self.ask.await_args.args[1]["move"]["criteria"])

    async def test_unknown_delivery_is_terminal(self):
        self.ask.side_effect = [READY, {"move": "left"}]
        self.desktop.dispatch.side_effect = ["ok", UnverifiedReaction("unknown")]
        with self.assertRaises(UnverifiedReaction):
            await self.play()
        self.assertEqual(self.keys(), ["left"])
        self.desktop.settle.assert_not_awaited()

    async def test_mixed_role_ordinal_requires_stable_unique_controls(self):
        first = {"role": "AXLink", "label": "Entry", "id": "f" * 16}
        second = {"role": "AXSearchResult", "label": "Archive", "id": "b" * 16}
        self.desktop.controls = [first, second]
        self.ask.return_value = {"target": "r1", "goal": "gesture"}
        plan = await current_link(self.work, "Click the top item", "speech")
        self.assertEqual(plan.alternatives[0].id, second["id"])
        self.assertIsNone(plan._routine)
        self.desktop.controls = [first, second | {"label": "ENTRY"}]
        self.assertIsNone(await current_link(self.work, "Click the top item", "speech"))
        self.desktop.dispatch.assert_not_called()
        a, b = (ControlBinding(c["id"], c["role"], c["label"], "other", False) for c in (first, second))
        view = replace(self.start, bindings=(a, b))
        shifted = replace(view, image="other", bindings=(b, a))
        self.assertFalse(NativeDesktop._same_control({"op": "press", "id": a.id}, view, shifted))

    async def test_window_modifier_is_independent_of_the_selected_object(self):
        entries = tuple(
            WindowEntry(key=x * 16, name="Browser", front=x == "a", relations=[side])
            for x, side in (("a", "left"), ("b", "right"))
        )
        votes = dict(routing="follow", distinction="right", window="w1", visibility="present")
        for reference, choice in (("content", "w0"), ("window", "w1"), ("unclear", "ask")):
            route = WindowRoute.snapshot(self.start, entries, None)
            self.ask.return_value = {"reference": reference}
            resolved = await route.resolve_reference(self.work.models, {}, votes)
            route.choose(resolved, "command")
            self.assertEqual(route.choice, choice)

    async def test_move_shape_repair_cannot_override_valid_stop_or_denial(self):
        gateway = DesktopModels(config(), Mock())
        gateway._decision = AsyncMock()
        gateway._decision.ask.return_value = {}
        gateway._reasoning = AsyncMock()
        q = {"move": question("Next?", {"left": "Move", "blocked": "Stop"})}
        gateway._reasoning.resolve.side_effect = [{"move": "blocked", "extra": True}, {"move": "left"}]
        with self.assertRaises(Rejected):
            await gateway.ask({"previous_move": None}, q, "image")
        self.assertEqual(gateway._reasoning.resolve.await_count, 2)
        gateway._reasoning.resolve.side_effect = [{"move": "blocked"}]
        self.assertEqual(await gateway.ask({"previous_move": None}, q, "image"), {"move": "blocked"})
        self.assertEqual(gateway._reasoning.resolve.await_count, 3)
