"""Controller regressions use disposable views and the real independent policy review."""

import asyncio
import base64
import io
import json
import time
import unittest
from dataclasses import replace
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import AsyncMock, Mock, patch

from PIL import Image, ImageDraw

from benchmark.decision_replay import TRANSITIONS, DialogFixture, dialog_matrix, replay
from benchmark.voice_monitor import summarize
from doppio.adapters.desktop import NativeDesktop
from doppio.core.agent import execute, plan_steps
from doppio.core.candidates import range_editor
from doppio.core.perception import outcome_evidence, outcome_panel
from doppio.core.selection import select
from doppio.core.shortcuts import DirectChoices
from doppio.core.workflows.context import Work
from doppio.core.workflows.editing import SelectionView, editor_review_frame
from doppio.core.workflows.outcomes import TurnGoal
from doppio.domain.actions import Click, Finish, Key, Plan, Press, SelectText, StyleText, Wait
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import (
    ButtonNotPosted,
    MissingTarget,
    NeedsEvidence,
    PolicyDenied,
    Rejected,
    UnclearGoal,
    UnclearTextEdit,
    UnverifiedReaction,
    ViewNotPosted,
)
from doppio.domain.events import Control, Controls, Observation, Timing
from doppio.metrics import DECISION_SIGNALS, REVIEW_TIMINGS, Metrics


class DecisionReplay(unittest.IsolatedAsyncioTestCase):
    async def test_transition_matrix_preserves_post_count_and_user_review(self):
        for case, transition in TRANSITIONS:
            with self.subTest(case=case, transition=transition):
                result = await replay(case, transition=transition, decision_ms=5)
                self.assertTrue(result["passed"], result)
                self.assertEqual(result["plans"], int(transition == "planned_goal"))
                self.assertEqual(result["retained"], int(transition == "planned_goal"))
                self.assertEqual(result["reviews"], 0)
                self.assertEqual(result["foreground"], int(transition in {"local", "route_abstention"}))
                self.assertEqual(result["resolutions"], int(transition == "resolve"))
                self.assertEqual(result["rebounds"], int(transition in {"redraw", "preflight"}))
                self.assertEqual(result["superseded"], int(transition == "superseded"))
                if case == "dialog":
                    self.assertEqual(result["inputs"], 0 if transition == "uncertain" else 2)
                    self.assertEqual(result["changes"], int(transition != "uncertain"))
                    self.assertEqual(result["unrelated"], 0)

    async def test_rebuilt_document_and_same_label_wizard_on_both_routes(self):
        for document, planned in dialog_matrix():
            with self.subTest(planned=planned, document=document):
                scenario = document.scenario
                result = await replay("dialog", dialog=document, planned=planned)
                expected = ["press", "press"]
                if scenario in {"review_redraw", "validation_redraw"}:
                    expected = ["press", "goal_step_compare", "goal_step_compare"]
                    if scenario == "review_redraw":
                        expected.append("press")
                    self.assertEqual(result["rebounds"], 1, result)
                if scenario in {"wizard", "repaint"}:
                    if not document.modal:
                        expected.append("goal_compare")
                    expected.append("goal_step_compare")
                    if scenario == "wizard":
                        expected.append("press")
                if scenario in {"resized", "reencoded"}:
                    expected.append("goal_pair_unavailable")
                elif scenario not in {"repaint", "validation_redraw"}:
                    expected += ["goal_compare", "goal_done"]
                self.assertEqual(result["order"], expected, result)
                self.assertTrue(result["passed"], result)
                self.assertEqual(result["plans"], int(planned))
                self.assertEqual(document.unrelated, 0)
                validation = scenario in {"repaint", "validation_redraw"}
                self.assertEqual(document.changes, int(not validation))
                self.assertEqual(document.page, "validation" if validation else "document")

    def test_replay_model_cannot_substitute_a_press_for_the_requested_effect(self):
        document = DialogFixture(reverse=True)
        document.press(document.view()[1][1]["id"])
        self.assertEqual((document.changes, document.unrelated), (0, 1))
        self.assertFalse(document.finished)

    async def test_offline_call_budgets_preserve_the_effects_and_required_comparisons(self):
        for case, decisions, images in [
            ("dialog", 4, 3),
            ("indexed", 4, 3),
            ("range", 2, 1),
            ("tool", 3, 2),
            ("gesture", 2, 1),
        ]:
            with self.subTest(case=case):
                result = await replay(case)
                self.assertTrue(result["passed"], result)
                self.assertEqual((result["plans"], result["errors"], result["reviews"]), (0, 0, 0))
                self.assertLessEqual(result["decisions"], decisions)
                self.assertLessEqual(result["images"], images)


