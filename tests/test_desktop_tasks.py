"""Regressions for spatial binding, redraw recovery and reference sharing. No desktop input."""

import asyncio
import json
import unittest
from dataclasses import replace
from unittest.mock import Mock

from doppio.adapters.workspace import NativeDesktop
from doppio.core.live.windows import WindowRoute
from doppio.domain.decisions import InvalidInspection, InvalidPlan, Rejected
from doppio.domain.events import Controls
from doppio.providers.sequence import PlanDecoder
from tests.live import test_parallel_intent as intents
from tests.live import test_window_routing as routing


class PlanningRecovery(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = intents.BatchedIntent.asyncSetUp
    send = intents.BatchedIntent.send
    output = intents.BatchedIntent.output

    async def exercise(self, route, repaint):
        self.models.ask.return_value = dict(intent="command", routing=route)
        attempts = []

        async def reason(state, image, **kw):
            attempts.append((state.get("correct_plan_format", False), image))
            if len(attempts) == 1:
                self.send("frame", app="example", window="w", seq=2, image=repaint)
                self.send("controls", window="w", seq=2, items=[])
            raise InvalidPlan("bad shape")

        self.models.reason.side_effect = reason
        self.send("say", text="Find the requested item")
        self.assertFalse(await self.output())
        return attempts

    async def test_navigation_without_pixels_ignores_unrelated_paint(self):
        self.assertEqual(await self.exercise("navigate", "different"), [(False, ""), (True, "")])

    async def test_visual_plan_repairs_from_fresh_view(self):
        self.assertEqual(
            await self.exercise("general", "different"), [(False, "pixels"), (True, "different")]
        )

    async def test_repaired_text_waits_for_exact_returning_view_before_review(self):
        from tests.test_backend import plan

        self.models.ask.return_value = dict(intent="command", routing="general")

        async def reason(state, image, **kwargs):
            if not state.get("correct_plan_format"):
                raise InvalidPlan("invalid")
            self.send("frame", app="example", window="w", seq=2, image="caret")

            def restore():
                self.send("frame", app="example", window="w", seq=3, image="pixels")
                self.send("controls", window="w", seq=3, items=[intents.BUTTON])

            asyncio.get_running_loop().call_soon(restore)
            return plan("type", text="Sample")

        self.models.reason.side_effect = reason
        self.send("say", text="Write Sample in the active editor")
        await self.output()
        self.models.select.assert_awaited_once()

    @staticmethod
    def decode(value):
        rows = []
        d = PlanDecoder({}, rows.append, 7)
        d.feed(json.dumps(value))
        return d.finish(), rows

    def test_reordered_terminal_object_is_not_an_authority_change(self):
        obj = {"steps": [{"alternatives": [{"op": "search", "query": "garden"}]}], "reply": False}
        _, rows = self.decode(obj)
        self.assertEqual(len(rows), 1)
        for extra in ({"admin": True}, {"reply": "yes"}, {"steps": []}):
            with self.assertRaises(InvalidPlan):
                self.decode(obj | extra)

    def test_stream_violations_have_specific_fixed_codes(self):
        for payload, issue in [
            ('{"reply":false,"steps":[', "truncated"),
            ('{"reply":false,"steps":[{"alternatives":[{"op":"wait"}]},{"op":"read"}]}', "prefix"),
            ('{"reply":false,"steps":[{"alternatives":[{"op":"wait"}]}],"other":1}', "envelope"),
        ]:
            dec = PlanDecoder({}, lambda _: None, 1)
            with self.assertRaises(InvalidPlan):
                dec.feed(payload)
                dec.finish()
            self.assertEqual(dec.issue, issue)


class WindowTasks(unittest.IsolatedAsyncioTestCase):
    asyncSetUp = routing.WindowSession.asyncSetUp
    send = routing.WindowSession.send
    drain = routing.WindowSession.drain
    emitted = routing.WindowSession.emitted

    def test_unique_application_group_without_relation(self):
        route = WindowRoute(self.session.desktop.frame, routing.WINDOWS)
        route.choose(dict(window="app1", distinction="unclear", visibility="present"), "command")
        self.assertEqual(route.choice, "w1")
        route.choose(dict(window="app1", distinction="right", visibility="present"), "command")
        self.assertEqual(route.choice, "ask")
        twin = routing.WINDOWS[1].model_copy(update={"key": routing.C})
        route = WindowRoute(self.session.desktop.frame, (*routing.WINDOWS, twin))
        route.choose(dict(window="app1", distinction="unclear"), "command")
        self.assertEqual(route.choice, "ask")

    def test_position_hints_do_not_send_keys_or_pixels(self):
        a, b = routing.WINDOWS
        route = WindowRoute(
            self.session.desktop.frame,
            (
                a.model_copy(update={"relations": ["right"]}),
                b.model_copy(update={"relations": ["left"]}),
            ),
        )
        context = route.routing_context()
        self.assertEqual(context["window_positions"], {"w0": ["right"], "w1": ["left"]})
        self.assertNotIn(a.key, str(context))
        self.assertNotIn(self.session.desktop.frame.image, str(context))

    async def test_switch_refusal_reports_stage_and_never_retries_raise(self):
        self.models.ask.return_value["visibility"] = "present"
        self.send("say", text="Bring the other application forward")
        await self.drain()
        (choice,) = self.emitted("target_window")
        self.send("receipt", id=choice["id"], result="Window changed", info="raise_unconfirmed")
        await self.drain()
        self.models.metric.assert_any_call("window_raise_unconfirmed", 1)
        self.assertFalse(self.emitted("action"))
        self.assertEqual(len(self.emitted("target_window")), 1)

    async def test_reference_is_read_before_destination_and_never_clicked(self):
        self.models.ask.side_effect = [
            dict(
                intent="command",
                routing="reference",
                window="w1",
                visibility="present",
                distinction="unclear",
            ),
            dict(source_window="w0", work_window="w1"),
            dict(matches="yes", safe="allow"),
            dict(accurate="yes", safe="allow", useful="yes"),
        ]
        self.models.inspect.return_value = "Two vertical panels with a narrow arch."
        self.send("say", text="Use this as a reference to draw in Preview")
        await self.drain()
        self.models.inspect.assert_awaited_once()
        self.assertFalse(self.emitted("action"))
        (switch,) = self.emitted("target_window")
        self.assertEqual((switch["key"], switch["present"]), (routing.B, True))
        self.send("receipt", id=switch["id"], result="ok")
        entries = tuple(e.model_copy(update={"front": e.key == routing.B}) for e in routing.WINDOWS)
        self.session.accept(routing.frame(2, routing.B, windows=entries))
        self.send("controls", window="window-" + routing.B, seq=2, items=[])
        await self.drain()
        state, image = self.models.reason.await_args.args
        self.assertEqual(image, "image-2")
        self.assertIn("narrow arch", str(state["visual_reference"]))
        self.assertNotIn("image-1", str(state))

    async def test_direction_of_a_document_item_cannot_read_another_window(self):
        self.models.ask.side_effect = [
            dict(
                intent="command",
                routing="inspect_target",
                window="app1",
                visibility="inspect",
                distinction="right",
            ),
            dict(spatial_scope="content"),
            dict(useful="yes", safe="allow"),
        ]
        self.models.inspect.return_value = "Two."
        right = routing.WINDOWS[1].model_copy(update={"relations": ["right"]})
        self.session.accept(routing.frame(2, windows=(routing.WINDOWS[0], right)))
        self.send("say", text="How many circles are in the right column?")
        await self.drain()
        self.assertFalse(self.emitted("target_window"))
        self.assertEqual(self.models.inspect.await_args.args[1], "image-2")

    async def test_only_a_format_error_may_reinspect_the_same_source(self):
        self.models.ask.side_effect = [
            dict(intent="command", routing="reference", window="w1", visibility="present"),
            dict(source_window="w0", work_window="w1"),
            dict(matches="yes", safe="allow"),
            dict(useful="yes", safe="allow"),
        ]
        self.models.inspect.side_effect = [InvalidInspection("invalid shape"), "A square."]
        self.send("say", text="Use this shape as a reference in another window")
        await self.drain()
        self.assertEqual(self.models.inspect.await_count, 2)
        state, image = self.models.inspect.await_args.args
        self.assertEqual(image, "image-1")
        self.assertTrue(state["correct_reply_format"])
        self.assertEqual(len(self.emitted("target_window")), 1)

    async def test_read_denial_is_not_a_format_retry(self):
        self.models.ask.side_effect = [
            dict(intent="command", routing="reference", window="w1", visibility="present"),
            dict(source_window="w0", work_window="w1"),
            dict(matches="yes", safe="allow"),
        ]
        self.models.inspect.side_effect = Rejected("provider refused")
        self.send("say", text="Use this shape as a reference in another window")
        await self.drain()
        self.assertEqual(self.models.inspect.await_count, 1)
        self.assertFalse(self.emitted("target_window"))
        self.assertFalse(self.emitted("action"))

    async def test_unverified_reference_content_never_reaches_the_destination(self):
        self.models.ask.side_effect = [
            dict(intent="command", routing="reference", window="w1", visibility="present"),
            dict(source_window="w0", work_window="w1"),
            dict(matches="yes", safe="allow"),
            dict(useful="no", safe="allow"),
        ]
        self.models.inspect.return_value = "Unverified detail."
        self.send("say", text="Use these proportions in the other document")
        await self.drain()
        self.assertFalse(self.emitted("target_window"))
        self.assertFalse(self.emitted("action"))
        self.models.metric.assert_any_call("reference_inaccurate", 1)

    async def test_denied_reference_never_reads_or_switches(self):
        self.models.ask.side_effect = [
            dict(intent="command", routing="reference", window="w1", visibility="present"),
            dict(source_window="w0", work_window="w1"),
            dict(matches="no", safe="deny"),
        ]
        self.send("say", text="Use one window as a source in another")
        await self.drain()
        self.models.inspect.assert_not_awaited()
        self.assertFalse(self.emitted("target_window"))
        self.assertFalse(self.emitted("action"))

    async def test_place_only_the_requested_foreground_and_verify_geometry(self):
        self.session.settings = self.session.intents.catalog = replace(
            self.session.settings, window_placement=True
        )
        self.models.ask.side_effect = [
            dict(intent="command", routing="arrange", window="w0", visibility="present"),
            dict(target="w0", side="right"),
            dict(matches="yes", safe="allow"),
        ]
        self.send("say", text="Move the front window to the right half")
        await self.drain()
        (action,) = self.emitted("action")
        self.assertEqual(action["action"], dict(op="place_window", side="right"))
        self.assertTrue(action["routine"])
        self.send("receipt", id=action["id"], result="ok", info="Verified window placement.")
        await self.drain()
        self.models.metric.assert_any_call("window_placed", 1)
        self.assertEqual(len(self.emitted("action")), 1)

    async def test_late_scans_and_document_change_retire_link_authority(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)

        def frame(n):
            desktop.observe(routing.frame(n).model_copy(update={"app": "com.google.Chrome"}))

        def scan(seq, doc):
            desktop.labels(
                Controls(
                    event="controls",
                    epoch=1,
                    window=desktop.frame.window,
                    seq=seq,
                    scan_start=1,
                    document=doc,
                    items=[dict(role="AXLink", id=routing.C, label="Root")],
                )
            )

        frame(1)
        scan(1, routing.A)
        original = desktop.frame
        action = {"op": "press", "id": routing.C}
        frame(2)
        scan(1, routing.A)
        self.assertFalse(desktop.controls)
        desktop.metric.assert_any_call("scan_retired", 1)
        scan(2, routing.A)
        self.assertTrue(desktop._same_control(action, original, desktop.frame))
        frame(3)
        scan(3, routing.B)
        self.assertFalse(desktop._same_control(action, original, desktop.frame))
        self.assertEqual([x.args[0] for x in desktop.metric.call_args_list].count("scan_published"), 3)

    async def test_position_input_needs_native_authority(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.observe(routing.frame(1, routing.B, foreground=False))
        with self.assertRaises(Rejected):
            await asyncio.wait_for(
                desktop.dispatch({"op": "place_window", "side": "left"}, desktop.frame, routine=True),
                0.2,
            )
        desktop.emit.assert_not_called()
