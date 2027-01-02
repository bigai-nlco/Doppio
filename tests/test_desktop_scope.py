"""Host capability and evidence fences with no real windows, writes or network."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.adapters.workspace import NativeDesktop
from doppio.core.live.selection import select
from doppio.domain.actions import CreateFolder, Plan
from doppio.domain.context import Settings
from doppio.domain.decisions import Rejected, UnverifiedReaction
from doppio.domain.events import Control, Observation, Receipt
from tests.test_backend import plan
from tests.test_window_routing import B, frame


class DesktopScope(unittest.IsolatedAsyncioTestCase):
    def test_workspace_never_inherits_pixels_or_a_window(self):
        workspace = dict(
            event="frame",
            epoch=1,
            seq=1,
            window="desktop-workspace",
            app="doppio.desktop",
            desktop=True,
            desktop_unavailable=True,
        )
        self.assertFalse(Observation(**workspace).image)
        for change in [
            dict(image="old"),
            dict(captured_at_ns=5),
            dict(app="example"),
            dict(target="f" * 16),
            dict(desktop_unavailable=False),
            dict(foreground=False),
            dict(windows=[dict(key=B, name="One", front=True)]),
        ]:
            with self.subTest(change=change), self.assertRaises(ValidationError):
                Observation(**(workspace | change))

    def test_capabilities_are_opt_in_and_depend_on_continuous_control(self):
        request = dict(event="control", epoch=1, mode="start", control=True, continuous=True)
        both = dict(desktop_folders=True, window_search=True)
        for change in [{}, both, both | {"control": False}, both | {"continuous": False}]:
            settings = Settings.start(Control(**(request | change)))
            self.assertEqual(settings.desktop_folders, change == both)
            self.assertEqual(settings.window_search, change == both)

    def test_folder_leaf_and_model_boundary(self):
        for bad in ("../other", "a/b", "a\\b", ".hidden", " a", "a.", "a\u202eb", "a\nb", "x" * 101):
            with self.subTest(name=bad), self.assertRaises(ValidationError):
                CreateFolder(op="create_folder", target="desktop", name=bad)
        with self.assertRaises(ValidationError):
            Plan.model_validate({"alternatives": [dict(op="search_window", query="example")]})

    async def test_folder_needs_literal_request_and_positive_review(self):
        reviewer = AsyncMock()
        state = dict(
            current_request="Make a folder on my desktop",
            available_ops=["create_folder"],
            continuous=True,
            source="speech",
            desktop_target=True,
        )
        for change, name in [({}, "made up"), ({"background": True}, ""), ({"available_ops": []}, "")]:
            with self.assertRaises(Rejected):
                await select(
                    reviewer, plan("create_folder", target="desktop", name=name), state | change
                )
        reviewer.ask.assert_not_awaited()
        proposal = plan("create_folder", target="desktop", name="")
        for vote in [dict(matches="no", safe="allow"), dict(matches="yes", safe="deny")]:
            reviewer.ask.return_value = vote
            with self.assertRaises(Rejected):
                await select(reviewer, proposal, state)
            self.assertIsNone(proposal._routine)
        reviewer.ask.return_value = dict(matches="yes", safe="allow")
        result = await select(reviewer, proposal, state)
        self.assertIs(proposal._routine, result)
        self.assertTrue(reviewer.ask.await_args.args[0]["use_default_name"])

    async def test_scoped_search_stops_on_replaced_window_or_ineligible_host(self):
        action = dict(op="search_window", query="example")
        browser = frame().model_copy(update=dict(app="com.google.Chrome"))
        for original, routine in [
            (frame(), True),
            (browser, False),
            (browser.model_copy(update=dict(foreground=False)), True),
        ]:
            desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
            desktop.observe(original)
            with self.assertRaises(Rejected):
                await desktop.dispatch(action, desktop.frame, routine=routine)
            desktop.emit.assert_not_called()
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.observe(browser)
        first = desktop.frame
        desktop.observe(frame(2, key=B).model_copy(update=dict(app="com.google.Chrome")))
        desktop.observe(browser.model_copy(update=dict(seq=3)))
        with self.assertRaises(Rejected):
            await desktop.dispatch(action, first, routine=True)
        desktop.emit.assert_not_called()

    async def test_scoped_search_never_replays_when_only_the_tab_opened(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.observe(frame().model_copy(update=dict(app="com.google.Chrome")))
        task = asyncio.create_task(
            desktop.dispatch(dict(op="search_window", query="example"), desktop.frame, routine=True)
        )
        await asyncio.sleep(0)
        token = desktop.emit.call_args.kwargs["id"]
        desktop.receive(
            Receipt(
                event="receipt",
                epoch=1,
                id=token,
                result="Input refused",
                reason="interrupted",
                delivery="started",
                info="address",
            )
        )
        with self.assertRaises(UnverifiedReaction):
            await task
        desktop.metric.assert_any_call("window_search_stop_address", 1)
        desktop.emit.assert_called_once()