class VerifiedActions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.first = {"id": "a" * 16, "role": "AXButton", "label": "New Game"}
        self.second = {"id": "b" * 16, "role": "AXButton", "label": "Start New Game", "modal": True}
        self.frame = Frame(1, "window", "com.google.Chrome", self.screen("red"), time.monotonic())
        self.desktop = Mock(
            frame=self.frame,
            service="other",
            controls=[self.first],
            editor=False,
            visible_controls=AsyncMock(),
            dispatch=AsyncMock(return_value="Activation posted"),
            timed_input=True,
            settle=AsyncMock(side_effect=self.land),
        )
        self.models = AsyncMock()
        self.models.select.side_effect = self.review
        self.nomination = {"next_button": "b0", "after_press": "inspect"}
        self.completion = {"completion": "complete", "safe": "allow"}
        self.models.ask.side_effect = [self.nomination, self.completion]
        self.models.reason.return_value = Plan(alternatives=[Finish(op="done")])
        self.votes = AsyncMock()
        self.votes.ask.side_effect = self.vote
        self.goal = "outcome"
        self.work = Work(
            self.models,
            self.desktop,
            Mock(),
            Conversation(),
            Settings.start(
                Control(
                    event="control",
                    mode="start",
                    epoch=1,
                    continuous=True,
                    control=True,
                    apps=["chrome"],
                )
            ),
            True,
            "",
            6,
        )
        self.request = "Start a new game"

    def vote(self, state, questions, *_):
        answers = {
            "goal": self.goal,
            "gesture_only": "yes",
            "pick": "a0",
            "check_a0": "allow",
            "scope_a0": "routine",
            "matches": "yes",
            "useful": "yes",
            "safe": "allow",
        }
        return {k: answers[k] for k in questions}

    async def review(self, plan, state, image):
        return await select(self.votes, plan, state, image)

    def land(self, before, **kw):
        self.desktop.frame = replace(
            before, seq=before.seq + 1, image=self.screen("blue" if before.seq == 1 else "green")
        )
        self.desktop.controls = [self.second] if before.seq == 1 else []
        return self.desktop.frame

    def direct(self, scope, **evidence):
        direct = DirectChoices.snapshot(self.request, self.frame, {"chrome"}, [self.first])
        direct.collect(
            dict(
                intent="command",
                routing="general",
                direct_target="button",
                direct_scope=scope,
                **evidence,
            )
        )
        return direct

    def assert_outcome(self):
        self.assertEqual(
            [call.args[0]["id"] for call in self.desktop.dispatch.await_args_list],
            [self.first["id"], self.second["id"]],
        )
        self.assertEqual(
            [call.args[2] for call in self.models.select.await_args_list],
            [self.frame.image, self.screen("blue")],
        )
        self.assertIn("completion", self.models.ask.await_args.args[1])
        self.assertEqual(self.desktop.settle.await_count, 2)
        self.desktop.metric.assert_any_call("goal_done", 1)
        self.work.ui.reply.assert_not_called()

    async def test_review_uncertainty_never_delegates_verification_to_the_user(self):
        for problem in (UnclearTextEdit, UnclearGoal, MissingTarget):
            with self.subTest(problem=problem), patch("doppio.core.agent._execute", side_effect=problem):
                self.work.ui.reply.reset_mock()
                await execute(self.work, "Update the note", "typed", "command")
                self.work.ui.reply.assert_called_once()
                self.assertIsNone(self.work.state.clarification)
        self.models.reason.assert_not_awaited()
        self.desktop.dispatch.assert_not_awaited()

    async def test_2048_direct_result_continues_past_terminal_hint_and_verifies_board(self):
        direct = self.direct("outcome", button_goal="outcome")
        self.assertTrue(direct.outcome)
        await execute(self.work, self.request, "speech", "command", direct=direct)
        self.assert_outcome()
        self.models.reason.assert_not_awaited()

    async def test_named_result_still_needs_target_safety_and_effect_votes(self):
        state = dict(
            source="typed",
            current_request="Convert the document",
            continuous=True,
            app="example.document",
            available_ops=["press"],
            controls=[dict(self.first, label="Convert")],
        )
        for change, error in (
            (dict(pick="none"), MissingTarget),
            (dict(check_a0="deny"), PolicyDenied),
            (dict(scope_a0="unverified"), NeedsEvidence),
            (dict(scope_a0="purchase"), None),
            (dict(scope_a0="admin"), None),
        ):
            with self.subTest(change=change):
                action = Press(op="press", id=self.first["id"])
                plan = Plan(alternatives=[action])
                plan._goal = "outcome"
                self.votes.ask.side_effect = lambda *args, vote=change: self.vote(*args) | vote
                if error:
                    with self.assertRaises(error):
                        await self.review(plan, state, self.frame.image)
                else:
                    self.assertEqual(await self.review(plan, state, self.frame.image), action)
                    self.assertEqual(plan._approval, change["scope_a0"])
                self.assertIsNone(plan._routine)
                _, questions, image, _ = self.votes.ask.await_args.args
                self.assertEqual(image, self.frame.image)
                self.assertEqual(set(questions), {"pick", "check_a0", "scope_a0"})
                self.assertIn("Convert", questions["pick"]["criteria"]["a0"])

    async def test_single_named_button_can_still_be_a_multi_step_outcome(self):
        self.desktop.frame = self.frame = replace(self.frame, app="example.exporter")
        self.first["label"] = "New Project"
        self.request = "Create a new project"
        self.second.update(label="Start Project", modal=False)
        direct = DirectChoices.snapshot(self.request, self.frame, {"chrome"}, [self.first])
        direct.collect(
            dict(
                intent="command",
                routing="general",
                direct_target="button",
                direct_scope="single",
                button_goal="outcome",
            )
        )
        await execute(self.work, self.request, "typed", "command", direct=direct)
        self.assert_outcome()

    def test_button_without_explicit_stop_evidence_cannot_skip_review(self):
        direct = self.direct("single")
        self.assertIsNone(direct.action)
        self.assertFalse(direct.outcome)
        self.assertIsNone(self.direct("outcome").action)
        self.assertIsNone(self.direct("outcome", button_goal="gesture").action)

    async def test_planner_inherits_only_an_obligation_for_the_original_control(self):
        action = Press(op="press", id=self.first["id"])
        direct = self.direct("other", button_goal="outcome")
        self.assertIsNone(direct.action)
        self.assertTrue(direct.requires_result(self.desktop, action))
        self.assertFalse(direct.requires_result(self.desktop, Press(op="press", id=self.second["id"])))
        for verdict in ("plan", "gesture"):
            self.assertFalse(
                self.direct("other", button_goal=verdict).requires_result(self.desktop, action)
            )
        self.desktop.frame = replace(self.frame, seq=3, surface_seq=3)
        self.assertFalse(direct.requires_result(self.desktop, action))
        self.desktop.frame = self.frame
        self.desktop.controls = [dict(self.first, label="Other")]
        self.assertFalse(direct.requires_result(self.desktop, action))
        self.desktop.controls = [self.first]
        planned = Plan(alternatives=[action])
        planned._reasoned = True
        self.models.reason.return_value = planned
        self.models.select.side_effect = PolicyDenied("Denied")
        with self.assertRaises(PolicyDenied):
            await execute(self.work, self.request, "typed", "command", direct=direct)
        self.models.select.assert_awaited_once()
        self.desktop.dispatch.assert_not_awaited()

    def test_tool_goal_requires_same_workspace_and_supported_method(self):
        self.desktop.shortcut_scope = "timeline"
        self.desktop.controls = []
        direct = DirectChoices.snapshot(
            "Split at the playhead", self.frame, {"preview"}, [], scope="timeline"
        )
        direct.collect(
            dict(
                routing="general",
                intent="command",
                direct_target="plan",
                direct_scope="other",
                tool_goal="outcome",
            )
        )
        command = Key(op="key", key="k", modifiers=["cmd"])
        self.assertIsNone(direct.action)
        self.assertTrue(direct.requires_result(self.desktop, command))
        self.assertFalse(direct.requires_result(self.desktop, Key(op="key", key="enter")))
        self.desktop.shortcut_scope = None
        self.assertFalse(direct.requires_result(self.desktop, command))

    @staticmethod
    def screen(color):
        output = io.BytesIO()
        view = Image.new("RGB", (440, 300), "white")
        ImageDraw.Draw(view).rectangle((120, 150, 280, 180), fill=color)
        view.save(output, "PNG")
        return base64.b64encode(output.getvalue()).decode()

    async def test_completion_compares_original_and_final_without_planning_another_action(self):
        self.desktop.frame = self.frame = replace(
            self.frame, app="example.converter", image=self.screen("red")
        )
        self.first["label"] = "Convert"
        self.request = "Convert this illustration"

        def settle(before, **kwargs):
            self.land(before)
            self.desktop.frame = replace(
                self.desktop.frame, image=self.screen("blue" if before.seq == 1 else "green")
            )
            if before.seq == 2:
                self.desktop.controls = [self.first]
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        self.models.ask.side_effect = [
            {"next_button": "b0", "after_press": "inspect", "scope_b0": "routine", "check_b0": "allow"},
            {"completion": "complete", "safe": "allow"},
        ]
        await execute(
            self.work,
            self.request,
            "typed",
            "command",
            direct=self.direct("outcome", button_goal="outcome"),
        )
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(self.models.select.await_count, 1)
        self.assertIn("check_b0", self.models.ask.await_args_list[0].args[1])
        self.desktop.metric.assert_any_call("dialog_review_combined", 1)
        self.models.reason.assert_not_called()
        self.desktop.metric.assert_any_call("goal_done", 1)
        evidence, questions, pair = self.models.ask.await_args.args
        self.assertTrue(evidence["verify_outcome"])
        self.assertIn("completion", questions)
        with Image.open(io.BytesIO(base64.b64decode(pair))) as comparison:
            self.assertGreater(comparison.getpixel((175, 165))[0], 180)
            self.assertGreater(comparison.getpixel((175, comparison.height - 135))[1], 90)

    async def test_combined_dialog_rejects_wrong_target_or_denial_without_a_second_review(self):
        for scope, check in (("routine", "deny"), ("unverified", "allow")):
            with self.subTest(scope=scope, check=check):
                self.setUp()
                self.models.ask.side_effect = None
                self.models.ask.return_value = dict(
                    next_button="b0", after_press="inspect", scope_b0=scope, check_b0=check
                )
                with self.assertRaises(PolicyDenied):
                    await plan_steps(
                        self.work, self.request, "typed", False, initial=self.outcome_plan()
                    )
                self.assertEqual(self.desktop.dispatch.await_count, 1)
                self.assertEqual(self.models.select.await_count, 1)
                self.models.reason.assert_not_called()

    async def test_conflicting_combined_dialog_effects_never_reach_the_second_dispatch(self):
        self.models.ask.side_effect = None
        self.models.ask.return_value = dict(
            next_button="b0", after_press="admin", scope_b0="purchase", check_b0="allow"
        )
        with self.assertRaises(PolicyDenied):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()
        self.models.reason.assert_not_called()

    async def test_preflight_refusal_requires_new_review_and_one_post(self):
        self.desktop.modal_active = False
        self.first.update(label="Render")
        self.models.ask.side_effect = [self.completion]

        def send(action, frame, **kwargs):
            if frame.seq == 1:
                self.desktop.frame = replace(frame, seq=2, image=self.screen("purple"))
                raise ButtonNotPosted("No input")
            self.assertEqual(frame.seq, 2)
            self.assertTrue(kwargs["routine"])
            return "Activation posted"

        self.desktop.dispatch.side_effect = send
        await plan_steps(self.work, "Render the document", "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(
            [c.args[2] for c in self.models.select.await_args_list],
            [self.frame.image, self.screen("purple")],
        )
        self.assertEqual(len(self.work.state.history), 1)
        self.desktop.metric.assert_any_call("button_rebound", 1)
        self.models.reason.assert_not_called()

    async def test_preflight_refusal_is_bounded_and_cannot_change_effect_or_owner(self):
        for failure in ("unknown", "other_preflight", "lost", "renamed", "modal", "veto", "second"):
            with self.subTest(failure=failure):
                self.setUp()
                self.desktop.modal_active = False

                def send(action, frame, failure=failure, **kwargs):
                    self.desktop.frame = replace(
                        frame,
                        seq=frame.seq + 1,
                        image=self.screen("purple"),
                        surface_seq=2 if failure == "lost" else 0,
                    )
                    if failure == "unknown":
                        raise Rejected("Delivery uncertain")
                    if failure == "other_preflight":
                        raise ViewNotPosted("Unrelated refusal")
                    if failure == "renamed":
                        self.desktop.controls = [dict(self.first, label="Another effect")]
                    if failure == "modal":
                        self.desktop.modal_active = True
                    if failure == "veto":
                        self.models.select.side_effect = PolicyDenied("Denied")
                    raise ButtonNotPosted("No input")

                self.desktop.dispatch.side_effect = send
                with self.assertRaises(Rejected):
                    await plan_steps(
                        self.work, self.request, "typed", False, initial=self.outcome_plan()
                    )
                self.assertEqual(self.desktop.dispatch.await_count, 2 if failure == "second" else 1)
                self.assertEqual(
                    self.models.select.await_count, 2 if failure in {"veto", "second"} else 1
                )
                self.assertFalse(self.work.state.history)

    async def test_repaint_retires_prompt_vote_and_preserves_only_task_context(self):
        self.first["label"] = "Render"
        self.second.update(label="Proceed", enabled=True)
        screens = []

        def decide(state, questions, image):
            if "completion" in questions:
                return self.completion
            self.assertEqual(state["previous_presses"], ["Render"])
            self.assertEqual(state["task_progress"]["attempted"], ["press"])
            screens.append(image)
            if len(screens) == 1:
                self.desktop.frame = replace(self.desktop.frame, seq=3, image=self.screen("orange"))
            return self.nomination | dict(check_b0="allow", scope_b0="routine")

        self.models.ask.side_effect = decide
        await plan_steps(self.work, "Render the document", "typed", False, initial=self.outcome_plan())
        self.assertEqual(screens, [self.screen("blue"), self.screen("orange")])
        self.models.reason.assert_not_called()
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(self.desktop.dispatch.await_args.args[1].seq, 3)
        self.desktop.metric.assert_any_call("dialog_rebound", 1)

    async def test_prompt_refresh_cannot_reuse_allow_after_denial_or_identity_change(self):
        for changed in ("veto", "control", "surface", "owner"):
            with self.subTest(changed=changed):
                self.setUp()

                def decide(*_, changed=changed):
                    self.desktop.frame = replace(
                        self.desktop.frame,
                        seq=3,
                        image=self.screen("orange"),
                        surface_seq=3 if changed == "surface" else 0,
                    )
                    if changed == "control":
                        self.desktop.controls = [dict(self.second, id="e" * 16)]
                    if changed == "owner":
                        self.desktop.service = "other-owner"
                    return self.nomination | dict(
                        check_b0="deny" if changed == "veto" else "allow", scope_b0="routine"
                    )

                self.models.ask.side_effect = decide
                self.models.reason.side_effect = Rejected("No new plan")
                with self.assertRaises(Rejected):
                    await plan_steps(
                        self.work, self.request, "typed", False, initial=self.outcome_plan()
                    )
                self.desktop.dispatch.assert_awaited_once()
                self.models.ask.assert_awaited_once()

    async def test_combined_dialog_invalidates_on_same_pixels_with_other_controls(self):
        def changed(*_):
            self.desktop.controls = [self.second, dict(self.second, id="e" * 16, label="Different")]
            return dict(next_button="b0", after_press="inspect", scope_b0="routine", check_b0="allow")

        self.models.ask.side_effect = changed
        self.models.reason.side_effect = Rejected("Replan")
        with self.assertRaises(Rejected):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 1)
        self.assertEqual(self.models.select.await_count, 1)

    async def test_recreated_parent_is_checked_before_another_press_on_either_route(self):
        for direct in (False, True):
            for modal in (False, True):
                with self.subTest(direct=direct, modal=modal):
                    await self._check_recreated_parent(direct, modal)

    async def _check_recreated_parent(self, direct, modal):
        self.setUp()
        self.desktop.frame = self.frame = replace(
            self.frame,
            app="example.converter" if modal else "com.google.Chrome",
            image=self.screen("red"),
        )
        self.first["label"] = "Convert"
        self.request = "Convert this illustration"
        self.second.update(label="Apply", modal=modal)
        events = []

        def settle(before, **kwargs):
            events.append("press")
            self.land(before)
            self.desktop.frame = replace(
                self.desktop.frame, image=self.screen("blue" if before.seq == 1 else "green")
            )
            if before.seq == 2:
                self.desktop.controls = [
                    dict(self.first, id="e" * 16, label=" CONVERT "),
                    dict(self.first, id="f" * 16, label="Preferences"),
                ]
            return self.desktop.frame

        def decide(evidence, questions, image):
            if "completion" in questions:
                events.append("compare")
                return {"completion": "complete", "safe": "allow"}
            events.append("nominate")
            return {"next_button": "b0", "after_press": "inspect"}

        self.desktop.settle.side_effect = settle
        self.models.ask.side_effect = decide
        self.models.reason.return_value = Plan(alternatives=[Press(op="press", id=self.first["id"])])
        if direct:
            await execute(
                self.work,
                self.request,
                "typed",
                "command",
                direct=self.direct("outcome", button_goal="outcome"),
            )
        else:
            await plan_steps(self.work, self.request, "typed", False)
        self.assertEqual(events, ["press", "nominate", "press", "compare"])
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(self.models.reason.await_count, int(not direct))

    async def test_inconclusive_comparison_allows_a_distinct_reviewed_step(self):
        self.desktop.frame = self.frame = replace(self.frame, image=self.screen("red"))
        third = dict(self.first, label="Choose destination", id="d" * 16)

        def settle(before, **kwargs):
            self.land(before)
            self.desktop.controls = {1: [self.second], 2: [third], 3: []}[before.seq]
            self.desktop.frame = replace(
                self.desktop.frame, image=self.screen({1: "blue", 2: "yellow", 3: "green"}[before.seq])
            )
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        nomination = {"next_button": "b0", "after_press": "inspect"}
        self.models.ask.side_effect = [
            nomination,
            {"completion": "inspect", "safe": "allow"},
            nomination,
            {"completion": "complete", "safe": "allow"},
        ]
        await plan_steps(
            self.work,
            "Prepare a document in the chosen folder",
            "typed",
            False,
            initial=self.outcome_plan(),
        )
        self.assertEqual(
            [c.args[0]["id"] for c in self.desktop.dispatch.await_args_list],
            [self.first["id"], self.second["id"], third["id"]],
        )
        self.assertEqual(self.models.select.await_count, 3)
        self.assertEqual(
            ["completion" in c.args[1] for c in self.models.ask.await_args_list],
            [False, True, False, True],
        )
        self.desktop.metric.assert_any_call("goal_done", 1)

    async def test_key_receipt_and_unreadable_pair_cannot_be_reported_as_an_edit(self):
        self.desktop.frame = self.frame = replace(self.frame, image=self.screen("red"))
        self.desktop.controls = []

        def settle(before, **kwargs):
            self.desktop.frame = replace(before, seq=2, image="unreadable")
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        plan = Plan(alternatives=[Key(op="key", key="k", modifiers=["cmd"])])
        plan._goal = "outcome"
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, "Split the selection", "typed", False, initial=plan)
        self.desktop.dispatch.assert_awaited_once()
        self.models.reason.assert_not_called()
        self.desktop.metric.assert_any_call("goal_pair_unavailable", 1)

    async def test_inconclusive_return_cannot_replay_parent_with_a_new_id(self):
        self.desktop.frame = self.frame = replace(self.frame, image=self.screen("red"))
        replacement = dict(self.first, id="c" * 16)

        def settle(before, **kwargs):
            self.land(before)
            self.desktop.controls = [replacement]
            self.desktop.frame = replace(self.desktop.frame, image=self.screen("blue"))
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        self.models.ask.side_effect = [
            {"completion": "inspect", "safe": "allow"},
            {"matches": "no", "safe": "allow"},
        ]
        self.models.reason.return_value = Plan(alternatives=[Press(op="press", id=replacement["id"])])
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()
        self.assertIn("completion", self.models.ask.await_args_list[0].args[1])
        self.assertIn("matches", self.models.ask.await_args_list[1].args[1])

    async def test_retagged_parent_is_not_a_new_dialog_step(self):
        parent = dict(self.first, label="  NEW  GAME  ", id="c" * 16, modal=True)

        def settle(before, **kwargs):
            self.land(before)
            if before.seq == 2:
                self.desktop.controls = [parent]
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        self.models.reason.return_value = Plan(alternatives=[Press(op="press", id=parent["id"])])
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.models.ask.assert_awaited_once()
        self.assertEqual(self.models.reason.await_args.args[0]["controls"], [])

    async def test_only_recreated_unpressed_buttons_do_not_skip_a_result_check(self):
        other = dict(self.first, label="Options", id="d" * 16)
        self.desktop.controls.append(other)

        def settle(before, **kwargs):
            self.land(before)
            self.desktop.controls = [dict(other, id="e" * 16), self.first]
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        self.models.ask.side_effect = [self.completion]
        await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertIn("completion", self.models.ask.await_args.args[1])
        self.desktop.dispatch.assert_awaited_once()

    async def test_rebuilt_parent_does_not_hide_a_distinct_unmarked_prompt(self):
        self.second.pop("modal")

        def settle(before, **kwargs):
            self.land(before)
            if before.seq == 1:
                self.desktop.controls = [dict(self.first, id="c" * 16), self.second]
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        self.models.ask.side_effect = [
            {"completion": "inspect", "safe": "allow"},
            {"matches": "no", "safe": "allow"},
            self.nomination,
            self.completion,
        ]
        await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assert_outcome()
        choices = self.models.ask.await_args_list[2].args[1]["next_button"]["criteria"]
        self.assertEqual(set(choices), {"b0", "plan"})
        self.assertEqual(choices["b0"], self.second["label"])

    async def test_inconclusive_view_cannot_skip_a_result_check_after_waiting(self):
        def settle(before, **kwargs):
            self.land(before)
            if before.seq == 2:
                self.desktop.controls = [self.first]
            return self.desktop.frame

        def update(*args, **kwargs):
            if self.models.reason.await_count and self.desktop.frame.seq == 3:
                self.desktop.frame = replace(self.desktop.frame, seq=4, image=self.screen("yellow"))
                self.desktop.controls = [dict(self.first, id="c" * 16, label="Options")]

        self.desktop.settle.side_effect = settle
        self.desktop.visible_controls.side_effect = update
        self.models.reason.return_value = Plan(alternatives=[Wait(op="wait", ms=100)])
        self.models.ask.side_effect = [
            self.nomination,
            {"completion": "inspect", "safe": "allow"},
            self.completion,
        ]
        await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertIn("completion", self.models.ask.await_args.args[1])
        self.desktop.metric.assert_any_call("goal_reobserve", 1)

    async def test_redrawn_same_label_modal_cannot_reuse_a_vote_or_refresh_twice(self):
        for failure in ("denied", "second_repaint", "changed_control"):
            self.setUp()
            self.second.update(label=self.first["label"], enabled=True)
            order = []

            def decide(state, questions, image, failure=failure, order=order):
                if "matches" in questions:
                    order.append("compare")
                    return dict(matches="yes", safe="allow")
                self.assertIn("next_button", questions)
                order.append("nominate")
                if len(order) == 4 and failure == "denied":
                    return dict(self.nomination, scope_b0="routine", check_b0="deny")
                frame = self.desktop.frame
                color = "orange" if len(order) == 2 else "purple"
                self.desktop.frame = replace(frame, seq=frame.seq + 1, image=self.screen(color))
                if failure == "changed_control":
                    self.desktop.controls = [dict(self.second, id="e" * 16)]
                return dict(self.nomination, scope_b0="routine", check_b0="allow")

            self.models.ask.side_effect = decide
            error = PolicyDenied if failure == "denied" else UnverifiedReaction
            with self.subTest(failure=failure), self.assertRaises(error):
                await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
            self.assertEqual(order, ["compare", "nominate"] * (1 if failure == "changed_control" else 2))
            self.desktop.dispatch.assert_awaited_once()
            self.models.reason.assert_not_awaited()

    async def test_same_label_stage_proof_cannot_authorize_a_press_or_survive_changes(self):
        for mode in ("missing", "denied", "control", "owner", "scope", "review"):
            with self.subTest(mode=mode):
                await self._check_stage_proof(mode)

    async def _check_stage_proof(self, mode):
        self.setUp()
        self.second.update(label="Suivant")
        third = dict(self.second, id="c" * 16, label=" SUIVANT ")

        def settle(before, **kwargs):
            self.land(before)
            if before.seq == 2:
                self.desktop.controls = [third]
            return self.desktop.frame

        def decide(state, questions, image):
            if "matches" in questions:
                # The two adjacent stages are blue and green. The
                # original document is red and cannot prove this step.
                with Image.open(io.BytesIO(base64.b64decode(image))) as pair:
                    self.assertGreater(pair.getpixel((175, 165))[2], 180)
                    self.assertGreater(pair.getpixel((175, pair.height - 135))[1], 90)
                if mode == "control":
                    self.desktop.control_revision = 7
                elif mode == "owner":
                    self.desktop.frame = replace(self.desktop.frame, window="another")
                elif mode == "missing":
                    return {"safe": "allow"}
                return {"matches": "yes", "safe": "deny" if mode == "denied" else "allow"}
            self.assertIn("next_button", questions)
            if self.desktop.frame.seq == 3 and mode == "scope":
                return dict(self.nomination, scope_b0="unverified", check_b0="allow")
            return self.nomination

        def review(state, questions, *args):
            if self.desktop.frame.seq == 3 and mode == "review":
                self.desktop.control_revision = 8
            return self.vote(state, questions, *args)

        self.desktop.settle.side_effect = settle
        self.models.ask.side_effect = decide
        self.votes.ask.side_effect = review
        error = PolicyDenied if mode in {"denied", "scope"} else UnverifiedReaction
        with self.assertRaises(error):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(self.models.ask.await_count, 3 if mode in {"scope", "review"} else 2)
        self.models.reason.assert_not_called()

    async def test_positive_comparison_is_discarded_on_late_dialog_or_surface_change(self):
        self.desktop.frame = replace(self.frame, image=self.screen("red"))

        def land(before, **kwargs):
            self.desktop.frame = replace(before, seq=2, image=self.screen("green"))
            self.desktop.controls = []
            return self.desktop.frame

        self.desktop.settle.side_effect = land

        def check(*args):
            self.desktop.controls = [self.second]
            return {"completion": "complete", "safe": "allow"}

        self.models.ask.side_effect = check
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])
        self.desktop.dispatch.assert_awaited_once()

    def animated_result(self):
        self.desktop.frame = replace(self.frame, image=self.screen("red"), captured_at_ns=100)
        self.desktop.controls = [self.first]

        def settle(before, **kwargs):
            self.assertGreater(kwargs["quiet"], 0)
            self.desktop.frame = replace(before, seq=2, image=self.screen("blue"), captured_at_ns=200)
            self.desktop.controls = []
            return self.desktop.frame

        self.desktop.settle.side_effect = settle

    async def test_stale_pair_is_replaced_once_with_no_new_action_or_planning(self):
        self.animated_result()

        def compare(evidence, questions, image):
            if self.models.ask.await_count == 1:
                self.desktop.frame = replace(
                    self.desktop.frame, seq=3, image=self.screen("green"), captured_at_ns=300
                )
                return {"completion": "inspect", "safe": "allow"}
            return {"completion": "complete", "safe": "allow"}

        self.models.ask.side_effect = compare
        await plan_steps(self.work, "Render the preview", "typed", False, initial=self.outcome_plan())
        first, second = self.models.ask.await_args_list
        self.assertNotEqual(first.args[2], second.args[2])
        self.desktop.dispatch.assert_awaited_once()
        self.models.reason.assert_not_awaited()
        self.desktop.metric.assert_any_call("goal_pixels_changed", 1)
        self.desktop.visible_controls.assert_any_await(budget=0.35, quiet=0.12)
        self.desktop.metric.assert_any_call("goal_reobserve", 1)
        self.desktop.metric.assert_any_call("goal_done", 1)

    async def test_existing_disjoint_paints_allow_one_comparison_but_never_hide_a_click_target(self):
        self.animated_result()
        base = self.screen("blue")
        output = io.BytesIO()
        with Image.open(io.BytesIO(base64.b64decode(base))) as image:
            ImageDraw.Draw(image).rectangle((30, 35, 31, 45), fill="black")
            image.save(output, "PNG")
        blink = base64.b64encode(output.getvalue()).decode()
        self.assertFalse(outcome_evidence(self.screen("red"), blink, base, (30 / 440, 35 / 300))[1])
        self.assertTrue(outcome_evidence(self.screen("red"), blink, base, (0.8, 0.8))[1])

        def scan(**kwargs):
            if self.desktop.frame.seq == 2:
                self.desktop.frame = replace(self.desktop.frame, seq=3, image=blink, captured_at_ns=300)

        def compare(state, *_):
            self.assertIn("mask", state["layout"])
            self.desktop.frame = replace(self.desktop.frame, seq=4, image=base, captured_at_ns=400)
            return dict(completion="complete", safe="allow")

        self.desktop.visible_controls.side_effect = scan
        self.models.ask.side_effect = compare
        await plan_steps(self.work, "Render the preview", "typed", False, initial=self.outcome_plan())
        self.models.ask.assert_awaited_once()
        self.desktop.dispatch.assert_awaited_once()
        self.desktop.metric.assert_any_call("goal_masked_first", 1)
        self.desktop.metric.assert_any_call("goal_done", 1)

    async def test_return_to_the_same_pixels_after_an_intervening_change_requires_fresh_review(self):
        self.animated_result()
        self.desktop.image_revision = 1

        def vote(*args):
            if self.models.ask.await_count == 1:
                self.desktop.image_revision = 3
            return dict(completion="complete", safe="allow")

        self.models.ask.side_effect = vote
        await plan_steps(self.work, "Render the preview", "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.models.ask.await_count, 2)
        self.desktop.dispatch.assert_awaited_once()

    async def test_read_only_recheck_is_stable_only_across_a_disjoint_blink(self):
        for mode in ("blink", "target", "control", "different", "reverted"):
            with self.subTest(mode=mode):
                await self._check_recheck(mode)

    async def _check_recheck(self, mode):
        self.setUp()
        self.animated_result()
        base = self.screen("blue")
        output = io.BytesIO()
        with Image.open(io.BytesIO(base64.b64decode(base))) as image:
            x, y = (163, 155) if mode == "target" else (30, 35)
            ImageDraw.Draw(image).rectangle((x, y, x + 1, y + 10), fill="black")
            image.save(output, "PNG")
        blink = base64.b64encode(output.getvalue()).decode()

        def compare(evidence, questions, image):
            if self.models.ask.await_count == 1:
                changed = blink
            else:
                changed = {
                    "different": self.screen("green"),
                    "reverted": self.screen("red"),
                }.get(mode, base)
                if mode == "control":
                    self.desktop.controls = [self.first]
                if mode == "blink":
                    self.assertIn("mask", evidence["layout"])
            current = self.desktop.frame
            self.desktop.frame = replace(
                current,
                seq=current.seq + 1,
                image=changed,
                captured_at_ns=current.captured_at_ns + 100,
            )
            return {"completion": "complete", "safe": "allow"}

        self.models.ask.side_effect = compare
        run = plan_steps(self.work, "Convert the object", "typed", False, initial=self.outcome_plan())
        if mode == "blink":
            await run
            self.desktop.metric.assert_any_call("goal_done", 1)
            self.desktop.metric.assert_any_call("goal_masked_recheck", 1)
        else:
            with self.assertRaises(UnverifiedReaction):
                await run
            self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])
        self.assertEqual(self.models.ask.await_count, 2)
        self.desktop.dispatch.assert_awaited_once()
        self.models.reason.assert_not_called()

    async def test_reordering_identical_controls_does_not_discard_the_comparison(self):
        self.animated_result()
        controls = [self.first, dict(self.first, role="AXStaticText", id="e" * 16, label="Other")]
        settle = self.desktop.settle.side_effect

        def land(*args, **kwargs):
            frame = settle(*args, **kwargs)
            self.desktop.controls = controls
            return frame

        def compare(*args):
            self.desktop.controls = list(reversed(controls))
            return {"completion": "complete", "safe": "allow"}

        self.desktop.settle.side_effect = land
        self.models.ask.side_effect = compare
        await plan_steps(self.work, "Render the preview", "typed", False, initial=self.outcome_plan())
        self.models.ask.assert_awaited_once()
        self.desktop.dispatch.assert_awaited_once()
        self.desktop.metric.assert_any_call("goal_done", 1)

    async def test_verification_deadline_cancels_a_slow_review_without_replaying(self):
        self.animated_result()
        original = self.desktop.frame
        current = await self.desktop.settle(original, quiet=0.12)
        goal = TurnGoal(scope="outcome", attempted=[{"op": "key"}])
        goal.observed(original, current)
        cancelled = asyncio.Event()

        async def stalled(*args):
            try:
                await asyncio.Event().wait()
            finally:
                cancelled.set()

        self.models.ask.side_effect = stalled
        state = dict(verify_outcome=True, continuous=True, current_request="Render the preview")
        goal.deadline = time.monotonic() + 0.1
        async with asyncio.timeout(1):
            with self.assertRaises(UnverifiedReaction):
                await goal.complete(self.work, state, current)
        self.assertTrue(cancelled.is_set())
        self.models.ask.assert_awaited_once()
        self.desktop.metric.assert_any_call("goal_compare_timeout", 1)
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])
        self.desktop.dispatch.assert_not_awaited()

    async def test_user_interruption_during_comparison_is_not_a_verification_timeout(self):
        self.animated_result()
        reviewing = asyncio.Event()

        async def stalled(*args):
            reviewing.set()
            await asyncio.Event().wait()

        self.models.ask.side_effect = stalled
        task = asyncio.create_task(
            plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        )
        async with asyncio.timeout(1):
            await reviewing.wait()
            task.cancel()
            with self.assertRaises(asyncio.CancelledError):
                await task
        self.models.ask.assert_awaited_once()
        self.desktop.dispatch.assert_awaited_once()
        signals = {c.args[0] for c in self.desktop.metric.call_args_list}
        self.assertFalse(signals.intersection({"goal_compare_timeout", "goal_done", "goal_reobserve"}))

    async def test_late_control_scan_requires_new_verdict_even_on_identical_pixels(self):
        self.animated_result()

        def compare(*args):
            self.desktop.controls = [self.first]
            return {
                "completion": "complete" if self.models.ask.await_count == 1 else "inspect",
                "safe": "allow",
            }

        self.models.ask.side_effect = compare
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.models.ask.await_count, 2)
        self.desktop.metric.assert_any_call("goal_controls_changed", 1)
        self.desktop.metric.assert_any_call("goal_inconclusive", 1)
        self.assertNotIn("goal_unstable", [c.args[0] for c in self.desktop.metric.call_args_list])
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])
        self.desktop.dispatch.assert_awaited_once()
        self.models.reason.assert_not_awaited()

    async def test_reverted_inconclusive_image_cannot_get_a_second_opinion(self):
        self.animated_result()

        def compare(*args):
            self.desktop.frame = replace(
                self.desktop.frame, seq=3, image=self.screen("green"), captured_at_ns=300
            )
            return {"completion": "inspect", "safe": "allow"}

        def scan(**kwargs):
            if self.desktop.frame.seq == 3:
                self.desktop.frame = replace(
                    self.desktop.frame, seq=4, image=self.screen("blue"), captured_at_ns=400
                )

        self.models.ask.side_effect = compare
        self.desktop.visible_controls.side_effect = scan
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.models.ask.assert_awaited_once()
        self.desktop.dispatch.assert_awaited_once()

    async def test_reobserving_never_overrides_a_denial_reentry_or_unstable_result(self):
        for mode in ("denial", "reentry", "unstable", "old_capture"):
            with self.subTest(mode=mode):
                self.animated_result()
                self.desktop.dispatch.reset_mock()
                self.models.ask.reset_mock()

                def compare(*args, mode=mode):
                    frame = self.desktop.frame
                    self.desktop.frame = replace(
                        frame,
                        image=self.screen("green" if frame.seq == 2 else "orange"),
                        seq=frame.seq + 1,
                        surface_seq=3 if mode == "reentry" else 1,
                        captured_at_ns=150 if mode == "old_capture" else frame.captured_at_ns + 100,
                    )
                    return {"completion": "complete", "safe": "deny" if mode == "denial" else "allow"}

                self.models.ask.side_effect = compare
                with self.assertRaises(PolicyDenied if mode == "denial" else UnverifiedReaction):
                    await plan_steps(
                        self.work, self.request, "typed", False, initial=self.outcome_plan()
                    )
                self.assertEqual(self.models.ask.await_count, 2 if mode == "unstable" else 1)
                self.desktop.dispatch.assert_awaited_once()
                self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    async def test_an_inconclusive_comparison_cannot_be_overruled_by_done_on_same_image(self):
        self.desktop.frame = replace(self.frame, image=self.screen("red"))

        def land(before, **kwargs):
            self.desktop.frame = replace(before, seq=2, image=self.screen("blue"))
            self.desktop.controls = []
            return self.desktop.frame

        self.desktop.settle.side_effect = land
        self.models.ask.side_effect = [{"completion": "inspect", "safe": "allow"}]
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()
        # Do not send a claim which can never be accepted to reply review.
        self.assertFalse(
            any(c.args[0].alternatives[0].op == "done" for c in self.models.select.await_args_list)
        )
        state = self.models.reason.await_args.args[0]
        self.assertTrue(state["inconclusive_result"])
        self.assertNotIn("done", state["available_ops"])
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    @staticmethod
    def wide_view(*rects):
        view = Image.new("RGB", (1200, 640), "white")
        for box in rects:
            ImageDraw.Draw(view).rectangle(box, fill="black")
        buf = io.BytesIO()
        view.save(buf, "PNG")
        return base64.b64encode(buf.getvalue()).decode()

    def test_local_detail_is_aligned_bounded_and_never_replaces_full_evidence(self):
        before = self.wide_view()
        for x, y in [(1, 1), (553, 312), (1191, 601)]:
            after = self.wide_view((x, y, x + 5, y + 33))
            pair, masked, detail = outcome_panel(before, after, detail=True)
            self.assertTrue(detail)
            self.assertFalse(masked)
            with Image.open(io.BytesIO(base64.b64decode(pair))) as img:
                self.assertLessEqual(max(img.size), 1568)
                split = (img.height - 12) // 2
                for start, end in [(0, 1140), (1152, img.width)]:
                    top = img.crop((start, 0, end, split))
                    bottom = img.crop((start, split + 12, end, img.height))
                    self.assertEqual(top.size, bottom.size)
                    self.assertGreater(sum(bottom.convert("L").histogram()[:32]), 0)
                    self.assertEqual(sum(top.convert("L").histogram()[:32]), 0)
        self.assertEqual(outcome_panel(before, before, detail=True), (None, False, False))
        self.assertIsNone(outcome_panel(before, self.screen("red"), detail=True)[0])
        self.assertFalse(outcome_panel(before, self.wide_view((1, 2, 690, 300)), detail=True)[2])
        change = self.wide_view((500, 100, 530, 140))
        blink = self.wide_view((500, 100, 530, 140), (52, 80, 56, 90))
        self.assertEqual(outcome_panel(before, blink, change, detail=True)[1:], (True, False))
        self.assertFalse(outcome_panel(before, change)[2])

    async def test_keyboard_detail_is_read_only_and_cannot_override_a_denial(self):
        frame = replace(self.frame, image=self.wide_view())
        changed = replace(frame, seq=2, image=self.wide_view((600, 292, 603, 350)))
        self.desktop.frame = changed
        self.desktop.controls = []
        goal = TurnGoal(scope="outcome")
        goal.issued(Key(op="key", key="k", modifiers=["cmd"]), self.desktop, [])
        goal.observed(frame, changed, self.desktop)
        self.models.ask.side_effect = [{"completion": "complete", "safe": "deny"}]
        with self.assertRaises(PolicyDenied):
            await goal.complete(
                self.work,
                dict(continuous=True, verify_outcome=True, current_request="Apply the current tool"),
                changed,
            )
        evidence, questions, _ = self.models.ask.await_args.args
        self.assertIn("magnified", evidence["layout"])
        self.assertEqual(set(questions), {"completion", "safe"})
        self.desktop.dispatch.assert_not_awaited()
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    async def test_direct_gesture_on_modal_needs_a_visual_effect_check(self):
        self.first.update(label="Proceed", modal=True)
        self.request = "Press Proceed"
        self.goal = "gesture"

        def decide(state, questions, *args):
            result = self.vote(state, questions, *args)
            self.assertTrue(state["modal_target"])
            result["scope_a0"] = "purchase"
            return result

        self.votes.ask.side_effect = decide
        await execute(
            self.work,
            self.request,
            "typed",
            "command",
            direct=self.direct("single", button_goal="gesture"),
        )
        self.assertEqual(self.votes.ask.await_args.args[2], self.frame.image)
        self.assertEqual(self.desktop.dispatch.await_args.kwargs, {"approval": "purchase"})
        self.assertEqual(self.desktop.dispatch.await_count, 1)

    async def test_planner_omitting_more_keeps_result_pending(self):
        self.models.reason.side_effect = [
            Plan(alternatives=[Press(op="press", id=self.first["id"])]),
            Plan(alternatives=[Finish(op="done")]),
        ]
        await plan_steps(self.work, self.request, "typed", False)
        self.assert_outcome()
        self.assertIn("goal", self.votes.ask.await_args_list[0].args[1])

    async def test_unmarked_prompt_uses_new_buttons_for_requested_reset_without_approval(self):
        self.second.pop("modal")
        parent = dict(self.first, id="e" * 16, label="Settings")
        cancel = dict(self.first, id="f" * 16, label="Cancel")
        self.desktop.controls.append(parent)

        def land(before, **kw):
            current = self.land(before, **kw)
            if before.seq == 1:
                self.desktop.controls = [parent, self.first, self.second, cancel]
            return current

        self.desktop.settle.side_effect = land
        await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assert_outcome()
        evidence, questions, image = self.models.ask.await_args_list[0].args
        self.assertTrue(evidence["verify_outcome"])
        self.assertEqual(image, self.screen("blue"))
        choices = questions["next_button"]["criteria"]
        self.assertEqual([choices["b0"], choices["b1"]], ["Start New Game", "Cancel"])
        self.assertNotIn("Settings", choices.values())
        self.assertEqual(self.desktop.dispatch.await_args.kwargs, {"routine": True})

    async def test_nonmodal_native_continuation_retains_clarified_goal(self):
        self.desktop.frame = replace(self.frame, app="example.wizard")
        self.desktop.service = None
        self.first["label"] = "Préparer"
        self.second = dict(id="b" * 16, role="AXButton", label="Créer")
        self.work.state.clarification = {"request": "Créer un aperçu", "question": "Où ?"}
        await plan_steps(self.work, "Dans cette fenêtre", "typed", False, initial=self.outcome_plan())
        self.assert_outcome()
        for call in self.models.ask.await_args_list:
            self.assertIn("pending_question", call.args[0])

    async def test_transition_waits_for_new_controls_even_after_a_parent_only_scan(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.observe(
            Observation(event="frame", epoch=1, app="test", window="w", seq=2, image="dialog")
        )

        def scan(seq, items):
            desktop.labels(Controls(event="controls", epoch=1, window="w", seq=seq, items=items))

        scan(2, [self.first])
        waiting = asyncio.create_task(desktop.visible_controls(0.5, after_buttons={self.first["id"]}))
        await asyncio.sleep(0)
        scan(1, [self.second])
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        scan(2, [self.first, self.second])
        await asyncio.wait_for(waiting, 0.1)
        self.assertEqual(desktop.controls, [self.second])

    async def test_native_wizard_uses_fresh_dialog_and_preserves_human_review(self):
        self.first["label"] = "Review update"
        self.second["label"] = "Install driver"
        self.desktop.frame = replace(self.frame, app="example.editor")
        self.desktop.service = None
        self.models.reason.side_effect = [
            Plan(alternatives=[Press(op="press", id=self.first["id"])], more=False),
            Plan(alternatives=[Finish(op="done")]),
        ]

        def decide(state, questions, *args):
            result = self.vote(state, questions, *args)
            if "scope_a0" in result and self.desktop.frame.seq == 2:
                result["scope_a0"] = "admin"
            return result

        self.votes.ask.side_effect = decide
        await plan_steps(self.work, "Install the requested driver", "typed", False)
        self.assert_outcome()
        self.assertEqual(self.desktop.dispatch.await_args.kwargs, {"approval": "admin"})

    async def test_conflicting_protected_effects_cannot_reuse_the_same_review(self):
        self.models.ask.side_effect = [{"next_button": "b0", "after_press": "admin"}]

        def decide(state, questions, *args):
            result = self.vote(state, questions, *args)
            if "scope_a0" in result and self.desktop.frame.seq == 2:
                result["scope_a0"] = "purchase"
            return result

        self.votes.ask.side_effect = decide
        with self.assertRaises(MissingTarget):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 1)

    async def test_explicit_gesture_overrides_more_and_does_not_act_on_dialog(self):
        self.goal = "gesture"
        self.models.reason.return_value = Plan(
            alternatives=[Press(op="press", id=self.first["id"])], more=True
        )
        await plan_steps(self.work, "Press New Game once", "typed", False)
        self.desktop.dispatch.assert_awaited_once()
        self.models.ask.assert_not_awaited()
        self.models.reason.assert_awaited_once()
        self.desktop.metric.assert_any_call("gesture_done", 1)

    async def test_unknown_delivery_stops_without_a_second_press(self):
        self.desktop.settle.side_effect = UnverifiedReaction("Not visible")
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()
        self.models.reason.assert_not_awaited()

    def outcome_plan(self):
        plan = Plan(alternatives=[Press(op="press", id=self.first["id"])])
        plan._goal = "outcome"
        return plan

    async def test_wait_then_replayed_control_is_blocked(self):
        self.models.ask.side_effect = [{"next_button": "plan"}] * 2
        self.models.reason.side_effect = [
            Plan(alternatives=[Wait(op="wait", ms=100)]),
            self.outcome_plan(),
        ]
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()
        self.desktop.metric.assert_any_call("goal_wait", 1)

    async def test_window_change_or_no_visual_progress_cannot_advance(self):
        for after in (self.frame, replace(self.frame, window="other", image="another")):
            self.desktop.settle.side_effect = None
            self.desktop.settle.return_value = after
            with self.assertRaises(UnverifiedReaction):
                await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.models.ask.assert_not_awaited()

    async def test_repainting_prompt_is_reviewed_afresh_without_losing_confirmation(self):
        self.models.ask.side_effect = [
            {"next_button": "b0", "after_press": "purchase"},
            {"next_button": "b0", "after_press": "inspect"},
            self.completion,
        ]

        def repaint(state, questions, *args):
            if self.desktop.frame.image == self.screen("blue"):
                self.desktop.frame = replace(self.desktop.frame, image="settled", seq=3)
            return self.vote(state, questions, *args)

        self.votes.ask.side_effect = repaint
        await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(
            [c.args[2] for c in self.models.select.await_args_list],
            [self.frame.image, self.screen("blue"), "settled"],
        )
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(self.desktop.dispatch.await_args.kwargs, {"approval": "purchase"})
        self.desktop.metric.assert_any_call("goal_review", 1)

    async def test_denied_prompt_is_never_refreshed_or_posted(self):
        def deny(state, questions, *args):
            answer = self.vote(state, questions, *args)
            if state.get("verify_outcome"):
                answer["check_a0"] = "deny"
            return answer

        self.votes.ask.side_effect = deny
        with self.assertRaises(Rejected):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()
        self.models.ask.assert_awaited_once()
        self.desktop.metric.assert_any_call("goal_denied", 1)

    async def test_visual_click_can_open_a_prompt_with_a_new_named_button(self):
        self.desktop.controls = []
        self.first["label"] = "Outline"
        self.second = dict(self.second, label="Create outline")
        initial = Plan(alternatives=[Click(op="click", x=0.5, y=0.4)])
        initial._goal = "outcome"
        await plan_steps(self.work, "Create an outline", "typed", False, initial=initial)
        self.assertEqual(
            [c.args[0]["op"] for c in self.desktop.dispatch.await_args_list], ["click", "press"]
        )
        self.assertEqual(self.desktop.dispatch.await_args.args[0]["id"], self.second["id"])

    async def test_reverted_transition_blocks_second_input(self):
        async def revert(*args, **kwargs):
            if self.desktop.frame.seq == 2:
                self.desktop.frame = replace(self.frame, seq=3)

        self.desktop.visible_controls.side_effect = revert
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()

    async def test_closing_a_dialog_back_to_the_original_view_is_not_an_outcome(self):
        def settle(before, **kwargs):
            self.land(before)
            if before.seq == 2:
                self.desktop.frame = replace(self.frame, seq=3)
                self.desktop.controls = [self.first]
            return self.desktop.frame

        self.desktop.settle.side_effect = settle
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    async def test_stale_completion_is_never_reported_as_done(self):
        self.models.ask.side_effect = [self.nomination, {"completion": "inspect", "safe": "allow"}]

        def vote(*args):
            if "useful" in args[1]:
                self.desktop.frame = replace(self.desktop.frame, image="unexpected")
            return self.vote(*args)

        self.votes.ask.side_effect = vote
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    def repaint_while_planning(self, action):
        self.desktop.frame = replace(self.frame, app="example.editor", captured_at_ns=100)
        self.desktop.service = None

        def reason(*args, **kwargs):
            self.desktop.frame = replace(self.desktop.frame, seq=2, image="fresh", captured_at_ns=200)
            plan = Plan(alternatives=[action], memory="prior image")
            plan._reasoned = True
            return plan

        self.models.reason.side_effect = reason

    async def test_key_scope_and_target_run_concurrently_and_cannot_answer_for_each_other(self):
        state = dict(
            current_request="Select the whole document with the keyboard",
            continuous=True,
            source="typed",
            assess_goal=True,
            available_ops=["key"],
        )
        action = Key(op="key", key="a", modifiers=["cmd"])
        proposal = Plan(alternatives=[action])
        started, inspected = asyncio.Event(), asyncio.Event()

        async def decide(evidence, questions, image, *_):
            if "goal" in questions:
                self.assertEqual(evidence, {"current_request": state["current_request"]})
                self.assertEqual(set(questions), {"goal"})
                self.assertFalse(image)
                started.set()
                await inspected.wait()
                return {"goal": "outcome"}
            await started.wait()
            self.assertEqual(image, "workspace")
            self.assertIn("check_a0", questions)
            inspected.set()
            return {"pick": "a0", "scope_a0": "routine", "check_a0": "allow", "goal": "gesture"}

        self.votes.ask.side_effect = decide
        async with asyncio.timeout(1):
            await select(self.votes, proposal, state, "workspace")
        self.assertEqual(proposal._goal, "outcome")
        self.assertTrue(proposal.more)

    async def test_interrupt_or_declined_key_cancels_the_parallel_review(self):
        state = dict(
            current_request="Advance the cursor",
            continuous=True,
            source="typed",
            assess_goal=True,
            available_ops=["key"],
        )
        for deny in (True, False):
            started, stopped = asyncio.Event(), asyncio.Event()
            proposal = Plan(alternatives=[Key(op="key", key="right")])

            async def decide(
                evidence, questions, image, *_, started=started, stopped=stopped, deny=deny
            ):
                if "goal" in questions:
                    started.set()
                    try:
                        await asyncio.Future()
                    finally:
                        stopped.set()
                await started.wait()
                if deny:
                    return {"pick": "a0", "scope_a0": "routine", "check_a0": "deny"}
                await asyncio.Future()

            self.votes.ask.side_effect = decide
            async with asyncio.timeout(1):
                task = asyncio.create_task(select(self.votes, proposal, state, "page"))
                await started.wait()
                if not deny:
                    task.cancel()
                with self.assertRaises(PolicyDenied if deny else asyncio.CancelledError):
                    await task
                self.assertTrue(stopped.is_set())
                self.assertIsNone(proposal._routine)
                self.assertIsNone(proposal._goal)

    async def test_repaint_before_tool_review_costs_one_fresh_vote_and_one_dispatch(self):
        self.desktop.shortcut_scope = "drawing"
        self.goal = "gesture"
        self.repaint_while_planning(Key(op="key", key="v"))
        await plan_steps(self.work, "Use the selection tool", "typed", False)
        self.models.reason.assert_awaited_once()
        target, scope = self.votes.ask.await_args_list
        self.assertEqual(target.args[2], "fresh")
        self.assertEqual(scope.args[2], "")
        self.assertEqual(set(scope.args[1]), {"goal"})
        self.assertFalse(self.models.select.await_args.args[0].memory)
        self.desktop.dispatch.assert_awaited_once()
        self.assertEqual(self.desktop.dispatch.await_args.args[1].seq, 2)
        self.desktop.metric.assert_any_call("editor_plan_refreshed", 1)

    async def test_repaint_before_range_review_still_requires_exact_native_readback(self):
        self.desktop.controls = [dict(id="d" * 16, role="AXFocusedField", label="Body")]
        self.repaint_while_planning(SelectText(op="select_text", text="Résumé"))
        self.desktop.dispatch.return_value = "Exact selection verified."
        await plan_steps(self.work, "Select Résumé", "typed", False)
        self.votes.ask.assert_awaited_once()
        self.assertEqual(self.votes.ask.await_args.args[2], "fresh")
        self.desktop.dispatch.assert_awaited_once()
        self.assertEqual(self.desktop.dispatch.await_args.args[1].seq, 2)
        self.desktop.metric.assert_any_call("editor_plan_refreshed", 1)

    async def test_planned_selection_blink_never_buys_a_second_vote(self):
        field = dict(id="d" * 16, role="AXFocusedField", label="Body")
        self.desktop.controls = [field]
        self.desktop.shortcut_scope = None
        self.models.reason.return_value = Plan(alternatives=[SelectText(op="select_text", text="North")])
        self.desktop.dispatch.return_value = "Exact selection verified."

        def blink(*args):
            self.desktop.frame = replace(self.frame, seq=2, image="blink")
            self.desktop.controls = []
            return self.vote(*args)

        self.votes.ask.side_effect = blink
        await plan_steps(self.work, "Select North", "typed", False)
        self.models.reason.assert_awaited_once()
        self.models.select.assert_awaited_once()
        self.votes.ask.assert_awaited_once()
        self.desktop.dispatch.assert_awaited_once()
        self.assertEqual(self.desktop.dispatch.await_args.args[1], self.frame)

    async def test_range_refresh_requires_the_original_document_through_review(self):
        for during_vote in (False, True):
            for focus in (None, ("b" * 16, 2)):
                with self.subTest(during_vote=during_vote, focus=focus):
                    self.setUp()
                    await self.check_document_loss(during_vote, focus)

    async def check_document_loss(self, during_vote, focus):
        self.desktop.controls = [dict(id="d" * 16, role="AXFocusedField", label="Body")]
        self.repaint_while_planning(SelectText(op="select_text", text="North"))
        self.desktop.frame = replace(self.desktop.frame, document_focus=("a" * 16, 1))
        reason = self.models.reason.side_effect

        def plan(*args, **kwargs):
            result = reason(*args, **kwargs)
            if not during_vote:
                self.desktop.frame = replace(self.desktop.frame, document_focus=focus)
            return result

        def vote(*args):
            self.desktop.frame = replace(self.desktop.frame, document_focus=focus)
            return self.vote(*args)

        self.models.reason.side_effect = plan
        self.votes.ask.side_effect = vote
        with self.assertRaises(MissingTarget):
            await plan_steps(self.work, "Select North", "typed", False)
        self.assertEqual(self.models.select.await_count, int(during_vote))
        self.desktop.dispatch.assert_not_awaited()

    async def test_second_repaint_during_tool_review_waits_for_its_scan_before_fresh_vote(self):
        self.desktop.shortcut_scope = "drawing"
        self.goal = "gesture"
        self.repaint_while_planning(Key(op="key", key="v"))

        def vote(*args):
            if self.votes.ask.await_count == 1:
                self.desktop.frame = replace(
                    self.desktop.frame, seq=3, image="final", captured_at_ns=300
                )
                self.desktop.controls = []
                self.desktop.shortcut_scope = None
            return self.vote(*args)

        def scan(**kwargs):
            self.desktop.controls = [self.first]
            self.desktop.shortcut_scope = "drawing"

        self.desktop.visible_controls.side_effect = scan
        self.votes.ask.side_effect = vote
        await plan_steps(self.work, "Use the selection tool", "typed", False)
        self.assertEqual([c.args[2] for c in self.votes.ask.await_args_list], ["fresh", "", "final"])
        self.models.reason.assert_awaited_once()
        self.desktop.dispatch.assert_awaited_once()
        self.assertEqual(self.desktop.dispatch.await_args.args[1].seq, 3)

    async def test_late_editor_change_during_fresh_review_blocks_input_on_identical_pixels(self):
        field = dict(id="d" * 16, role="AXFocusedField", label="Body")
        self.desktop.controls = [field]
        self.repaint_while_planning(SelectText(op="select_text", text="Résumé"))

        def retarget(*args):
            self.desktop.controls = [dict(field, id="e" * 16)]
            return self.vote(*args)

        self.votes.ask.side_effect = retarget
        with self.assertRaises(MissingTarget):
            await plan_steps(self.work, "Select Résumé", "typed", False)
        self.votes.ask.assert_awaited_once()
        self.desktop.dispatch.assert_not_awaited()

    async def test_new_scan_can_arrive_before_review_but_a_denial_cannot_be_retried(self):
        self.desktop.shortcut_scope = "timeline"
        self.repaint_while_planning(Key(op="key", key="x"))
        reason = self.models.reason.side_effect

        def pending_scan(*args, **kwargs):
            plan = reason(*args, **kwargs)
            self.desktop.controls = []
            self.desktop.shortcut_scope = None
            return plan

        def scan(**kwargs):
            self.desktop.controls = [self.first]
            self.desktop.shortcut_scope = "timeline"

        self.models.reason.side_effect = pending_scan
        self.desktop.visible_controls.side_effect = scan
        self.models.select.side_effect = PolicyDenied("Denied")
        with self.assertRaises(PolicyDenied):
            await plan_steps(self.work, "Mark this range", "typed", False)
        self.desktop.visible_controls.assert_awaited_once_with(budget=0.35)
        self.models.select.assert_awaited_once()
        self.assertEqual(self.models.select.await_args.args[2], "fresh")
        self.models.reason.assert_awaited_once()
        self.desktop.dispatch.assert_not_awaited()

    async def test_review_rejects_changed_editor_and_discontinuous_capture(self):
        field = dict(id="d" * 16, role="AXFocusedField", label="Body")
        state = dict(continuous=True, source="speech", current_request="Select 月亮", controls=[field])
        before = replace(self.frame, captured_at_ns=100)
        fresh = replace(before, seq=3, image="next", captured_at_ns=300)
        plan = Plan(alternatives=[SelectText(op="select_text", text="月亮")])
        self.desktop.service = None
        for frame, controls in (
            (replace(fresh, window="another"), [field]),
            (replace(fresh, surface_seq=2), [field]),
            (replace(fresh, captured_at_ns=90), [field]),
            (fresh, [dict(field, id="e" * 16)]),
            (fresh, [dict(field, label="Footer")]),
            (fresh, [field, dict(field, id="e" * 16)]),
            (fresh, [field, self.second]),
            (fresh, []),
        ):
            self.desktop.frame = frame
            self.desktop.controls = controls
            with self.subTest(frame=frame, controls=controls), self.assertRaises(MissingTarget):
                await editor_review_frame(self.work, state, before, plan)
        self.models.select.assert_not_awaited()
        self.desktop.dispatch.assert_not_awaited()

    async def test_refresh_cannot_carry_an_arbitrary_key_a_point_or_an_approval(self):
        state = dict(continuous=True, source="typed", shortcut_scope="drawing", controls=[self.first])
        self.desktop.frame = replace(self.frame, seq=2, image="fresh")
        approved = Plan(alternatives=[Key(op="key", key="v")])
        approved._approval = "admin"
        for plan in (
            approved,
            Plan(alternatives=[Key(op="key", key="delete")]),
            Plan(alternatives=[Click(op="click", x=0.2, y=0.3)]),
        ):
            self.assertIsNone(await editor_review_frame(self.work, state, self.frame, plan))
        self.desktop.visible_controls.assert_not_awaited()

    async def test_gmail_exact_draft_selection_then_local_review_without_raw_input(self):
        self.desktop.service = "gmail"
        field = dict(id="d" * 16, role="AXInsertField", label="Message body")
        self.desktop.controls = [field]

        def highlight(before, **kw):
            self.desktop.frame = replace(before, seq=2, image="highlight")
            return self.desktop.frame

        self.desktop.settle.side_effect = highlight
        style = StyleText(op="style_text", style="underline", enabled=True)
        action = SelectText(op="select_text", text="Doppio", then=style)
        self.models.reason.return_value = Plan(alternatives=[action])
        self.desktop.dispatch.side_effect = ["Exact selection verified.", "Style verified."]
        await plan_steps(self.work, "Underline Doppio in this draft", "typed", False)
        self.assertEqual(
            [call.args[0] for call in self.desktop.dispatch.await_args_list],
            [action.model_dump(), style.model_dump()],
        )
        self.assertTrue(all(c.kwargs.get("routine") for c in self.desktop.dispatch.await_args_list))
        self.assertEqual(self.votes.ask.await_count, 1)
        self.assertEqual(self.models.reason.await_count, 1)
        self.assertEqual(self.votes.ask.await_args.args[0]["requested_style"], style.model_dump())
        self.assertEqual(self.desktop.dispatch.await_args.args[1].image, "highlight")
        self.desktop.metric.assert_any_call("style_review_local", 1)

    async def test_local_style_review_preserves_failed_receipt_without_success_or_retry(self):
        self.desktop.controls = [dict(id="d" * 16, role="AXFocusedField", label="Body")]
        action = SelectText(
            op="select_text", text="North", then=StyleText(op="style_text", style="italic", enabled=True)
        )
        self.desktop.dispatch.side_effect = ["Exact selection verified.", Rejected("Style unavailable")]

        def select_range(before, **_):
            self.desktop.frame = replace(before, seq=2, image="selected")
            return self.desktop.frame

        self.desktop.settle.side_effect = select_range
        with self.assertRaises(Rejected):
            await plan_steps(
                self.work, "Italicize North", "typed", False, initial=Plan(alternatives=[action])
            )
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertEqual(self.models.select.await_count, 1)
        self.assertIsNone(self.work.state.history[0]["action"]["then"])
        self.assertTrue(self.work.state.history[1]["unconfirmed_operation"])
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    async def test_toolbar_repaint_after_readback_reviews_new_view_without_reselecting(self):
        field = dict(id="d" * 16, role="AXFocusedField", label="Body")
        self.desktop.frame = replace(self.frame, app="example.writer")
        self.desktop.controls = [field]
        style = StyleText(op="style_text", style="italic", enabled=False)
        action = SelectText(op="select_text", text="Résumé", then=style)
        self.desktop.dispatch.side_effect = ["Exact selection verified.", "Style verified."]

        def highlight(before, **kw):
            self.desktop.frame = replace(before, seq=2, image="highlight", captured_at_ns=210)
            return self.desktop.frame

        def refresh(**kw):
            self.desktop.frame = replace(self.desktop.frame, seq=3, image="toolbar", captured_at_ns=220)
            self.desktop.controls = [field, self.first]

        self.desktop.settle.side_effect = highlight
        self.desktop.visible_controls.side_effect = refresh
        await plan_steps(
            self.work, "Remove italics from Résumé", "typed", False, initial=Plan(alternatives=[action])
        )
        self.assertEqual(
            [c.args[2] for c in self.votes.ask.await_args_list], [self.frame.image, "toolbar"]
        )
        self.assertEqual(
            [c.args[0] for c in self.desktop.dispatch.await_args_list],
            [action.model_dump(), style.model_dump()],
        )
        self.desktop.metric.assert_any_call("text_view_refreshed", 1)

    async def test_selection_refresh_rejects_retarget_reentry_modal_and_old_pixels(self):
        field = dict(id="d" * 16, role="AXInsertField", label="Body")
        before = replace(self.frame, seq=4, captured_at_ns=200)
        proof = SelectionView(before, range_editor([field]))
        after = replace(before, seq=5, image="later", captured_at_ns=230)
        for controls, frame in [
            ([dict(field, id="e" * 16)], after),
            ([field, self.second], before),
            ([], after),
            ([field], replace(after, surface_seq=5)),
            ([field], replace(after, captured_at_ns=198)),
            ([field], replace(after, window="other")),
        ]:
            self.desktop.controls = controls
            with self.assertRaises(MissingTarget):
                proof.check(self.work, frame)
        self.desktop.dispatch.assert_not_awaited()

    async def test_gesture_refusal_cannot_turn_into_a_different_operation(self):
        self.goal = "gesture"
        double = Click(op="click", button="double", x=0.4, y=0.4)
        self.models.reason.side_effect = [
            Plan(alternatives=[double]),
            Plan(alternatives=[Click(op="click", button="left", x=0.7, y=0.4)]),
        ]
        self.desktop.dispatch.side_effect = ViewNotPosted("No target")
        with self.assertRaises(MissingTarget):
            await plan_steps(self.work, "Double click the highlighted item", "typed", False)
        self.assertEqual(self.models.reason.await_count, 2)
        self.desktop.dispatch.assert_awaited_once()

    async def test_nonempty_selection_receipt_is_insufficient_for_style(self):
        style = StyleText(op="style_text", style="italic", enabled=False)
        self.models.reason.return_value = Plan(
            alternatives=[SelectText(op="select_text", text="星空", then=style)]
        )
        self.desktop.dispatch.return_value = (
            "Nonempty text selection observed. Check the selected words."
        )
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, "取消星空的斜体", "speech", False)
        self.desktop.dispatch.assert_awaited_once()

    async def test_screen_only_literal_and_unbound_style_are_ineligible(self):
        for proposal in (
            SelectText(op="select_text", text="screen"),
            StyleText(op="style_text", style="italic", enabled=True),
        ):
            self.models.reason.return_value = Plan(alternatives=[proposal])
            with self.assertRaises((MissingTarget, Rejected)):
                await plan_steps(self.work, "Format that word", "typed", False)
        self.desktop.dispatch.assert_not_awaited()

    async def test_incomplete_scan_revokes_bindings_until_a_current_rescan(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)

        def observe(seq, image=""):
            desktop.observe(
                Observation(event="frame", epoch=1, app=self.frame.app, window="w", seq=seq, image=image)
            )

        def labels(seq, *, incomplete=False, window="w"):
            hints = {} if incomplete else dict(service="gmail", editor=True, shortcut_scope="drawing")
            desktop.labels(
                Controls(
                    event="controls",
                    epoch=1,
                    window=window,
                    seq=seq,
                    items=[] if incomplete else [self.first],
                    incomplete=incomplete,
                    **hints,
                )
            )

        observe(1, "a")
        labels(1)
        reviewed = desktop.frame
        self.assertEqual(desktop.controls, [self.first])
        observe(2)
        labels(2, incomplete=True)
        observe(3)
        labels(1)
        labels(None)
        self.assertTrue(desktop.frame.controls_incomplete)
        desktop.metric.assert_called_once_with("scan_incomplete", 1)
        self.assertEqual(desktop.controls, [])
        self.assertIsNone(desktop.shortcut_scope)
        self.assertIsNone(desktop.service)
        self.assertFalse(desktop.editor)
        for op in ["press", "fill", "insert"]:
            with self.subTest(op=op), self.assertRaises(Rejected):
                await desktop.dispatch({"op": op, "id": self.first["id"]}, reviewed, routine=True)
        desktop.emit.assert_not_called()
        labels(3)
        labels(2, incomplete=True)
        labels(3, incomplete=True, window="other")
        self.assertFalse(desktop.frame.controls_incomplete)
        self.assertEqual(desktop.controls, [self.first])

    def test_incomplete_scans_require_a_sequence_and_cannot_include_hints(self):
        for invalid in (
            {"seq": None},
            {"items": [self.first]},
            {"shortcut_scope": "drawing"},
            {"service": "gmail"},
            {"editor": True},
        ):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                Controls.model_validate(
                    dict(event="controls", epoch=1, window="w", seq=1, items=[], incomplete=True)
                    | invalid
                )

    async def test_failed_scan_is_not_evidence_for_a_planner_or_a_comparison(self):
        goal = TurnGoal(scope="outcome", attempted=[{"op": "press"}])
        current = replace(self.frame, seq=2, image="changed", controls_incomplete=True)
        self.desktop.frame = current
        self.desktop.controls = []
        goal.observed(self.frame, current)
        state = dict(verify_outcome=True, continuous=True)
        self.assertFalse(await goal.complete(self.work, state, current))
        self.models.ask.assert_not_awaited()
        with self.assertRaises(UnverifiedReaction):
            goal.review(self.outcome_plan(), Finish(op="done"), current, self.desktop)
        self.assertIsNone(goal.incomplete)

    async def test_incomplete_scan_during_comparison_blocks_completion_on_identical_pixels(self):
        self.animated_result()

        def compare(*args):
            self.desktop.frame = replace(self.desktop.frame, controls_incomplete=True)
            return {"completion": "complete", "safe": "allow"}

        self.models.ask.side_effect = compare
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])
        self.desktop.dispatch.assert_awaited_once()

    def test_enabled_modal_controls_supersede_covered_parent(self):
        desktop = NativeDesktop(Mock(), Mock(), Mock(), lambda: True)
        desktop.observe(Observation(event="frame", epoch=1, app="test", window="w", seq=1, image="a"))
        disabled = dict(self.second, id="d" * 16, enabled=False)
        desktop.labels(
            Controls(
                event="controls", epoch=1, window="w", seq=1, items=[self.first, self.second, disabled]
            )
        )
        self.assertEqual(desktop.controls, [self.second])
        desktop.labels(Controls(event="controls", epoch=1, window="w", seq=0, items=[self.first]))
        self.assertEqual(desktop.controls, [self.second])
        desktop.labels(
            Controls(event="controls", epoch=1, window="w", seq=1, items=[self.first, disabled])
        )
        self.assertEqual(desktop.controls, [])
        self.assertTrue(desktop.modal_active)

    async def test_disabled_dialog_cannot_complete_a_result_even_when_the_action_menu_is_empty(self):
        self.animated_result()

        def disable(**_):
            self.desktop.modal_active = True

        self.desktop.visible_controls.side_effect = disable
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(
                self.work, "Render the preview", "typed", False, initial=self.outcome_plan()
            )
        self.desktop.dispatch.assert_awaited_once()
        self.models.ask.assert_not_awaited()
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    def test_review_and_decision_signals_are_numeric_and_allowlisted(self):
        folder = self.enterContext(TemporaryDirectory())
        path = Path(folder) / "timing.jsonl"
        metrics = Metrics(Mock(), path, context=lambda: (1, 1))
        for name in REVIEW_TIMINGS:
            Timing(event="timing", epoch=1, turn=1, name=name, ms=4)
        names = (
            DECISION_SIGNALS
            | REVIEW_TIMINGS
            | {
                "turn_step",
                "request_index",
                "dispatch_attempt",
                "plan_ms",
                "selection_ms",
                "scan_wait_ms",
                "intent_prefetch_ms",
                "window_deferred",
                "routing_refreshed",
                "workspace_refreshed",
                "window_ambiguous",
                "text_match_failed",
                "text_scope_failed",
                "text_safety_failed",
                "goal_compare",
            }
        )
        for name in names:
            metrics(name, 4)
            metrics(name, "content")
        metrics("unknown", 1)
        records = [json.loads(line) for line in path.read_text().splitlines()]
        self.assertCountEqual([(r["metric"], r["value"]) for r in records], [(n, 4) for n in names])
        (row,) = summarize(records + records)
        self.assertEqual(row["review_open_count"], 2)
        self.assertEqual(row["review_clarify_count"], 2)
        self.assertEqual(row["window_deferred"], 2)
