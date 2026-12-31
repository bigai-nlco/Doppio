"""Task window selection and lifecycle. No providers or live host operations."""

import asyncio
import time
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.adapters.desktop import NativeDesktop
from doppio.core.selection import select
from doppio.core.workflows.windows import WindowRoute, supports_paging
from doppio.domain.actions import Key, Plan
from doppio.domain.context import Conversation, Frame, ScreenAnswer, WindowSubject
from doppio.domain.decisions import MissingTarget, Rejected
from doppio.domain.events import Controls, Observation, Receipt, WindowEntry
from doppio.runtime import Session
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


class WindowAdapter(unittest.IsolatedAsyncioTestCase):
    def test_document_memory_ends_on_switch_replacement_expiry_or_suspend(self):
        frame = Frame(3, "one", "editor", "image", 0, surface_seq=2)
        answer = ScreenAnswer.remember(frame, "Aster")
        self.assertEqual(answer.resolve(frame), "Aster")
        self.assertIsNone(answer.resolve(Frame(4, "two", "editor", "image", 0, surface_seq=2)))
        self.assertIsNone(answer.resolve(Frame(5, "one", "editor", "image", 0, surface_seq=5)))
        self.assertIsNone(ScreenAnswer(answer.surface, answer.text, 0).resolve(frame))
        self.assertIsNone(ScreenAnswer.remember(frame, "x" * 121))
        state = Conversation(screen_answer=answer)
        state.suspend()
        self.assertIsNone(state.screen_answer)

    async def test_selection_reference_never_authorizes_a_style_or_a_substring(self):
        state = dict(
            current_request="Select that word",
            available_ops=["select_text"],
            source="typed",
            screen_answer="Aster",
        )
        decider = Mock()
        decider.ask = AsyncMock(return_value=dict(safe="allow", scope_a0="routine", matches="yes"))
        request = plan("select_text", text="Aster")
        self.assertEqual(await select(decider, request, state, "pixels"), request.alternatives[0])
        for wrong in (
            plan("select_text", text="Ast"),
            plan("select_text", text="Aster", then=dict(op="style_text", style="bold", enabled=True)),
        ):
            with self.assertRaises(MissingTarget):
                await select(decider, wrong, state, "pixels")
        decider.ask.assert_awaited_once()

    def test_page_navigation_is_not_a_shortcut(self):
        for key in ("pageup", "pagedown"):
            self.assertEqual(Key(op="key", key=key).modifiers, [])
            with self.assertRaises(ValidationError):
                Key(op="key", key=key, modifiers=["cmd"])

    def setUp(self):
        self.emitted = []
        self.desktop = NativeDesktop(
            lambda event, **kw: self.emitted.append((event, kw)), Mock(), Mock(), lambda: True
        )
        self.desktop.observe(frame())

    async def request(self, present=False):
        task = asyncio.create_task(self.desktop.target_window(B, present=present))
        await asyncio.sleep(0)
        self.assertEqual(self.emitted[0][0], "target_window")
        action = self.emitted[0][1]
        self.assertEqual(
            (action["key"], action["present"], action["seq"]), (B, present, self.desktop.frame.seq)
        )
        return task, action["id"]

    def receipt(self, token, result="ok"):
        self.desktop.receive(Receipt(event="receipt", epoch=1, id=token, result=result))

    async def finish_in_static_sheet(self):
        self.dialog_route()
        press = asyncio.create_task(
            self.desktop.dispatch(dict(op="press", id=B), self.desktop.frame, routine=True)
        )
        await asyncio.sleep(0)
        ((event, action),) = self.emitted
        self.assertEqual(event, "action")
        self.desktop.observe(frame(3))
        scan = Controls(
            event="controls", epoch=1, window="window-" + A, seq=3, items=[], static_sheet=True
        )
        # The result can be scanned before the press receipt arrives.
        self.desktop.labels(scan)
        self.receipt(action["id"])
        await press
        self.emitted.clear()
        return scan

    async def test_static_sheet_fences_only_the_originating_turn_across_repaints(self):
        await self.finish_in_static_sheet()
        self.desktop.observe(frame(4))
        async with asyncio.timeout(1):
            with self.assertRaises(MissingTarget):
                await self.desktop.target_window(B, present=False)
            with self.assertRaises(Rejected):
                await self.desktop.dispatch(dict(op="open", target="preview"), self.desktop.frame)
        self.assertFalse(self.emitted)

    async def test_static_sheet_allows_new_background_read_after_rescan(self):
        scan = await self.finish_in_static_sheet()
        self.desktop.revoke()
        self.desktop.labels(scan)
        self.assertTrue(self.desktop.modal_active)
        task, token = await self.request()
        self.receipt(token)
        self.desktop.observe(frame(4, B, foreground=False))
        self.assertEqual((await task).target, B)

    async def test_static_sheet_next_turn_can_launch_but_cannot_type_into_result(self):
        await self.finish_in_static_sheet()
        self.desktop.revoke()
        self.assertTrue(self.desktop.frame.wait_scan.static_sheet)
        async with asyncio.timeout(1):
            with self.assertRaises(Rejected):
                await self.desktop.dispatch(dict(op="type", text="example"), self.desktop.frame)
        self.assertFalse(self.emitted)
        launch = asyncio.create_task(
            self.desktop.dispatch(dict(op="open", target="preview"), self.desktop.frame, routine=True)
        )
        await asyncio.sleep(0)
        if launch.done():
            await launch
        ((event, action),) = self.emitted
        self.assertEqual((event, action["action"]), ("action", dict(op="open", target="preview")))
        self.receipt(action["id"])
        await launch

    async def test_both_receipt_and_exact_window_image_required_in_either_order(self):
        task, token = await self.request()
        self.desktop.observe(frame(2, B, foreground=False))
        self.receipt("stale")
        await asyncio.sleep(0)
        self.assertFalse(task.done())
        self.receipt(token)
        self.assertEqual((await task).target, B)
        self.assertFalse(self.desktop.frame.foreground)
        self.emitted.clear()
        back, token = await self.request(True)
        self.receipt(token)
        self.desktop.observe(frame(3, B, foreground=False))
        await asyncio.sleep(0)
        self.assertFalse(back.done())
        self.desktop.observe(
            frame(
                4,
                B,
                windows=(
                    WINDOWS[0].model_copy(update={"front": False}),
                    WINDOWS[1].model_copy(update={"front": True}),
                ),
            )
        )
        self.assertTrue((await back).foreground)

    async def test_wrong_window_after_switch_is_never_reused(self):
        task, token = await self.request()
        self.receipt(token)
        self.desktop.observe(frame(2, C))
        with self.assertRaises(MissingTarget):
            await task
        self.assertFalse(self.desktop.pending)

    async def test_expiry_revocation_and_unknown_target(self):
        with self.assertRaises(MissingTarget):
            await self.desktop.target_window(C, present=True)
        self.assertFalse(self.emitted)
        task, token = await self.request()
        self.desktop.revoke()
        self.receipt(token)
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(self.desktop.pending)

    async def test_background_rejects_raw_input_and_unlisted_controls(self):
        self.desktop.observe(frame(2, B, foreground=False))
        for data in [
            {"op": "type"},
            {"op": "canvas_text"},
            {"op": "click"},
            {"op": "key"},
            {"op": "send"},
            {"op": "open"},
            {"op": "press", "id": A},
        ]:
            with self.assertRaises(Rejected):
                await self.desktop.dispatch(data, self.desktop.frame, routine=True)
        self.assertFalse(self.emitted)

    async def test_returning_to_foreground_cannot_restore_a_stale_window_choice(self):
        route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, None)
        route.choice, route.distinction, route.visibility = "w0", "front", "inspect"
        self.desktop.observe(frame(2, B, foreground=False))
        self.desktop.observe(frame(3))
        with self.assertRaises(MissingTarget):
            await route.bind(Mock(desktop=self.desktop), "command")
        self.assertFalse(self.emitted)

    def dialog_route(self, seq=2, *, modal=True, incomplete=False, sequenced=True):
        entries = WINDOWS + (WindowEntry(key=C, name="TextEdit", front=False),)
        self.desktop.observe(frame(seq, windows=entries))
        self.desktop.labels(
            Controls(
                event="controls",
                epoch=1,
                window="window-" + A,
                seq=seq if sequenced else None,
                incomplete=incomplete,
                items=[]
                if incomplete
                else [dict(role="AXButton", id=B, label="Private title", modal=modal, enabled=True)],
            )
        )
        return WindowRoute.snapshot(self.desktop.frame, entries, None)

    async def test_scoped_dialog_is_only_a_foreground_hint(self):
        route = self.dialog_route()
        questions = {}
        route.include(questions)
        context = route.routing_context()
        self.assertTrue(context["foreground_dialog"])
        self.assertIn("active modal dialog", questions["window"]["criteria"]["w0"])
        self.assertNotIn("dialog", questions["window"]["criteria"]["w2"])
        self.assertNotIn("w0", context["unique_choices"])
        for value in (A, B, C, "Private title", route.frame.image):
            self.assertNotIn(value, str((context, questions)))
        work = Mock(desktop=self.desktop)
        for choice, distinction in (("ask", "front"), ("w0", "unclear"), ("w2", "front")):
            route.choice, route.distinction = choice, distinction
            with self.assertRaises(MissingTarget):
                await route.bind(work, "command")
        route.choice, route.distinction = "w0", "front"
        self.assertEqual(await route.bind(work, "command"), "command")
        self.assertFalse(self.emitted)

    def test_dialog_hint_needs_complete_sequenced_modal_controls(self):
        for seq, kwargs in enumerate(
            (dict(modal=False), dict(incomplete=True), dict(sequenced=False)), 2
        ):
            route = self.dialog_route(seq, **kwargs)
            self.assertNotIn("foreground_dialog", route.routing_context())

    async def test_dialog_replaced_during_window_vote_revokes_choice(self):
        route = self.dialog_route()
        route.choice, route.distinction = "w0", "front"
        self.dialog_route(3, modal=False)
        with self.assertRaises(MissingTarget):
            await route.bind(Mock(desktop=self.desktop), "command")
        self.assertFalse(self.emitted)

    def test_current_document_is_a_foreground_reference_even_with_duplicate_apps(self):
        windows = WINDOWS + (WindowEntry(key=C, name="TextEdit", front=False),)
        route = WindowRoute.snapshot(self.desktop.frame, windows, C)
        questions = {}
        route.include(questions)
        self.assertIn("this document", questions["distinction"]["criteria"]["front"])
        self.assertIn("foreground window", questions["window"]["instructions"])
        self.assertEqual(route.routing_context()["front_choice"], "w0")
        self.assertEqual(route.routing_context()["last_task_choice"], "w2")
        self.assertNotIn(C, str(route.routing_context()))
        self.assertNotIn("w0", route.routing_context()["unique_choices"])

    def test_present_hint_requires_a_listed_background_task(self):
        for previous, choice in ((None, None), (C, None), (A, "w0"), (B, "w1")):
            with self.subTest(previous=previous):
                route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, previous)
                questions = {}
                route.include(questions)
                self.assertEqual(route.routing_context().get("last_task_choice"), choice)
                self.assertEqual(
                    "present the previous task window" in questions["window"]["instructions"],
                    previous == B,
                )
                self.assertFalse(route.choice)
                self.assertFalse(route.visibility)

    def test_reference_tracks_one_window_across_geometry_but_is_not_a_dispatch_key(self):
        before = WINDOWS[0].model_copy(update={"reference": C})
        moved = before.model_copy(update={"key": B, "front": False})
        replacement = before.model_copy(update={"reference": B})
        subject = WindowSubject(before, time.monotonic() + 90)
        self.assertEqual(subject.resolve((replacement, moved)), B)
        self.assertIsNone(subject.resolve((replacement,)))
        self.assertIsNone(subject.resolve((before, moved)))
        self.assertIsNone(subject.resolve((moved.model_copy(update={"name": "New"}),)))
        route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, None)
        route.recall(WindowSubject(WINDOWS[0], time.monotonic() - 1))
        self.assertNotIn("last_task_choice", route.routing_context())
        route.recall(subject)
        self.assertNotIn(C, str(route.routing_context()))
        self.assertNotIn("last_task_choice", route.routing_context())

    def test_only_an_unambiguous_enabled_native_button_is_eligible(self):
        frame = self.desktop.frame
        item = dict(id=A, role="AXButton", label="Close")
        close = item | {"window_action": "close"}
        for items in [
            [item],
            [close, close | {"id": B}],
            [close | {"enabled": False}],
            [close | {"modal": True}],
            [close | {"role": "AXLink"}],
        ]:
            with self.subTest(items=items):
                self.desktop.labels(
                    Controls(event="controls", epoch=1, seq=frame.seq, window=frame.window, items=items)
                )
                route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, None)
                route.nominate(self.desktop.controls)
                self.assertFalse(route.buttons)

    def test_keys_and_roles_are_bounded(self):
        for value in ["../path", "A" * 16, None, "x", "a" * 17]:
            with self.assertRaises(ValidationError):
                WindowEntry(key=value, name="Preview", front=False)
        invalid = WINDOWS + (WINDOWS[0],)
        self.assertIsNone(WindowRoute.snapshot(self.desktop.frame, invalid, None))
        self.assertIsNone(WindowRoute.snapshot(Frame(1, "id", "a", "", time.monotonic()), WINDOWS, None))
        route = WindowRoute.snapshot(self.desktop.frame, WINDOWS, B)
        questions = {}
        route.include(questions)
        self.assertNotIn(A, str(questions))
        self.assertNotIn(B, str(questions))
        self.assertNotIn(self.desktop.frame.image, str(questions))
        self.assertIn("last task", questions["window"]["criteria"]["w1"])

    def test_foreground_hint_is_scoped_to_the_captured_window_and_contains_no_document_data(self):
        duplicate = tuple(WindowEntry(key=k, name="Editor", front=k == A) for k in (A, B))
        for foreground in (True, False):
            target = A if foreground else B
            view = Frame(
                1,
                "private",
                "example",
                "screenshot",
                time.monotonic(),
                target=target,
                foreground=foreground,
            )
            route = WindowRoute.snapshot(view, duplicate, None)
            questions = {}
            route.include(questions, workspace="timeline")
            choices = questions["window"]["criteria"]
            self.assertEqual("active timeline" in choices["w0"], foreground)
            self.assertNotIn("active timeline", choices["w1"])
            self.assertNotIn("private", str(questions))
            self.assertNotIn("screenshot", str(questions))
            self.assertNotIn(target, str(questions))
            route.include(questions, workspace="unverified workspace title")
            self.assertNotIn("unverified workspace title", str(questions))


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

    async def test_observed_launch_replaces_old_subject_for_spoken_followup(self):
        self.session.state.subject = WindowSubject(WINDOWS[0], time.monotonic() + 90)
        self.models.ask.return_value.update(
            window="none", routing="launch", direct_target="d0", direct_scope="single"
        )
        self.send("say", text="Open Preview")
        await self.drain()
        (action,) = self.emitted("action")
        self.assertEqual(action["action"], {"op": "open", "target": "preview"})
        self.send("receipt", id=action["id"], result="ok", posted_at_ns=100)
        windows = [
            WindowEntry(key=B, reference=C, name="Preview", front=True),
            WindowEntry(key=A, name="TextEdit", front=False),
        ]
        self.session.accept(
            frame(2, B, windows=windows).model_copy(
                update={"app": "com.apple.Preview", "captured_at_ns": 200}
            )
        )
        await self.drain()
        self.assertEqual(self.session.state.task_window, B)
        self.send(
            "controls",
            seq=2,
            window="window-" + B,
            items=[
                dict(id=A, role="AXButton", label="Settings"),
            ],
        )
        self.models.ask.return_value = dict(
            intent="command", routing="general", window="w0", visibility="present"
        )
        self.session.submit("打开它的设置界面", "speech")
        await asyncio.wait_for(self.session.jobs["work"], 1)
        self.assertEqual(self.models.ask.await_count, 2)
        context = self.models.ask.await_args.args[0]
        self.assertEqual(context["last_task_choice"], "w0")
        self.assertEqual(context["last_discussed_window"]["application"], "Preview")
        self.assertEqual(context["last_requested_destination"], "preview")
        self.assertNotIn(C, str(context))
        self.assertEqual(self.models.reason.await_args.args[0]["selected_window"], "Preview")
        self.assertFalse(self.emitted("question") or self.emitted("target_window"))

    async def test_speculation_cannot_raise_and_interruption_retires_selection(self):
        self.models.ask.return_value["visibility"] = "present"
        self.session.intents.prepare("Circle the icon in Preview")
        await asyncio.wait_for(self.session.jobs["intent"], 1)
        self.assertFalse(self.emitted("target_window"))
        self.session.submit("Circle the icon in Preview", "speech")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.assertTrue(choice["present"])
        self.models.reason.assert_not_called()
        self.send("takeover", serial=7)
        self.send("receipt", id=choice["id"], result="ok")
        self.session.accept(frame(2, B))
        await self.drain()
        self.models.reason.assert_not_called()
        self.assertFalse(self.emitted("action"))

    async def present_for_guidance(self, text):
        self.models.ask.return_value.update(visibility="present")
        self.session.accept(frame(2, B, foreground=False))
        self.session.state.task_window = B
        self.session.submit(text, "speech")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.assertEqual((choice["key"], choice["present"]), (B, True))
        self.models.reason.assert_not_awaited()
        self.send("receipt", id=choice["id"], result="ok")
        windows = tuple(w.model_copy(update={"front": w.key == B}) for w in WINDOWS)
        self.session.accept(frame(3, B, windows=windows))
        self.send(
            "controls",
            seq=3,
            window="window-" + B,
            items=[dict(id=C, role="AXButton", label="Export")],
        )
        await self.drain()

    async def test_background_history_does_not_override_an_explicit_foreground_target(self):
        self.session.accept(frame(2, B, foreground=False))
        self.session.state.task_window = B
        self.models.ask.return_value.update(window="w0", visibility="present")
        self.session.submit("Point to the toolbar in the front window.", "speech")
        await self.drain()
        self.models.ask.assert_awaited_once()
        self.assertEqual(self.models.ask.await_args.args[0]["last_task_choice"], "w1")
        (choice,) = self.emitted("target_window")
        self.assertEqual((choice["key"], choice["present"]), (A, False))
        self.models.reason.assert_not_awaited()
        self.assertFalse(self.emitted("action"))

    async def test_spoken_annotation_after_present_cannot_propose_input(self):
        # A coarse command vote and even an approving selector cannot grant a press.
        self.models.reason.return_value = plan("press", id=C)
        await self.present_for_guidance("请把刚才的窗口切到前台，用箭头标出导出按钮。")
        self.assertFalse(self.emitted("action"))
        self.models.ask.assert_awaited_once()
        questions = self.models.ask.await_args.args[1]
        self.assertEqual(set(questions), {"intent", "window", "visibility"})
        self.assertNotIn("guide", questions["intent"]["criteria"])
        self.models.reason.assert_awaited_once()
        call = self.models.reason.await_args
        self.assertEqual(call.kwargs["mode"], "guide")
        self.assertEqual(call.args[1], "image-3")
        self.assertNotIn("controls", call.args[0])
        self.assertIn("overlay", call.args[0]["available_ops"])
        self.assertFalse({"press", "click", "open", "key", "type"} & set(call.args[0]["available_ops"]))
        self.models.select.assert_not_awaited()

    async def test_spoken_annotation_without_app_routing_rejects_a_keyboard_shortcut(self):
        self.session.intents.route_applications = False
        self.models.ask.return_value.pop("routing")
        self.models.reason.return_value = plan("key", key="e", modifiers=["cmd"])
        await self.present_for_guidance("Bring the previous window forward and circle the Export icon.")
        self.assertFalse(self.emitted("action"))
        self.models.ask.assert_awaited_once()
        self.assertEqual(set(self.models.ask.await_args.args[1]), {"intent", "window", "visibility"})
        self.models.reason.assert_awaited_once()
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()

    async def test_read_only_route_survives_present_and_clears_on_takeover(self):
        self.models.ask.return_value.update(routing="guide")
        self.models.reason.return_value = plan(
            "overlay", marks=[dict(id="cue", shape="ring", x=0.2, y=0.4)]
        )
        await self.present_for_guidance("Trae la ventana al frente y señala el botón de exportar.")
        self.models.ask.assert_awaited_once()
        self.assertIn("guide", self.models.ask.await_args.args[1]["routing"]["criteria"])
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_awaited_once()
        (overlay,) = self.emitted("overlay")
        self.assertEqual(overlay["window"], "window-" + B)
        self.assertEqual(overlay["marks"][0]["id"], "cue")
        self.send("takeover", serial=1)
        self.assertEqual(self.emitted("overlay")[-1]["marks"], [])
        self.assertFalse(self.emitted("action"))

    async def test_guide_uses_existing_voice_vote_without_a_launch_registry(self):
        self.session.intents.route_applications = False

        def vote(state, questions):
            intent = "guide" if "guide" in questions["intent"]["criteria"] else "command"
            return dict(intent=intent, window="w1", visibility="present")

        self.models.ask.side_effect = vote
        self.models.reason.return_value = plan("click", x=0.4, y=0.2)
        await self.present_for_guidance("Zeige mir die Schaltfläche zum Exportieren.")
        self.models.ask.assert_awaited_once()
        self.assertFalse(self.emitted("action"))
        questions = self.models.ask.await_args.args[1]
        self.assertNotIn("routing", questions)
        self.assertIn("guide", questions["intent"]["criteria"])
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()

    async def test_new_launch_can_leave_a_persistent_static_sheet(self):
        self.send("controls", seq=1, window="window-" + A, items=[], static_sheet=True)
        self.models.ask.return_value.update(
            window="none", routing="launch", direct_target="d0", direct_scope="single"
        )
        self.send("say", text="Open Preview")
        await self.drain()
        (action,) = self.emitted("action")
        self.assertEqual(action["action"], {"op": "open", "target": "preview"})

    async def test_new_read_routes_away_from_a_persistent_static_sheet(self):
        self.send("controls", seq=1, window="window-" + A, items=[], static_sheet=True)
        self.send("say", text="Read Preview in the background")
        self.send("controls", seq=1, window="window-" + A, items=[], static_sheet=True)
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.assertEqual((choice["key"], choice["present"]), (B, False))
        self.send("receipt", id=choice["id"], result="ok")
        self.session.accept(frame(2, B, foreground=False))
        self.send("controls", seq=2, window="window-" + B, items=[])
        await self.drain()
        self.assertEqual(self.models.reason.await_args.args[1], "image-2")
        self.assertFalse(self.emitted("action"))

    async def test_only_target_pixels_reach_planning_and_no_background_raw_actions(self):
        self.send("say", text="Read Preview in the background")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.assertFalse(choice["present"])
        self.models.reason.assert_not_called()
        self.send("receipt", id=choice["id"], result="ok")
        self.session.accept(frame(2, B, foreground=False))
        self.send("controls", seq=2, window="window-" + B, items=[])
        await self.drain()
        state, image = self.models.reason.await_args.args
        self.assertEqual(image, "image-2")
        self.assertTrue(state["background"])
        self.assertFalse(
            set(state["available_ops"]) & {"open", "type", "click", "press", "overlay", "send_visible"}
        )
        self.assertNotIn("windows", state)
        self.assertEqual(self.session.state.task_window, B)
        self.assertFalse(self.emitted("action"))

    async def test_brief_window_command_batches_direction_and_route_before_planning(self):
        self.models.ask.return_value.update(window="w0")
        self.send("say", text="Inspect")
        await self.drain()
        self.models.ask.assert_awaited_once()
        questions = self.models.ask.await_args.args[1]
        self.assertTrue({"window", "intent", "routing"} <= questions.keys())
        self.assertIn("left", questions["intent"]["criteria"])
        self.models.reason.assert_awaited_once()
        self.assertFalse(self.emitted("target_window"))

    async def test_late_scan_can_resolve_one_cold_foreground_ambiguity(self):
        def vote(state, questions, *_):
            if self.models.ask.await_count == 1:
                self.send(
                    "controls",
                    seq=1,
                    window="window-" + A,
                    items=[dict(id="f" * 16, role="AXFocusedField", label="Private text")],
                )
                return dict(routing="general", window="ask", visibility="inspect")
            self.assertTrue(state["foreground_editor"])
            return dict(routing="general", window="w0", visibility="inspect")

        self.models.ask.side_effect = vote
        self.send("say", text="Select the last word of this paragraph.")
        await self.drain()
        self.assertEqual(self.models.ask.await_count, 2)
        self.assertEqual(self.session.state.task_window, A)
        self.assertFalse(self.emitted("target_window"))

    async def test_late_window_resolution_cannot_widen_guidance_to_a_press(self):
        def vote(state, questions, *_):
            if self.models.ask.await_count == 1:
                self.send(
                    "controls",
                    seq=1,
                    window="window-" + A,
                    items=[dict(id=C, role="AXButton", label="Next")],
                )
                return dict(intent="command", routing="guide", window="ask", visibility="inspect")
            return dict(
                intent="command",
                routing="general",
                window="w0",
                visibility="present",
                direct_target="button",
                direct_scope="single",
                button_goal="gesture",
            )

        self.models.ask.side_effect = vote
        self.models.reason.return_value = plan("press", id=C)
        self.session.submit("Zeig mir die Schaltfläche Next", "speech")
        await self.drain()
        self.assertEqual(self.models.ask.await_count, 2)
        self.assertFalse(self.emitted("action"))
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()

    async def test_identical_app_labels_require_disambiguation(self):
        self.session.accept(
            frame(2, windows=WINDOWS + (WindowEntry(key=C, name="Preview", front=False),))
        )
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "ask"}], "say": "Which window?"}
        )
        self.send("say", text="Read Preview")
        await self.drain()
        self.assertFalse(self.emitted("question") or self.emitted("error"))
        self.assertFalse(self.emitted("target_window") or self.emitted("action"))
        self.assertEqual(len(self.emitted("reply")), 1)
        self.assertIsNone(self.session.state.clarification)
        self.models.reason.assert_not_awaited()

    def front(self, seq, key=A, reference=C):
        entries = (WindowEntry(key=key, name="TextEdit", reference=reference, front=True), WINDOWS[1])
        self.session.accept(frame(seq, key, windows=entries))
        self.send(
            "controls",
            seq=seq,
            window="window-" + key,
            items=[dict(id=A, role="AXButton", label="Close", window_action="close")],
        )

    def document(self, seq):
        self.session.accept(frame(seq))
        self.send(
            "controls",
            seq=seq,
            window="window-" + A,
            items=[dict(id=B, role="AXFocusedField", label="Editor")],
        )

    async def test_independent_editor_probe_does_not_restore_any_form_or_button(self):
        self.document(2)
        self.send("controls", window="window-" + A, seq=2, items=[], incomplete=True, document_focus=B)
        self.assertTrue(self.session.frame.controls_incomplete)
        self.assertEqual(self.session.frame.bindings, ())
        self.assertFalse(self.session.desktop.controls)
        self.models.ask.return_value.update(window="w0", document="scroll_down", lines="n4")
        self.send("say", text="Scroll the document down four lines")
        await self.drain()
        (scroll,) = self.emitted("action")
        self.assertEqual(scroll["action"], dict(op="scroll", x=0.5, y=0.5, lines=-4))
        self.models.reason.assert_not_called()
        self.send("receipt", id=scroll["id"], result="ok")
        self.session.accept(frame(3))
        self.assertIsNone(self.session.frame.document_focus)
        await self.drain()
        self.session.accept(frame(4).model_copy(update={"app": "com.google.Chrome"}))
        self.send("controls", window="window-" + A, seq=4, items=[], incomplete=True, document_focus=B)
        self.assertIsNone(self.session.frame.document_focus)

    async def test_cold_focus_probe_wakes_intent_without_approving_a_field(self):
        self.models.ask.return_value.update(window="w0", document="underline_on")
        self.send("say", text='Unterstreiche "Orion"')
        await self.drain()
        self.models.ask.assert_not_awaited()
        self.send("controls", window="window-" + A, seq=1, items=[], incomplete=True, document_focus=B)
        await self.drain()
        self.assertFalse(self.session.desktop.controls)
        self.assertTrue(self.session.frame.controls_incomplete)
        self.assertIn("underline_on", self.models.ask.await_args.args[1]["document"]["criteria"])
        self.models.reason.assert_not_called()
        self.models.select.assert_awaited_once()
        (action,) = self.emitted("action")
        self.assertEqual(action["action"]["op"], "select_text")
        self.assertEqual(action["action"]["text"], "Orion")
        self.assertFalse(self.emitted("question"))
        self.send("receipt", id=action["id"], result="Input refused", reason="held", delivery="none")
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 1)

    def probe(self, seq, token=B):
        self.send(
            "controls", window="window-" + A, seq=seq, items=[], incomplete=True, document_focus=token
        )

    async def test_document_repaint_waits_for_new_focus_without_planning_another_gesture(self):
        self.probe(1)

        def blink(*_):
            self.session.accept(frame(2))
            return dict(
                intent="command",
                routing="general",
                window="w0",
                visibility="inspect",
                document="scroll_down",
                lines="n5",
            )

        self.models.ask.side_effect = blink
        self.send("say", text="Scroll down five lines")
        await self.drain()
        self.assertFalse(self.emitted("action"))
        self.probe(2)
        await self.drain()
        (scroll,) = self.emitted("action")
        self.assertEqual(
            (scroll["document_focus"], scroll["seq"], scroll["action"]["lines"]), (B, 2, -5)
        )
        self.models.ask.assert_awaited_once()
        self.models.reason.assert_not_called()
        self.models.select.assert_not_called()

    async def test_negative_probe_then_same_editor_cannot_restore_prior_vote(self):
        self.probe(1)

        def change(*_):
            self.session.accept(frame(2))
            self.probe(2, None)
            self.session.accept(frame(3))
            self.probe(3)
            return dict(
                intent="command", routing="general", window="w0", visibility="inspect", document="pageup"
            )

        self.models.ask.side_effect = change
        self.send("say", text="Page up")
        await self.drain()
        self.assertFalse(self.emitted("action"))
        self.models.reason.assert_not_called()

    async def verified_selection(self):
        self.probe(1)
        self.models.ask.return_value.update(window="w0", document="select", document_scope="exact")
        self.send("say", text='Select "Cedar"')
        await self.drain()
        (select,) = self.emitted("action")
        self.assertEqual(select["action"], {"op": "select_text", "text": "Cedar", "then": None})
        self.send("receipt", id=select["id"], result="ok", info="Exact selection verified.")
        await self.drain()
        self.assertIsNotNone(self.session.state.selection)

    async def test_one_followup_uses_just_the_selection_verified_on_the_previous_turn(self):
        await self.verified_selection()
        self.session.accept(frame(2))
        self.probe(2)
        self.models.ask.return_value.update(document="bold_on")
        self.send("say", text="给它加上粗体")
        await self.drain()
        self.assertIn("bold_on", self.models.ask.await_args.args[1]["document"]["criteria"])
        _, style = self.emitted("action")
        self.assertEqual(style["action"], dict(op="style_text", style="bold", enabled=True))
        self.assertEqual(style["document_focus"], B)
        self.send("receipt", id=style["id"], result="ok", info="Style verified.")
        await self.drain()
        self.assertIsNone(self.session.state.selection)
        self.assertEqual(self.models.ask.await_count, 2)
        self.models.reason.assert_not_called()
        self.models.select.assert_not_called()

    async def test_takeover_drops_selection_reference(self):
        await self.verified_selection()
        self.send("takeover", serial=1)
        self.assertIsNone(self.session.state.selection)

    async def test_editor_reference_bridges_recovered_inventory_without_granting_form_actions(self):
        await self.verified_selection()
        self.session.accept(frame(2))
        self.send(
            "controls",
            window="window-" + A,
            seq=2,
            document_focus=B,
            items=[dict(id=C, role="AXFocusedField", label="Document")],
        )
        self.models.ask.return_value.update(document="underline_on")
        self.send("say", text="Add underline to it")
        await self.drain()
        self.assertIn("underline_on", self.models.ask.await_args.args[1]["document"]["criteria"])
        self.assertEqual(
            [e["action"]["op"] for e in self.emitted("action")], ["select_text", "style_text"]
        )
        self.models.select.assert_not_called()
        self.models.reason.assert_not_called()

    async def test_style_without_any_verified_effect_does_not_select_the_passage(self):
        self.probe(1)
        self.models.ask.return_value.update(window="w0", document="other_style")
        self.send("say", text='Use small caps for "Ash"')
        await self.drain()
        self.assertTrue(self.emitted("reply"))
        self.assertFalse(self.emitted("action") or self.emitted("question") or self.emitted("error"))
        self.models.select.assert_not_called()
        self.models.reason.assert_not_called()

    def test_native_focus_cannot_attach_to_a_modal_competing_fields_or_browser(self):
        field = dict(id=A, role="AXFocusedField", label="Body")
        for extra in (
            {"items": [field, dict(field, id=B)]},
            {"items": [dict(field, modal=True)]},
            {"items": [field], "service": "other"},
            {"items": [dict(field, enabled=False)]},
        ):
            with self.assertRaises(ValidationError):
                Controls(event="controls", epoch=1, window=A, document_focus=B, seq=2, **extra)

    async def test_selection_without_readback_never_gets_a_style(self):
        self.probe(1)
        self.models.ask.return_value.update(window="w0", document="italic_on", document_scope="exact")
        self.send("say", text='Italicize "Cedar"')
        await self.drain()
        (select,) = self.emitted("action")
        self.send("receipt", id=select["id"], result="ok", info="input dispatched")
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertIsNone(self.session.state.selection)
        self.models.reason.assert_not_called()

    async def test_nested_style_survives_only_a_verified_editor_repaint(self):
        self.probe(1)
        self.models.ask.return_value.update(
            window="w0", document="underline_off", document_scope="exact"
        )
        self.send("say", text='Remove underline from "Alder"')
        await self.drain()
        (select,) = self.emitted("action")
        self.session.accept(frame(2))
        self.probe(2)
        self.send("receipt", id=select["id"], result="ok", info="Exact selection verified.")
        await self.drain()
        _, style = self.emitted("action")
        self.assertEqual(style["action"], select["action"]["then"])
        self.assertEqual(style["seq"], 2)
        self.assertIsNone(self.session.state.selection)
        self.models.ask.assert_awaited_once()
        self.models.select.assert_not_called()
        self.models.reason.assert_not_called()

    async def test_ambiguous_document_scope_cannot_be_overruled(self):
        self.probe(1)
        self.models.ask.return_value.update(window="w0", document="literal0", document_scope="other")
        self.send("say", text='Type "Alder"')
        await self.drain()
        self.assertFalse(self.emitted("action"))
        self.models.reason.assert_not_called()
        self.models.select.assert_not_called()

    async def test_clipped_document_range_ends_with_feedback_and_no_retry(self):
        self.probe(1)
        self.models.ask.return_value.update(window="w0", document="select", document_scope="exact")
        self.send("say", text='Select "Alder"')
        await self.drain()
        (select,) = self.emitted("action")
        self.send("receipt", id=select["id"], result="Text bounds unavailable")
        await self.drain()
        self.assertTrue(self.emitted("reply"))
        self.assertFalse(self.emitted("question") or self.emitted("error"))
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertIsNone(self.session.state.selection)
        self.models.reason.assert_not_called()

    async def test_focused_native_style_cannot_survive_a_change_of_editor(self):
        self.send("controls", window="window-" + A, seq=1, items=[], incomplete=True, document_focus=B)

        def switch(state, questions, *_):
            self.assertIn("bold_on", questions["document"]["criteria"])
            self.session.accept(frame(2))
            self.send(
                "controls", window="window-" + A, seq=2, items=[], incomplete=True, document_focus=C
            )
            return dict(
                intent="command",
                routing="general",
                window="w0",
                visibility="inspect",
                document="bold_on",
            )

        self.models.ask.side_effect = switch
        self.send("say", text="把“远行”设为粗体")
        await self.drain()
        self.models.ask.assert_awaited_once()
        self.assertFalse(self.emitted("action"))

    async def test_settled_navigation_repeats_and_reverses_without_replanning(self):
        self.document(2)
        for index, (request, choice, lines) in enumerate(
            [
                ("Scroll down six lines", "scroll_down", -6),
                ("Again", "repeat_view", -6),
                ("反过来", "reverse_view", 6),
            ]
        ):
            self.models.ask.return_value.update(
                window="w0", document=choice, lines="n6" if not index else "other"
            )
            self.send("say", text=request)
            await self.drain()
            self.assertEqual(len(self.emitted("action")), index + 1)
            action = self.emitted("action")[-1]
            self.assertEqual(action["action"]["lines"], lines)
            self.send("receipt", id=action["id"], result="ok", info="scroll dispatched")
            self.document(index + 3)
            await self.drain()
            self.assertEqual(self.session.state.viewport.lines, lines)
        self.assertEqual(self.models.ask.await_count, 3)
        self.models.reason.assert_not_called()
        self.models.select.assert_not_called()
        self.send("cancel")
        self.assertIsNone(self.session.state.viewport)

    async def test_navigation_needs_new_evidence_and_never_replays_after_a_refusal(self):
        self.document(2)
        self.models.ask.return_value.update(window="w0", document="pagedown", lines="other")
        self.send("say", text="Show the next page")
        await self.drain()
        (action,) = self.emitted("action")
        self.send("receipt", id=action["id"], result="Input refused", reason="held", delivery="none")
        await self.drain()
        self.assertIsNone(self.session.state.viewport)
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertFalse(self.emitted("question"))

    async def test_read_answer_becomes_only_a_selection_candidate_on_that_document(self):
        self.document(2)
        self.models.ask.return_value.update(window="w0", routing="read")
        self.models.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Vega")
        self.send("say", text="Read the identifier")
        await self.drain()
        self.assertEqual(self.emitted("reply")[-1]["read_window"], "window-" + A)
        self.models.ask.return_value.update(routing="general", document="select_read")
        self.send("say", text="Select that word")
        await self.drain()
        (action,) = self.emitted("action")
        self.assertEqual(action["action"], dict(op="select_text", text="Vega", then=None))
        self.models.reason.assert_awaited_once()
        self.assertEqual(self.models.select.await_count, 2)

    async def test_dictation_payload_must_be_a_reviewed_slice_of_this_utterance(self):
        self.document(2)

        def decide(state, questions, *args):
            choices = questions["document"]["criteria"]
            literal = next(key for key, value in choices.items() if value == "À demain")
            return dict(
                intent="command", routing="general", window="w0", visibility="inspect", document=literal
            )

        self.models.ask.side_effect = decide
        self.send("say", text="Insère : À demain")
        await self.drain()
        (action,) = self.emitted("action")
        self.assertEqual(action["action"], dict(op="type", text="À demain"))
        self.models.reason.assert_not_called()
        self.models.select.assert_awaited_once()

    def listing(self, seq, label="Next", token=B):
        self.session.accept(frame(seq).model_copy(update={"app": "com.google.Chrome"}))
        self.send(
            "controls",
            seq=seq,
            window="window-" + A,
            service="other",
            items=[dict(id=token, role="AXLink", label=label)],
        )

    async def test_cold_listing_waits_for_document_before_choosing_a_link(self):
        self.session.accept(frame(2).model_copy(update={"app": "com.google.Chrome"}))
        self.models.ask.side_effect = [
            dict(intent="command", window="w0", routing="next_page", visibility="inspect"),
            dict(target="c0", scope="yes"),
        ]
        self.send("say", text="Next page of results")
        await self.drain()
        self.send(
            "controls", window="window-" + A, seq=2, items=[dict(id=C, role="AXButton", label="More")]
        )
        await self.drain()
        self.models.ask.assert_not_called()
        self.send(
            "controls",
            window="window-" + A,
            seq=2,
            service="other",
            items=[dict(id=B, role="AXLink", label="Next")],
        )
        await self.drain()
        (press,) = self.emitted("action")
        self.assertEqual(press["action"], dict(op="press", id=B))
        self.assertEqual(self.models.ask.await_count, 2)
        self.models.reason.assert_not_called()

    async def test_listing_peer_selection_uses_labels_and_rejects_duplicate_names(self):
        self.models.ask.side_effect = [
            dict(intent="command", window="w0", routing="next_page", visibility="inspect"),
            dict(target="c0", scope="yes"),
        ] * 2
        peer = dict(id=B, role="AXLink", label="Suivant", listing_peer=True)
        for seq, items in [(2, [peer, dict(id=C, role="AXLink", label="Suivant")]), (3, [peer])]:
            self.session.accept(frame(seq).model_copy(update={"app": "com.google.Chrome"}))
            self.send("controls", seq=seq, window="window-" + A, service="other", items=items)
            self.send("say", text="Page suivante")
            await self.drain()
            self.assertFalse(self.models.ask.await_args.args[2])
            self.assertEqual(len(self.emitted("action")), seq - 2)
        self.assertEqual(self.emitted("action")[0]["action"], dict(op="press", id=B))
        self.models.reason.assert_not_called()

    async def test_viewport_key_and_result_navigation_are_distinct(self):
        self.listing(2)
        self.models.ask.return_value.update(window="w0", routing="pagedown")
        self.send("say", text="Press Page Down")
        await self.drain()
        (key,) = self.emitted("action")
        self.assertEqual(key["action"], dict(op="key", key="pagedown", modifiers=[]))
        self.send("receipt", id=key["id"], result="ok")
        self.listing(3)
        await self.drain()
        self.models.ask.side_effect = [
            dict(intent="command", window="w0", routing="next_page", visibility="inspect"),
            dict(target="c0", scope="yes"),
        ]
        self.send("say", text="下一页")
        await self.drain()
        self.assertEqual(self.emitted("action")[-1]["action"], dict(op="press", id=B))
        self.assertEqual(self.models.ask.await_count, 3)
        route_questions = self.models.ask.await_args_list[1].args[1]
        self.assertNotIn("intent", route_questions)
        self.assertNotIn("direct_target", route_questions)
        self.models.reason.assert_not_awaited()
        self.models.select.assert_not_awaited()

    async def test_listing_does_not_confuse_an_incidental_search_box_with_an_editor(self):
        self.session.accept(frame(2).model_copy(update={"app": "com.google.Chrome"}))
        link = dict(id=B, role="AXLink", label="More results")
        box = dict(id=C, role="AXInsertField", label="Search")
        self.send("controls", seq=2, window="window-" + A, service="other", items=[link, box])
        self.models.ask.side_effect = [
            dict(intent="command", window="w0", routing="next_page", visibility="inspect"),
            dict(target="c0", scope="yes"),
        ]
        self.send("say", text="Go to the next page of results")
        await self.drain()
        (press,) = self.emitted("action")
        self.assertEqual(press["action"], dict(op="press", id=B))
        self.models.reason.assert_not_awaited()
        self.models.select.assert_not_awaited()
        for items in (
            [box],
            [link, dict(box, role="AXFocusedField")],
            [link, dict(box, tab_origin=True)],
        ):
            self.send("controls", seq=2, window="window-" + A, service="other", items=items)
            self.assertFalse(supports_paging(self.session.desktop))

    async def test_offscreen_page_lookup_uses_new_evidence_and_only_one_activation(self):
        self.listing(2, label="Resource")
        self.models.ask.side_effect = [
            dict(intent="command", window="w0", routing="next_page", visibility="inspect"),
            dict(target="reveal", scope="yes"),
            dict(target="c0", scope="yes"),
        ]
        self.send("say", text="Next page of results")
        await self.drain()
        (first,) = self.emitted("action")
        self.assertEqual(first["action"]["key"], "end")
        self.send("receipt", id=first["id"], result="ok")
        self.listing(3, token=C)
        await self.drain()
        _, second = self.emitted("action")
        self.assertEqual(second["action"], dict(op="press", id=C))
        self.send("receipt", id=second["id"], result="ok")
        self.listing(4, token=A)
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 2)
        self.assertFalse(self.emitted("question"))

    async def test_page_choice_loses_authority_on_repaint_or_scope_veto(self):
        for seq in [2, 4]:
            self.listing(seq)

            def vote(state, questions, *args, seq=seq):
                if "routing" in questions:
                    return dict(
                        intent="command", window="w0", routing="previous_page", visibility="inspect"
                    )
                if seq == 2:
                    self.listing(3, token=C)
                return dict(target="c0", scope="yes" if seq == 2 else "no")

            self.models.ask.side_effect = vote
            self.send("say", text="Previous results page")
            await self.drain()
            self.assertFalse(self.emitted("action") or self.emitted("question") or self.emitted("error"))

    async def test_volunteered_ordinal_keeps_the_read_request_through_answer_review(self):
        windows = (*WINDOWS, WindowEntry(key=C, name="Preview", front=False))
        self.session.accept(frame(2, windows=windows))
        self.models.ask.return_value.update(routing="read", window="ask", distinction="unclear")
        self.send("say", text="Read the heading in Preview")
        await self.drain()
        self.assertFalse(self.emitted("question") or self.emitted("action"))
        self.models.ask.return_value.update(window="app2_number2", distinction="position")
        self.models.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Report")
        self.send("say", text="The second one")
        await self.drain()
        (switch,) = self.emitted("target_window")
        self.assertEqual((switch["key"], switch["present"]), (C, False))
        self.send("receipt", id=switch["id"], result="ok")
        self.session.accept(frame(3, C, foreground=False, windows=windows))
        self.send("controls", seq=3, window="window-" + C, items=[])
        await self.drain()
        self.models.reason.assert_not_called()
        self.session.accept(frame(4, C, foreground=False, windows=windows))
        self.send("controls", seq=4, window="window-" + C, items=[])
        await asyncio.wait_for(self.session.jobs["work"], 1)
        self.models.reason.assert_awaited_once()
        self.assertEqual(self.models.reason.await_args.args[1], "image-4")
        review = self.models.select.await_args.args[1]
        self.assertEqual(review["current_request"], "Read the heading in Preview")
        self.assertEqual(review["resolved_window_selection"], "The second one")
        self.assertEqual(self.emitted("reply")[-1]["text"], "Report")
        self.assertFalse(self.emitted("action") or self.emitted("question"))

    async def test_background_read_cannot_follow_a_switch_away_and_back_while_settling(self):
        self.models.ask.return_value.update(intent="read", routing="read", window="w1")
        self.send("say", text="Read the heading in Preview")
        await self.drain()
        (switch,) = self.emitted("target_window")
        self.send("receipt", id=switch["id"], result="ok")
        self.session.accept(frame(2, B, foreground=False))
        self.send("controls", seq=2, window="window-" + B, items=[])
        await self.drain()
        pending = self.session.jobs["work"]
        self.session.accept(frame(3))
        self.session.accept(frame(4, B, foreground=False))
        self.send("controls", seq=4, window="window-" + B, items=[])
        await asyncio.wait_for(pending, 1)
        self.models.reason.assert_not_called()
        self.assertFalse(self.emitted("action"))

    async def test_read_takeover_resize_then_close_once_on_fresh_controls(self):
        self.front(2)
        self.models.ask.return_value.update(routing="read", window="w0")
        self.models.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Three")
        self.send("say", text="How many items here?")
        await self.drain()
        self.assertEqual(self.emitted("reply")[-1]["text"], "Three")
        self.send("takeover", serial=1)
        self.assertIsNone(self.session.state.task_window)
        self.front(3, key="e" * 16)
        self.models.ask.return_value.update(routing="window", window_action="close")
        self.session.submit("Close it", "speech")
        await self.drain()
        state = self.models.ask.await_args.args[0]
        self.assertEqual(state["last_task_choice"], "w0")
        self.assertNotIn(C, str(state))
        (action,) = self.emitted("action")
        self.assertEqual(action["seq"], 3)
        self.assertEqual(action["action"], dict(op="press", id=A))
        self.assertTrue(action["routine"])
        self.send("receipt", id=action["id"], result="Control activation unconfirmed")
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertFalse(self.emitted("question") or self.emitted("error"))
        self.assertIn("without repeating", self.emitted("reply")[-1]["text"])
        self.models.reason.assert_awaited_once()
        self.models.select.assert_awaited_once()
        self.send("cancel")
        self.assertIsNone(self.session.state.subject)

    async def test_replaced_subject_cannot_target_a_same_named_neighbor(self):
        self.front(2)
        self.session.state.subject = WindowSubject(
            self.session.desktop.windows[0], time.monotonic() + 90
        )
        self.front(3, reference="f" * 16)
        self.models.ask.return_value.update(
            routing="window", window_action="close", window="w0", reference="missing"
        )
        for _ in range(2):
            self.send("say", text="Close it")
            await self.drain()
        self.assertEqual(len(self.emitted("reply")), 2)
        self.assertFalse(self.emitted("action") or self.emitted("target_window"))
        self.assertFalse(self.emitted("question") or self.emitted("error"))
        self.models.reason.assert_not_awaited()

    async def test_reacquire_an_unissued_request_only_on_the_same_window(self):
        self.front(2)
        blocked = asyncio.Event()

        async def vote(*_):
            if self.models.ask.await_count == 1:
                blocked.set()
                await asyncio.Event().wait()
            return dict(routing="window", window_action="close", window="w0", visibility="present")

        self.models.ask.side_effect = vote
        self.send("say", text="Close this window")
        await asyncio.wait_for(blocked.wait(), 1)
        self.send("view_changed")
        self.front(3, key="d" * 16)
        await self.drain()
        (dispatched,) = self.emitted("action")
        self.assertEqual(dispatched["seq"], 3)
        self.assertEqual(self.models.ask.await_count, 2)
        self.send("view_changed")
        self.front(4)
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertEqual(self.models.ask.await_count, 2)

    async def test_reacquisition_never_changes_the_target(self):
        self.front(2)
        self.send("say", text="Minimize this window")
        self.send("view_changed")
        self.front(3, reference="d" * 16)
        await self.drain()
        self.assertTrue(self.emitted("reply"))
        self.assertFalse(self.emitted("question") or self.emitted("error") or self.emitted("action"))
        self.models.ask.assert_not_awaited()

    async def test_chat_never_sends_pixels_and_can_refer_to_its_answer(self):
        self.models.ask.return_value.update(routing="chat", window="none")
        self.models.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Lisbon")
        self.front(2)
        self.send("say", text="Capital of Portugal?")
        await self.drain()
        self.send("say", text="What is its climate?")
        await self.drain()
        state, image = self.models.reason.await_args.args
        self.assertEqual(image, "")
        self.assertEqual(state["recent_user_spans"][-2]["reply"], "Lisbon")
        self.assertEqual(len(self.emitted("reply")), 2)
        self.assertFalse(self.emitted("action"))
        self.models.select.assert_not_awaited()

    async def test_reader_and_review_share_visible_button_labels_without_ids_or_fields(self):
        self.front(2)
        self.send(
            "controls",
            seq=2,
            window="window-" + A,
            items=[
                dict(id=B, role="AXButton", label="Library"),
                dict(id=C, role="AXEmptyField", label="Recipient"),
                dict(id=A, role="AXButton", label="Close", window_action="close"),
            ],
        )
        self.models.ask.return_value.update(routing="read", window="w0")
        self.models.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Library")
        self.send("say", text="Read the button name")
        await self.drain()
        evidence = self.models.reason.await_args.args[0]
        self.assertEqual(evidence["visible_button_labels"], ["Library"])
        self.assertNotIn("Recipient", str(evidence))
        self.assertNotIn(B, str(evidence))
        self.assertEqual(self.models.select.await_args.args[1], evidence)
        self.assertFalse(self.emitted("action") or self.emitted("question"))

    async def test_screen_answer_has_no_authority_to_act(self):
        self.front(2)
        self.models.ask.return_value.update(routing="read", window="w0")
        self.models.reason.return_value = plan("press", id=A)
        self.send("say", text="What title is visible?")
        await self.drain()
        self.assertFalse(self.emitted("action") or self.emitted("question") or self.emitted("error"))
        self.assertTrue(self.emitted("reply"))
        self.models.select.assert_not_awaited()

    async def test_cancelled_speech_never_changes_window(self):
        self.models.ask.return_value.update(intent="cancel", visibility="present")
        self.session.submit("Cancel that", "speech")
        await self.drain()
        self.assertFalse(self.emitted("target_window"))
        self.models.reason.assert_not_called()
