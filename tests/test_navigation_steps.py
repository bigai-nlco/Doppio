"""Compound browser requests must bind to the destination and respect interruption."""

import asyncio
import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from doppio.core.agent import execute, plan_steps
from doppio.core.shortcuts import DirectChoices
from doppio.core.workflows.context import Work
from doppio.core.workflows.navigation import (
    current_press,
    landing_button,
    open_result,
    result_page,
)
from doppio.domain.actions import Open, Plan, Press, Search
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import MissingTarget, Rejected, UnverifiedReaction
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

    async def test_results_repaint_is_not_a_destination(self):
        loading = replace(self.frame, image="loading", seq=2)
        self.desktop.frame = loading
        self.desktop.controls = [LINK]

        async def changed(*args):
            self.desktop.controls = [BUTTON]
            self.desktop.frame = self.frame
            return self.frame

        self.desktop.next_frame.side_effect = changed
        self.assertEqual(await result_page(self.work, loading), self.frame)
        self.desktop.next_frame.assert_awaited_once_with(loading.seq, loading.window)
        self.desktop.dispatch.assert_not_awaited()

    async def test_results_timeout_and_switch_reject_without_replay(self):
        self.desktop.controls = [LINK]
        self.desktop.next_frame.side_effect = TimeoutError()
        with self.assertRaises(UnverifiedReaction):
            await result_page(self.work, self.frame)
        self.desktop.frame = replace(self.frame, window="other")
        with self.assertRaises(Rejected):
            await result_page(self.work, self.frame)
        self.desktop.frame = self.frame
        self.desktop.next_frame.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await result_page(self.work, self.frame)
        self.desktop.dispatch.assert_not_awaited()

    async def test_visual_landing_when_accessibility_scan_is_missing(self):
        self.desktop.controls = []
        self.desktop.frame = replace(self.frame, received=0.0)

        async def beat(*_, **__):
            self.desktop.frame = replace(self.desktop.frame, seq=4, received=1.0)
            return self.desktop.frame

        self.desktop.next_frame.side_effect = beat
        self.work.models.ask.return_value = {"landing": "visible"}
        result = await result_page(
            self.work, self.desktop.frame, origin=[LINK], request="Open the trainer"
        )
        self.assertEqual(result.image, "destination")
        self.assertEqual(self.work.models.ask.await_args.args[2], result.image)
        self.desktop.dispatch.assert_not_awaited()

    async def test_visual_landing_cannot_verify_an_earlier_window_or_a_loading_page(self):
        for switch in (True, False):
            self.desktop.controls = []
            self.desktop.frame = replace(self.frame, received=0.0)
            self.desktop.next_frame.side_effect = [
                replace(self.desktop.frame, seq=4, received=1.0),
                TimeoutError(),
            ]

            async def vote(*_, switch=switch):
                if switch:
                    self.desktop.frame = replace(self.desktop.frame, window="elsewhere")
                    return {"landing": "visible"}
                return {"landing": "pending"}

            self.work.models.ask.side_effect = vote
            with self.assertRaises(Rejected if switch else UnverifiedReaction):
                await result_page(
                    self.work, self.desktop.frame, origin=[LINK], request="Open the trainer"
                )
        self.desktop.dispatch.assert_not_awaited()

    async def test_animated_landing_returns_latest_evidence_for_fresh_planning(self):
        self.desktop.controls = []

        async def beat(*_, **__):
            self.desktop.frame = replace(self.desktop.frame, seq=4, received=0.25)
            return self.desktop.frame

        async def inspect(*_):
            self.desktop.frame = replace(self.desktop.frame, seq=5, image="animation")
            return {"landing": "visible"}

        self.desktop.next_frame.side_effect = beat
        self.work.models.ask.side_effect = inspect
        latest = await result_page(self.work, self.frame, origin=[LINK], request="Open the trainer")
        self.assertEqual(latest.image, "animation")
        self.work.models.ask.assert_awaited_once()
        self.desktop.dispatch.assert_not_awaited()

    async def test_pending_result_returns_later_evidence_to_planner_without_another_click(self):
        self.desktop.controls = []

        async def beat(*_, **__):
            old = self.desktop.frame
            self.desktop.frame = replace(old, seq=old.seq + 1, received=old.received + 0.5)
            return self.desktop.frame

        self.desktop.next_frame.side_effect = beat
        self.work.models.ask.return_value = {"landing": "pending"}
        latest = await result_page(self.work, self.frame, origin=[LINK], request="Open the trainer")
        self.assertGreaterEqual(latest.received, 1.6)
        self.desktop.metric.assert_any_call("navigation_inspect", 1)
        self.work.models.ask.assert_awaited_once()
        self.desktop.dispatch.assert_not_awaited()

    async def test_results_returning_during_readback_invalidate_a_positive_vote(self):
        self.desktop.controls = []
        self.desktop.next_frame.side_effect = [replace(self.frame, seq=4, received=1), TimeoutError()]

        async def inspect(*_):
            self.desktop.controls = [LINK]
            return {"landing": "visible"}

        self.work.models.ask.side_effect = inspect
        with self.assertRaises(UnverifiedReaction):
            await result_page(self.work, self.frame, origin=[LINK], request="Open the trainer")
        self.desktop.dispatch.assert_not_awaited()

    async def test_visual_link_waits_past_search_controls_even_without_native_links(self):
        origin = [dict(BUTTON, label="Tools", id="d" * 16)]
        self.desktop.controls = origin
        self.desktop.next_frame.side_effect = TimeoutError()
        with self.assertRaises(UnverifiedReaction):
            await result_page(self.work, self.frame, origin=origin)
        self.desktop.controls = [BUTTON]
        self.assertIs(await result_page(self.work, self.frame, origin=origin), self.frame)
        self.desktop.dispatch.assert_not_awaited()

    async def test_repaint_before_press_replans_only_the_undispatched_action(self):
        self.desktop.frame = replace(self.frame, window="before", app="finder", image="before")
        self.desktop.controls = []
        self.desktop.service = None
        self.work.models.reason.return_value = Plan(
            alternatives=[Open(op="open", target="chrome")], more=True
        )
        self.work.models.ask.return_value = {"remaining": "press"}
        reviews = []

        def review(plan, state, image):
            if isinstance(plan.alternatives[0], Press):
                reviews.append(image)
                if len(reviews) == 1:
                    self.desktop.frame = replace(self.frame, image="updated", seq=4)
            plan._routine = plan.alternatives[0]
            return plan._routine

        async def land(*args, **kwargs):
            self.desktop.frame = self.frame
            self.desktop.controls = [BUTTON]
            self.desktop.service = "other"
            return self.frame

        self.work.models.select.side_effect = review
        self.desktop.settle.side_effect = land
        await plan_steps(self.work, self.state["current_request"], "typed", False, intent="navigate")
        self.assertEqual(reviews, ["destination", "updated"])
        self.assertEqual(
            [c.args[0]["op"] for c in self.desktop.dispatch.await_args_list], ["open", "press"]
        )
        self.assertEqual(self.desktop.dispatch.await_args.args[1].image, "updated")

    async def test_named_button_is_only_a_candidate_until_reviewed(self):
        for vote in [{"remaining": "plan"}, {"remaining": "press", "other": "unknown"}]:
            self.work.models.ask.return_value = vote
            self.assertIsNone(await landing_button(self.work, self.state))
        self.work.models.ask.return_value = {"remaining": "press"}
        candidate = await landing_button(self.work, self.state)
        self.assertEqual(candidate.alternatives, [Press(op="press", id=BUTTON["id"])])
        self.assertIsNone(candidate._routine)
        self.assertFalse(candidate.more)
        self.work.models.ask.return_value = {"remaining": "outcome"}
        continued = await landing_button(self.work, self.state)
        self.assertTrue(continued.more)
        self.assertIsNone(continued._routine)
        self.desktop.dispatch.assert_not_awaited()
        self.desktop.controls = []
        with self.assertRaises(MissingTarget):
            await landing_button(self.work, self.state)

    async def test_rebinding_requires_the_same_document_id_and_original_deadline(self):
        start = replace(self.frame, target="bound", received=time.monotonic())
        now = replace(start, seq=5, image="animation")
        self.desktop.frame = now
        self.desktop.editor = False
        press = Press(op="press", id=BUTTON["id"])
        self.assertIs(await current_press(self.work, start, press, self.state), now)
        for items in (
            [],
            [BUTTON, BUTTON],
            [BUTTON | {"id": "f" * 16}],
            [BUTTON | {"label": "Different"}],
            [BUTTON, LINK | {"role": "AXFocusedField"}],
        ):
            self.desktop.controls = items
            self.assertIs(await current_press(self.work, start, press, self.state), start)
        self.desktop.controls = [BUTTON]
        expired = replace(start, received=time.monotonic() - 14)
        self.assertIs(await current_press(self.work, expired, press, self.state), expired)
        self.desktop.service = "gmail"
        self.assertIs(await current_press(self.work, start, press, self.state), start)
        self.desktop.service = "other"

        async def switched(*_, **__):
            self.desktop.frame = replace(now, target="different")

        self.desktop.visible_controls.side_effect = switched
        with self.assertRaises(Rejected):
            await current_press(self.work, start, press, self.state)
        self.desktop.dispatch.assert_not_awaited()

    async def test_explicit_stop_does_not_propose_any_action(self):
        self.work.models.ask.return_value = {"remaining": "stop"}
        state = self.state | {"current_request": "Open the online trainer. Don't press Start."}
        self.assertEqual(await landing_button(self.work, state), "stop")
        self.desktop.dispatch.assert_not_awaited()

    async def test_dialog_needs_another_live_choice_and_scope_review(self):
        prior = "View map"
        controls = [
            BUTTON | {"label": "Trailheads"},
            BUTTON | {"id": "b" * 16, "label": "Cancel"},
            BUTTON | {"id": "c" * 16, "label": "Campgrounds"},
            BUTTON | {"id": "d" * 16, "label": "Transit"},
        ]
        self.desktop.controls = controls
        state = self.state | {
            "current_request": "View the map, find where the trails begin and zoom in.",
            "activated_labels": [prior],
            "recent_operations": [{"action": {"op": "press", "id": "f" * 16}}],
            "controls": controls,
            "navigation_progress": "activated_button",
        }
        self.work.models.ask.return_value = {"next_button": "plan", "after_press": "finish"}
        self.assertIsNone(await landing_button(self.work, state))
        self.work.models.ask.return_value = {"next_button": "b0", "after_press": "inspect"}
        plan = await landing_button(self.work, state)
        self.assertEqual(plan.alternatives[0].id, BUTTON["id"])
        self.assertIsNone(plan._routine)
        self.assertTrue(plan.more)
        for change in (
            {"activated_labels": []},
            {"recent_operations": []},
            {"recent_operations": [{"action": {"op": "press", "id": BUTTON["id"]}}]},
            {"controls": [controls[0], controls[0] | {"id": "e" * 16}]},
        ):
            self.assertIsNone(await landing_button(self.work, state | change))
        self.desktop.dispatch.assert_not_awaited()

    async def test_two_consecutive_presses_use_the_dialogs_new_ids_and_recover_a_missing_scan(self):
        self.desktop.frame = replace(self.frame, target="native")
        next_step = BUTTON | {"id": "d" * 16, "label": "Start exercise"}
        choices = [next_step, BUTTON | {"id": "e" * 16, "label": "Cancel"}]

        def review(plan, state, image):
            plan._routine = plan.alternatives[0]
            return plan._routine

        async def land(*_, **__):
            self.desktop.frame = replace(self.desktop.frame, image="dialog", seq=4)
            self.desktop.controls = choices
            return self.desktop.frame

        async def vote(*args):
            self.desktop.controls = []
            return {"next_button": "b0", "after_press": "finish"}

        async def labels(*_, **__):
            if self.work.models.ask.await_count and self.desktop.visible_controls.await_count >= 4:
                self.desktop.controls = choices

        self.work.models.select.side_effect = review
        self.work.models.ask.side_effect = vote
        self.desktop.visible_controls.side_effect = labels
        self.work.models.reason.side_effect = [
            Plan(alternatives=[Press(op="press", id=BUTTON["id"])], more=True),
            Plan(alternatives=[Press(op="press", id=next_step["id"])]),
        ]
        self.desktop.settle.side_effect = land
        await plan_steps(self.work, "Click Start and then Start exercise.", "typed", False)
        proposals = [c.args[0]["id"] for c in self.desktop.dispatch.await_args_list]
        self.assertEqual(proposals, [BUTTON["id"], next_step["id"]])
        self.assertTrue(self.work.models.reason.await_args.args[0]["reinspected"])
        self.assertEqual(self.work.models.reason.await_args.args[1], "dialog")
        self.work.ui.reply.assert_not_called()

    async def test_changed_window_during_result_vote_stops_the_turn(self):
        self.desktop.controls = [LINK]

        async def changed(*args):
            self.desktop.frame = replace(self.frame, window="other")
            return {"choose": "r0", "follow": "yes"}

        self.work.models.ask.side_effect = changed
        with self.assertRaises(Rejected):
            await open_result(
                self.work, "Open the trainer", "typed", Search(op="search", query="trainer"), self.frame
            )
        self.desktop.dispatch.assert_not_awaited()

    async def test_shortcut_excludes_search_page_ambiguity_editor_and_other_sources(self):
        for patch in [
            {"controls": [BUTTON, LINK]},
            {"controls": [BUTTON, dict(BUTTON, id="b" * 16)]},
            {"active_service": "gmail"},
            {"controls": [dict(BUTTON, role="AXLink")]},
            {"source": "proactive"},
            {"navigation_progress": "searched"},
            {"pending_question": {"request": "Which one?"}},
            {"continuous": False},
            {"background": True},
            {"available_ops": []},
        ]:
            with self.subTest(state=patch):
                self.assertIsNone(await landing_button(self.work, self.state | patch))
        self.work.models.ask.assert_not_awaited()

    async def test_shortcuts_do_not_match_fragments_or_claim_compound_requests(self):
        def snapshot(text, label):
            return DirectChoices.snapshot(text, self.frame, {"chrome"}, [BUTTON | {"label": label}])

        for text, label in (("Display the folder", "Play"), ("Restart an app", "Start")):
            self.assertIsNone(snapshot(text, label).button)
            state = self.state | {"current_request": text, "controls": [BUTTON | {"label": label}]}
            self.assertIsNone(await landing_button(self.work, state))
        self.work.models.ask.assert_not_awaited()
        self.assertEqual(snapshot("Press Play.", "Play").button["id"], BUTTON["id"])
        self.assertEqual(snapshot("点击下一页", "下一页").button["id"], BUTTON["id"])
        for label in ("N or R Next", "Next (N)", "⌘N Next"):
            match = snapshot("Click Next", label)
            self.assertEqual(match.button["label"], label)
            questions = {}
            match.include(questions)
            self.assertEqual(questions["direct_target"]["criteria"]["button"], "Visible button: Next")
        for label in ("Next (Delete)", "Next session", "Pay or Next", "Next (⌘S Save)"):
            self.assertIsNone(snapshot("Click Next", label).button)
        for text in ("Open the app then press Start", "先打开应用，然后按开始"):
            self.assertIsNone(snapshot(text, "Start"))

    async def test_coarse_launch_route_preserves_followup_and_fresh_review(self):
        self.desktop.frame = replace(self.frame, window="before", app="finder", image="before")
        self.desktop.controls = []
        self.desktop.service = None
        self.work.models.reason.return_value = Plan(alternatives=[Open(op="open", target="chrome")])
        self.work.models.ask.side_effect = [
            {"remaining": "yes"},
            {"remaining": "press"},
        ]

        def review(plan, state, image):
            if isinstance(plan.alternatives[0], Press):
                self.assertEqual(state["navigation_progress"], "launched")
                self.assertEqual(image, "destination")
                self.assertEqual(state["current_request"], self.state["current_request"])
            plan._routine = plan.alternatives[0]
            return plan._routine

        async def land(*args, **kwargs):
            self.desktop.frame = self.frame
            self.desktop.controls = [BUTTON]
            self.desktop.service = "other"
            return self.frame

        self.work.models.select.side_effect = review
        self.desktop.settle.side_effect = land
        await execute(self.work, self.state["current_request"], "typed", "launch")
        self.assertEqual(self.work.models.select.await_count, 2)
        self.assertEqual(
            [call.args[0]["op"] for call in self.desktop.dispatch.await_args_list], ["open", "press"]
        )
        self.assertEqual(self.desktop.dispatch.await_args.args[1], self.frame)
        self.work.models.reason.assert_awaited_once()

    async def test_direct_and_planned_navigation_only_need_the_source_service(self):
        for intent in ("launch", "navigate"):
            self.setUp()
            self.desktop.editor = True
            self.desktop.controls = []
            self.desktop.service = "gmail"
            proposal = Plan(alternatives=[Open(op="open", target="chrome")])
            proposal._routine = proposal.alternatives[0]
            self.work.models.reason.return_value = proposal
            self.work.models.select.return_value = proposal._routine
            self.work.models.ask.return_value = dict(launch="a0", scope="single", remaining="no")
            await execute(self.work, "Open Chrome", "typed", intent)
            self.desktop.visible_controls.assert_awaited_once_with(route_only=True)
            self.desktop.dispatch.assert_awaited_once()
            self.assertEqual(self.work.models.reason.await_count, int(intent == "navigate"))

    async def test_open_only_does_not_activate_a_named_control(self):
        proposal = Plan(alternatives=[Open(op="open", target="chrome")])
        proposal._routine = proposal.alternatives[0]
        self.work.models.reason.return_value = proposal
        self.work.models.select.return_value = proposal._routine
        self.work.models.ask.return_value = {"remaining": "no"}
        await plan_steps(self.work, "Open Chrome", "speech", False, intent="navigate")
        self.desktop.dispatch.assert_awaited_once()
        self.work.models.reason.assert_awaited_once()
