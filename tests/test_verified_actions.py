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
from unittest.mock import AsyncMock, Mock

from PIL import Image, ImageDraw

from benchmark.voice_monitor import summarize
from doppio.adapters.desktop import NativeDesktop
from doppio.core.agent import execute, plan_steps
from doppio.core.selection import select
from doppio.core.shortcuts import DirectChoices
from doppio.core.workflows.context import Work
from doppio.domain.actions import Click, Finish, Plan, Press, SelectText, StyleText, Wait
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import MissingTarget, Rejected, UnverifiedReaction, ViewNotPosted
from doppio.domain.events import Control, Controls, Observation, Timing
from doppio.metrics import DECISION_SIGNALS, REVIEW_TIMINGS, Metrics


class VerifiedActions(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.first = {"id": "a" * 16, "role": "AXButton", "label": "New Game"}
        self.second = {"id": "b" * 16, "role": "AXButton", "label": "Start New Game", "modal": True}
        self.frame = Frame(1, "window", "com.google.Chrome", "initial", time.monotonic())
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
        self.models.ask.return_value = {"next_button": "b0", "after_press": "inspect"}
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
            before, seq=before.seq + 1, image="dialog" if before.seq == 1 else "result"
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
            ["initial", "dialog", "result"],
        )
        self.assertEqual(self.desktop.settle.await_count, 2)
        self.desktop.metric.assert_any_call("goal_done", 1)
        self.work.ui.reply.assert_not_called()

    async def test_2048_direct_result_continues_past_terminal_hint_and_verifies_board(self):
        direct = self.direct("outcome", button_goal="outcome")
        self.assertTrue(direct.outcome)
        await execute(self.work, self.request, "speech", "command", direct=direct)
        self.assert_outcome()
        self.assertEqual(self.models.reason.await_count, 1)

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
            {"next_button": "b0", "after_press": "inspect"},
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
        self.models.reason.assert_not_called()
        self.desktop.metric.assert_any_call("goal_done", 1)
        evidence, questions, pair = self.models.ask.await_args.args
        self.assertTrue(evidence["verify_outcome"])
        self.assertIn("completion", questions)
        with Image.open(io.BytesIO(base64.b64decode(pair))) as comparison:
            self.assertGreater(comparison.getpixel((175, 165))[0], 180)
            self.assertGreater(comparison.getpixel((175, comparison.height - 135))[1], 90)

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

    async def test_an_inconclusive_comparison_cannot_be_overruled_by_done_on_same_image(self):
        self.desktop.frame = replace(self.frame, image=self.screen("red"))

        def land(before, **kwargs):
            self.desktop.frame = replace(before, seq=2, image=self.screen("blue"))
            self.desktop.controls = []
            return self.desktop.frame

        self.desktop.settle.side_effect = land
        self.models.ask.return_value = {"completion": "inspect", "safe": "allow"}
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.desktop.dispatch.assert_awaited_once()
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
        self.assertEqual(self.votes.ask.await_args.args[2], "initial")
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
        self.models.ask.return_value = {"next_button": "b0", "after_press": "inspect"}
        await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assert_outcome()
        evidence, questions, image = self.models.ask.await_args_list[0].args
        self.assertTrue(evidence["verify_outcome"])
        self.assertEqual(image, "dialog")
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
        self.assertIn("pending_question", self.models.ask.await_args.args[0])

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
        self.models.ask.return_value = {"next_button": "b0", "after_press": "admin"}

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
        self.models.ask.return_value = {"next_button": "plan"}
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
        ]

        def repaint(state, questions, *args):
            if self.desktop.frame.image == "dialog":
                self.desktop.frame = replace(self.desktop.frame, image="settled", seq=3)
            return self.vote(state, questions, *args)

        self.votes.ask.side_effect = repaint
        await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(
            [c.args[2] for c in self.models.select.await_args_list],
            ["initial", "dialog", "settled", "result"],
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
        def vote(*args):
            if "useful" in args[1]:
                self.desktop.frame = replace(self.desktop.frame, image="unexpected")
            return self.vote(*args)

        self.votes.ask.side_effect = vote
        with self.assertRaises(UnverifiedReaction):
            await plan_steps(self.work, self.request, "typed", False, initial=self.outcome_plan())
        self.assertEqual(self.desktop.dispatch.await_count, 2)
        self.assertNotIn("goal_done", [c.args[0] for c in self.desktop.metric.call_args_list])

    async def test_gmail_exact_draft_selection_then_separate_review_without_raw_input(self):
        self.desktop.service = "gmail"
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
        self.assertEqual(self.votes.ask.await_count, 2)
        self.assertEqual(self.models.reason.await_count, 1)
        self.assertNotEqual(self.votes.ask.await_args_list[0].args[2], self.votes.ask.await_args.args[2])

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
