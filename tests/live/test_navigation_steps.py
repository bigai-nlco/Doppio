"""Compound browser requests must bind to the destination and respect interruption."""

import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from doppio.core.live.agent import plan_steps
from doppio.core.live.navigation import (
    landing_button,
)
from doppio.core.workflows.context import Work
from doppio.domain.actions import Finish, Open, Plan, Wait
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import ExecutionBlocked
from doppio.domain.events import Control

BUTTON = {"role": "AXButton", "label": "Start", "id": "a" * 16}
LINK = {"role": "AXSearchResult", "label": "Training", "id": "c" * 16}


class NavigationTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.frame = Frame(3, "window", "com.google.Chrome", "destination", 0)
        self.desktop = Mock(
            controls=[BUTTON],
            frame=self.frame,
            service="other",
            timed_input=False,
            next_frame=AsyncMock(),
            visible_controls=AsyncMock(),
            dispatch=AsyncMock(return_value="Local receipt"),
            settle=AsyncMock(),
        )
        self.work = Work(
            AsyncMock(),
            self.desktop,
            Mock(),
            Conversation(),
            Settings.start(
                Control(
                    event="control",
                    epoch=1,
                    mode="start",
                    control=True,
                    continuous=True,
                    apps=["chrome"],
                )
            ),
            True,
            "",
            5,
        )
        self.state = {
            "source": "typed",
            "app": self.frame.app,
            "active_service": "other",
            "continuous": True,
            "current_request": "Open the online trainer and press Start.",
            "controls": [BUTTON],
            "available_ops": ["press"],
            "navigation_progress": "opened_result",
        }

    async def test_unchanged_waits_without_a_navigation_stage_are_bounded(self):
        self.desktop.editor = False
        self.work.models.reason.side_effect = [
            Plan(alternatives=[Wait(op="wait", ms=40)], more=True) for _ in range(3)
        ]
        self.work.models.select.side_effect = lambda plan, *_: plan.alternatives[0]
        with self.assertRaisesRegex(ExecutionBlocked, "Navigation did not progress"):
            await plan_steps(self.work, "Inspect the current view.", "typed", False, intent="command")
        self.assertEqual(self.work.models.reason.await_args.args[0]["consecutive_waits"], 2)
        self.desktop.dispatch.assert_not_awaited()

    async def test_conditional_wait_reports_the_result_for_reinspection(self):
        self.desktop.wait_until = AsyncMock(return_value=True)
        wait = Wait(op="wait", ms=400, until={"kind": "modal_changed"})
        self.work.models.reason.side_effect = [
            Plan(alternatives=[wait], more=True),
            Plan(alternatives=[Finish(op="done")]),
        ]
        self.work.models.select.side_effect = lambda plan, *_: plan.alternatives[0]
        await plan_steps(self.work, "Inspect the current view.", "typed", False, intent="command")
        self.desktop.wait_until.assert_awaited_once_with(self.frame, wait.until, 400)
        self.assertEqual(self.work.models.reason.await_args.args[0]["wait_result"], "observed")
        self.desktop.dispatch.assert_not_awaited()

    async def test_fresh_evidence_resets_wait_budget_and_timeout_is_not_success(self):
        async def observe(*args):
            if self.desktop.wait_until.await_count == 2:
                self.desktop.frame = replace(self.frame, seq=4, image="new evidence")
            return False

        self.desktop.wait_until = AsyncMock(side_effect=observe)
        wait = Wait(op="wait", ms=400, until={"kind": "focus_changed"})
        self.work.models.reason.side_effect = [
            *[Plan(alternatives=[wait], more=True) for _ in range(3)],
            Plan(alternatives=[Finish(op="fail")]),
        ]
        self.work.models.select.side_effect = lambda plan, *_: plan.alternatives[0]
        await plan_steps(self.work, "Observe the current view.", "typed", False, intent="command")
        self.assertEqual(self.desktop.wait_until.await_count, 3)
        state = self.work.models.reason.await_args_list[2].args[0]
        self.assertEqual(state["wait_result"], "timeout")
        self.assertNotIn("consecutive_waits", state)
        self.desktop.dispatch.assert_not_awaited()

    async def test_unchanged_navigation_waits_stop_without_reissuing_launch(self):
        self.desktop.frame = replace(self.frame, window="before", app="finder", image="before")
        self.desktop.controls = []
        self.desktop.service = None
        self.work.models.reason.side_effect = [
            Plan(alternatives=[Open(op="open", target="chrome")], more=True),
            *[Plan(alternatives=[Wait(op="wait", ms=45)], more=True) for _ in range(3)],
        ]

        def review(plan, state, image):
            plan._routine = plan.alternatives[0]
            return plan._routine

        async def land(*args, **kwargs):
            self.desktop.frame = self.frame
            self.desktop.controls = [dict(BUTTON, label="Other")]
            self.desktop.service = "other"
            return self.frame

        self.work.models.select.side_effect = review
        self.desktop.settle.side_effect = land
        with self.assertRaisesRegex(ExecutionBlocked, "Navigation did not progress"):
            await plan_steps(self.work, self.state["current_request"], "typed", False, intent="navigate")
        self.desktop.metric.assert_any_call("navigation_stalled", 1)
        self.desktop.dispatch.assert_awaited_once()

    async def test_dialog_rescan_cannot_renominate_an_already_activated_button(self):
        state = self.state | {
            "activated_labels": ["START "],
            "recent_operations": [{"action": {"op": "press", "id": "b" * 16}}],
            "navigation_progress": "activated_button",
        }
        self.work.models.ask.return_value = {"next_button": "b0", "after_press": "finish"}
        self.assertIsNone(await landing_button(self.work, state))
        self.work.models.ask.assert_not_awaited()
        self.desktop.dispatch.assert_not_awaited()
