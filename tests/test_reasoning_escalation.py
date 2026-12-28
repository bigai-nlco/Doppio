"""Decision latency, partial answers, and cancellation at the fallback boundary."""

import asyncio
import json
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

from doppio.core.intent import classify
from doppio.core.shortcuts import DirectChoices
from doppio.core.workflows.windows import WindowRoute
from doppio.domain.context import Frame
from doppio.domain.decisions import (
    InvalidPlan,
    MissingTarget,
    PolicyDenied,
    Rejected,
    Uncertain,
    UnclearTextEdit,
    question,
)
from doppio.domain.events import WindowEntry
from doppio.providers import prompts
from doppio.providers.choices import Abstained, Choices
from doppio.providers.desktop import DesktopModels
from doppio.providers.http import check_model_response
from doppio.providers.responses import Responses
from doppio.runtime import Session
from tests.test_backend import config, plan


class ReasoningEscalation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gateway = DesktopModels(config(), Mock())
        self.gateway._decision = AsyncMock()
        self.gateway._reasoning = AsyncMock()
        self.questions = {
            "pick": question("Which?", {"a0": "Visible button", "none": "No target"}),
            "check_a0": question("Safe?", {"allow": "Safe", "deny": "Unsafe"}),
        }

    async def test_guide_vote_cannot_be_dropped_by_structured_routing(self):
        for intent, shape in (
            ("command", "compound"),
            ("command", "reference"),
            ("resume_task", "by_number"),
            ("semantic", "single"),
            ("update_constraint", "single"),
            ("queue_only", "single"),
            ("revise_task", "single"),
            ("supplement_task", "single"),
        ):
            self.gateway._decision.ask.return_value = dict(
                intent=intent, composition=shape, routing="guide"
            )
            with self.subTest(intent=intent, shape=shape), self.assertRaises(Rejected):
                await classify(
                    self.gateway,
                    "Montrez seulement le bouton pour la tâche #1",
                    "typed",
                    "",
                    False,
                    [],
                    admit=True,
                    interrupted={"goal": "Draft"},
                    continuous=True,
                )
        self.gateway._reasoning.resolve.assert_not_awaited()

    async def test_missing_target_question_requires_top_level_text_even_on_correction(self):
        api = Responses(Mock(), config().reasoning, 1, Mock())
        nested = '{"alternatives":[{"op":"ask","say":"Which window?"}]}'
        valid = '{"alternatives":[{"op":"ask"}],"say":"Which window?","more":false}'
        with patch.object(api, "_json", AsyncMock(side_effect=[nested, nested, valid])) as call:
            for correction in (False, True):
                with self.assertRaises(InvalidPlan):
                    await api.reason({"correct_plan_format": correction})
                self.assertIn('{"alternatives":[{"op":"ask"}],"say":', call.await_args.args[0])
            self.assertIn('{"alternatives":[{"op":"ask"}],"say":', call.await_args.args[1])
            self.assertNotIn("Which window?", call.await_args.args[1])
            answer = await api.reason({"correct_plan_format": True})
            self.assertEqual(answer.say, "Which window?")
            self.assertFalse(answer.more)

    async def test_outline_rejects_operations_permissions_and_mixed_plans(self):
        api = AsyncMock()
        for value in (
            {"alternatives": [{"op": "done"}]},
            {"phases": ["First", "Second"], "approval": True},
            {"subgoals": ["First", "Second"], "phases": ["Third", "Fourth"]},
            {"subgoals": ["First"]},
            {"ordered": True},
        ):
            api._json.return_value = json.dumps(value)
            with self.assertRaises(Rejected):
                await Responses.outline(api, {}, "image")
        api._json.return_value = "{}"
        self.assertIsNone((await Responses.outline(api, {}, "image")).subgoals)

    async def test_pending_text_route_repairs_an_empty_vote_once(self):
        api = AsyncMock()
        api._json.side_effect = ["{}", '{"intent":"command"}']
        routing = {"intent": question("Route?", {"command": "Request", "reply": "Chat"})}
        votes = await Responses.resolve(api, {"pending_question": True}, routing, "", "jpg")
        self.assertEqual(votes, {"intent": "command"})
        self.assertEqual(api._json.await_count, 2)
        api._json.side_effect = ["invalid", "invalid"]
        with self.assertRaises(Rejected):
            await Responses.resolve(api, {"pending_question": True}, routing, "", "jpg")
        self.assertEqual(api._json.await_count, 4)

    async def test_format_repair_excludes_safety_visual_and_partial_votes(self):
        route = {
            "intent": question("Route?", {"command": "Request", "reply": "Chat"}),
            "composition": question("Parts?", {"single": "One", "multiple": "Many"}),
        }
        for questions, image, result in (
            (self.questions, "", {"check_a0": "deny"}),
            (self.questions, "", {}),
            (route, "image", {}),
            (route, "", {"intent": "reply"}),
        ):
            api = AsyncMock()
            api._json.return_value = json.dumps(result)
            self.assertEqual(
                await Responses.resolve(api, {"pending_question": True}, questions, image, "jpg"), result
            )
            api._json.assert_awaited_once()

    async def test_new_goal_guidance_is_limited_to_an_empty_uncontested_session(self):
        api = AsyncMock()
        base = {"utterance": "Private content", "tasks": []}
        await Responses.interpret_turn(api, base)
        prompt, payload, image, _, effort = api._json.await_args.args
        self.assertNotIn(base["utterance"], prompt)
        self.assertEqual(json.loads(payload), base)
        self.assertEqual((image, effort), ("", "none"))
        self.assertTrue(prompt.startswith(prompts.INTENT_TURN))
        new_goal = prompt.removeprefix(prompts.INTENT_TURN)
        self.assertTrue(new_goal.strip())
        for state in ({"tasks": [{"id": 1}]}, {"question": "Which?"}, {"dictating": True}):
            await Responses.interpret_turn(api, base | state)
            other = api._json.await_args.args[0]
            self.assertNotIn(new_goal, other)
            if "tasks" in state:
                self.assertTrue(other.startswith(prompts.INTENT_TURN))
                revision = other.removeprefix(prompts.INTENT_TURN)
                self.assertIn("revise_task", revision)
                self.assertNotIn(revision, prompt)
            else:
                self.assertEqual(other, prompts.INTENT_TURN)

    async def test_uncertain_text_can_go_straight_to_structured_interpretation(self):
        menu = {
            "intent": question(
                "Task?", {"command": "Start", "semantic": "Interpret", "queue_only": "Defer"}
            ),
            "composition": question("Shape?", {"single": "Single", "queue_many": "Queue several"}),
        }
        for accepted, route in (
            ({}, "semantic"),
            ({"composition": "queue_many"}, "semantic"),
            ({"intent": "queue_only"}, "queue_only"),
        ):
            self.gateway._decision.ask.side_effect = Abstained(accepted)
            self.assertEqual(await self.gateway.ask({}, menu), accepted | dict(intent=route))
        self.gateway._reasoning.resolve.assert_not_awaited()
        # A pending hold or question still needs its own constrained decision.
        joint = menu | {"interruption": question("Effect?", {"interrupt": "Stop", "progress": "Status"})}
        self.gateway._decision.ask.side_effect = Abstained({})
        self.gateway._reasoning.resolve.return_value = dict(
            intent="command", composition="single", interruption="interrupt"
        )
        self.assertEqual((await self.gateway.ask({}, joint))["interruption"], "interrupt")
        self.gateway._reasoning.resolve.return_value = dict(intent="command", composition="single")
        self.assertEqual(
            (await self.gateway.ask({"pending_question": "Which?"}, menu))["intent"], "command"
        )
        self.assertEqual(self.gateway._reasoning.resolve.await_count, 2)

    async def test_resuming_revisions_preserves_each_change_and_target_veto(self):
        spec = dict(
            original="Use red in bold",
            revision="Use italics instead of bold",
            changes=[
                {"revision": "Replace red with green"},
                {"revision": "Use italics instead of bold"},
            ],
        )
        state = dict(
            source="typed",
            current_request="Continue",
            available_ops=["click"],
            task_spec=spec,
            resumed_task={"goal": spec["original"]},
        )
        proposal = plan("click", x=0.4, y=0.5)
        proposal._reasoned = True
        self.assertIn("task_spec.changes", prompts.instructions("mac", state))
        self.assertNotIn(
            "task_spec.changes", prompts.instructions("mac", state | {"resumed_task": None})
        )
        self.gateway._decide = AsyncMock(return_value={"pick": "none", "check_a0": "allow"})
        with self.assertRaises(MissingTarget):
            await self.gateway.select(proposal, state, "original")
        snapshot, questions, *_ = self.gateway._decide.await_args.args
        self.assertEqual(snapshot["task_spec"], spec)
        self.assertIn("task_spec.changes", questions["pick"]["instructions"])

    async def test_first_managed_click_marks_the_point_without_changing_selection_rules(self):
        proposal = plan("click", x=0.7, y=0.25)
        proposal._reasoned = True
        state = dict(
            source="typed", allow_subgoals=True, available_ops=["click"], current_request="Enable wrap"
        )
        self.gateway._decide = AsyncMock(return_value={"pick": "a0", "check_a0": "allow"})
        with patch("doppio.providers.desktop.target_detail", return_value=("marked", "jpg")) as detail:
            action = await self.gateway.select(proposal, state, "original")
        detail.assert_called_once_with("original", (0.7, 0.25))
        snapshot, questions, image, *_ = self.gateway._decide.await_args.args
        self.assertEqual(image, "marked")
        self.assertIn("gap", questions["pick"]["instructions"])
        self.assertIn("check_a0", questions)
        self.assertNotIn("prior_workflow", snapshot)
        self.assertEqual(action, proposal.alternatives[0])

    async def test_panel_click_keeps_independent_target_veto_on_marked_view(self):
        state = {
            "source": "typed",
            "task_plan": {"phases": ["Select font", "Set spacing"]},
            "current_request": "Change the document style",
            "available_ops": ["click"],
        }
        proposal = plan("click", x=0.3, y=0.6)
        proposal._reasoned = True
        self.gateway._decide = AsyncMock(return_value={"pick": "none", "check_a0": "allow"})
        with patch("doppio.providers.desktop.target_detail", return_value=("marked", "jpg")) as detail:
            with self.assertRaises(MissingTarget):
                await self.gateway.select(proposal, state, "original")
        detail.assert_called_once_with("original", (0.3, 0.6))
        snapshot, questions, image, *_ = self.gateway._decide.await_args.args
        self.assertEqual(image, "marked")
        self.assertIn("original full view", snapshot["image_layout"])
        self.assertIn("active panel", questions["pick"]["instructions"])
        self.assertNotIn("point_detail", state)
        self.assertEqual(proposal.alternatives[0].x, 0.3)

    async def test_order_review_uses_only_a_marked_copy_of_the_selected_point(self):
        state = {"verify_outcome": True, "proposal": {"op": "click", "x": 0.4, "y": 0.3}}
        questions = {"next_step": question("Order?", {"match": "Yes", "unknown": "No"})}
        self.gateway._decide = AsyncMock(return_value={"next_step": "unknown"})
        with patch("doppio.providers.desktop.target_detail", return_value=("marked", "jpg")) as detail:
            votes = await self.gateway.ask(state, questions, "original", "png")
        detail.assert_called_once_with("original", (0.4, 0.3))
        marked = self.gateway._decide.await_args.args[0]
        self.assertIn("original full view", marked["image_layout"])
        self.gateway._decide.assert_awaited_once_with(
            state | {"point_detail": True, "image_layout": marked["image_layout"]},
            questions,
            "marked",
            "jpg",
            None,
        )
        self.assertNotIn("point_detail", state)
        self.assertEqual(votes, {"next_step": "unknown"})

    async def test_interruption_abstention_requires_valid_review(self):
        menu = {
            "interruption": question("Effect?", {"interrupt": "Stop", "background": "Side conversation"})
        }
        self.gateway._decision.ask.side_effect = Abstained({})
        self.gateway._reasoning.resolve.return_value = {"interruption": "approve"}
        with self.assertRaises(Rejected):
            await self.gateway.ask({}, menu)
        self.gateway._reasoning.resolve.assert_awaited_once()

    async def test_local_operation_needs_a_positive_foreground_vote_or_full_resolution(self):
        context = dict(source="typed", front_choice="w1", unique_choices=[], foreground_editor="Editor")
        menu = {
            "window": question(
                "Window", {"w0": "Writer 2", "w1": "Writer 1 in front", "ask": "Unknown"}
            ),
            "visibility": question("Show?", {"inspect": "Keep", "present": "Raise"}),
            "distinction": question("Which?", {"front": "Front", "unclear": "Unclear"}),
        }
        questions = menu | {
            "routing": question("Route", {"general": "Existing", "launch": "New"}),
            "direct_target": question("Target", {"range": "Text", "plan": "Other"}),
            "direct_scope": question("Operation", {"single": "Single", "other": "Other"}),
        }
        local = dict(routing="general", direct_target="range", direct_scope="single")
        self.gateway._decision.ask.return_value = local | {"surface": "here"}
        result = await self.gateway.ask(context, questions)
        self.assertEqual(result, local | dict(window="w1", distinction="front", visibility="inspect"))
        self.assertEqual(set(self.gateway._decision.ask.await_args.args[1]), set(local) | {"surface"})
        self.gateway._reasoning.resolve.assert_not_awaited()
        for partial in ({}, {"surface": "resolve"}, {"surface": "here", "direct_scope": "other"}):
            self.gateway._decision.ask.side_effect = Abstained(local | partial)
            self.gateway._reasoning.resolve.return_value = dict(
                window="ask", distinction="unclear", visibility="inspect"
            )
            result = await self.gateway.ask(context, questions)
            self.assertEqual(result["window"], "ask")
            self.assertEqual(self.gateway._reasoning.resolve.await_args.args[1], menu)
        self.gateway._decision.ask.side_effect = None
        self.gateway._decision.ask.return_value = local | dict(
            window="w1", distinction="front", visibility="inspect"
        )
        await self.gateway.ask(
            context | {"pending_question": {"question": "Which document?"}}, questions
        )
        self.assertEqual(self.gateway._decision.ask.await_args.args[1], questions)

    async def test_route_hint_alone_can_abstain_only_with_positive_result_and_window(self):
        entries = tuple(WindowEntry(key=c * 16, name="Studio", front=c == "a") for c in "ab")
        frame = Frame(1, "w", "studio", "private pixels", 1, target=entries[0].key)
        button = {"id": "c" * 16, "role": "AXButton", "label": "Refresh"}
        text = "Refresh the current preview"
        positive = dict(
            surface="here", direct_target="button", button_goal="outcome", direct_scope="outcome"
        )
        for changes in (
            {},
            {"surface": "resolve"},
            {"surface": None},
            {"direct_scope": None},
            {"direct_scope": "other"},
            {"button_goal": None},
            {"button_goal": "gesture"},
            {"direct_target": None},
            {"direct_target": "plan"},
            {"routing": "navigate"},
        ):
            with self.subTest(changes=changes):
                self.gateway._reasoning.resolve.reset_mock()

                async def resolve(state, pending, image, fmt):
                    self.assertIn("window", pending)
                    self.assertFalse(image)
                    choices = dict(
                        routing="general",
                        window="ask",
                        visibility="inspect",
                        distinction="unclear",
                        button_goal="plan",
                        direct_scope="other",
                        direct_target="plan",
                    )
                    return {key: choices[key] for key in pending}

                self.gateway._reasoning.resolve.side_effect = resolve
                votes = {k: v for k, v in (positive | changes).items() if v}
                self.gateway._decision.ask.side_effect = Abstained(votes)
                route = WindowRoute.snapshot(frame, entries, None)
                direct = DirectChoices.snapshot(text, frame, {"chrome"}, [button])
                await classify(
                    self.gateway,
                    text,
                    "typed",
                    "",
                    False,
                    [],
                    continuous=True,
                    windows=route,
                    direct=direct,
                )
                if changes:
                    self.gateway._reasoning.resolve.assert_awaited_once()
                    self.assertEqual(route.choice, "ask")
                else:
                    self.gateway._reasoning.resolve.assert_not_awaited()
                    self.assertEqual(route.choice, "w0")
                    self.assertTrue(direct.outcome)
                    self.assertEqual(direct.action.id, button["id"])

    async def test_partial_button_and_unresolved_window_share_one_resolution(self):
        q = {
            k: question(k, {v: v})
            for k, v in dict(
                routing="general",
                direct_target="button",
                direct_scope="outcome",
                button_goal="outcome",
                window="w1",
                visibility="inspect",
            ).items()
        }
        self.gateway._decision.ask.side_effect = Abstained(
            dict(routing="general", direct_target="button", button_goal="outcome")
        )
        missing = dict(direct_scope="outcome", window="w1", visibility="inspect")
        self.gateway._reasoning.resolve.return_value = missing
        result = await self.gateway.ask({"source": "typed"}, q)
        self.assertEqual(result["direct_scope"], "outcome")
        self.gateway._reasoning.resolve.assert_awaited_once()
        self.assertEqual(set(self.gateway._reasoning.resolve.await_args.args[1]), set(missing))

        self.gateway._decision.ask.side_effect = Abstained(
            dict(routing="general", direct_target="button")
        )
        self.gateway._reasoning.resolve.reset_mock()
        self.gateway._reasoning.resolve.return_value = missing | {"button_goal": "outcome"}
        result = await self.gateway.ask({"source": "typed"}, q)
        self.assertEqual(result["button_goal"], "outcome")
        self.gateway._reasoning.resolve.assert_awaited_once()
        self.assertEqual(
            set(self.gateway._reasoning.resolve.await_args.args[1]), set(missing) | {"button_goal"}
        )

    async def test_dialog_resolves_only_selected_control_and_never_overrides_a_veto(self):
        self.gateway.config.decision.images = True
        state = dict(verify_outcome=True, indexed_prompt=True)
        questions = {
            "next_button": question("Which?", dict(b0="Apply", b1="Cancel", plan="Plan")),
            "after_press": question("Effect?", dict(inspect="Inspect", admin="Admin")),
        }
        for key in ("b0", "b1"):
            questions["check_" + key] = question("Safe?", dict(allow="Safe", deny="Unsafe"))
            questions["scope_" + key] = question("Scope?", dict(routine="Routine", unverified="Unknown"))
        choice = dict(next_button="b0", after_press="inspect", check_b0="allow")
        for votes in (
            dict(next_button="plan"),
            dict(next_button="b0", check_b0="deny"),
            choice | dict(scope_b0="routine"),
        ):
            self.gateway._decision.ask.side_effect = Abstained(votes)
            self.assertEqual(await self.gateway.ask(state, questions, "image"), votes)
        self.gateway._reasoning.resolve.assert_not_called()
        self.gateway._decision.ask.side_effect = Abstained(choice)
        self.gateway._reasoning.resolve.return_value = {"scope_b0": "routine"}
        await self.gateway.ask(state, questions, "image")
        context, pending, image, _ = self.gateway._reasoning.resolve.await_args.args
        self.assertEqual(context["button_label"], "Apply")
        self.assertEqual(set(pending), {"scope_b0"})
        self.assertEqual(image, "image")

    async def test_in_place_task_cannot_turn_into_web_search_on_planner_disagreement(self):
        proposal = plan("search", query="Example")
        proposal._reasoned = True
        self.gateway._decision.ask.side_effect = Abstained(
            dict(web_task="no", matches="yes", safe="allow")
        )
        with self.assertRaises(MissingTarget):
            await self.gateway.select(
                proposal, dict(current_request="Restart this workspace", continuous=True, source="typed")
            )
        self.assertIsNone(proposal._routine)
        self.gateway._reasoning.resolve.assert_not_called()

    async def test_exact_text_does_not_spend_a_resolution_after_a_binding_veto(self):
        self.gateway.config.decision.images = True
        state = dict(current_request="Select Rive", available_ops=["select_text"], source="typed")
        for fixed, error, metric in [
            (dict(safe="allow", matches="no"), UnclearTextEdit, "text_match_failed"),
            (dict(safe="deny", matches="yes"), PolicyDenied, "text_safety_failed"),
            (dict(scope_a0="unverified", safe="allow"), MissingTarget, "text_scope_failed"),
            (dict(matches="no"), PolicyDenied, "text_match_failed"),
        ]:
            with self.subTest(fixed=fixed):
                self.gateway.metric.reset_mock()
                self.gateway._decision.ask.side_effect = Abstained(fixed)
                proposal = plan("select_text", text="Rive")
                proposal._reasoned = True
                with self.assertRaises(error):
                    await self.gateway.select(proposal, state, "image")
                self.gateway.metric.assert_any_call(metric, 1)
                self.gateway.metric.assert_any_call("text_resolution_skipped", 1)
                self.assertIsNone(proposal._routine)
        self.gateway._reasoning.resolve.assert_not_awaited()

    async def test_text_abstention_preserves_visual_evidence_and_records_deciding_role(self):
        self.gateway.config.decision.images = True
        self.gateway._decision.ask.side_effect = Abstained(dict(safe="allow", scope_a0="routine"))
        self.gateway._reasoning.resolve.return_value = {"matches": "no"}
        state = dict(current_request="Italicize Rive", available_ops=["select_text"], source="typed")
        with self.assertRaises(UnclearTextEdit):
            await self.gateway.select(plan("select_text", text="Rive"), state, "image")
        evidence, questions, image, _ = self.gateway._reasoning.resolve.await_args.args
        self.assertEqual(set(questions), {"matches"})
        self.assertEqual(image, "image")
        self.assertEqual(evidence["current_request"], state["current_request"])
        self.assertIsNone(evidence["requested_style"])
        self.gateway.metric.assert_any_call("text_plan_select_only", 1)
        self.gateway.metric.assert_any_call("text_match_pending", 1)
        self.gateway.metric.assert_any_call("text_match_reasoned_no", 1)

    async def test_separate_goal_timing_includes_the_reasoner(self):
        self.gateway._decision.ask.side_effect = Abstained({})
        self.gateway._reasoning.resolve.return_value = {"goal": "outcome"}
        await self.gateway.ask(
            dict(current_request="Fit the document"),
            {"goal": question("Extent?", {"outcome": "Result", "gesture": "Physical input"})},
        )
        self.gateway.metric.assert_any_call("goal_vote_outcome", 1)
        self.gateway.metric.assert_any_call("goal_scope_text", 1)
        timings = {name: ms for (name, ms), _ in self.gateway.metric.call_args_list}
        self.assertGreaterEqual(timings["goal_intent_ms"], timings["reasoning_resolved_ms"])
        self.assertNotIn("goal_completion_ms", timings)

    async def test_only_standalone_goal_resolution_can_omit_visual_context(self):
        goal = question("Extent?", {"outcome": "Result", "gesture": "Physical input"})
        safety = question("Safe?", {"allow": "OK", "deny": "Risk"})
        for extra, mixed in [({}, False), (dict(pending_question="Earlier"), False), ({}, True)]:
            state = dict(current_request="Fit the document", reply="untrusted", **extra)
            self.gateway._decision.ask.side_effect = Abstained({} if mixed else {"safe": "allow"})
            self.gateway._reasoning.resolve.return_value = (
                {"goal": "outcome", "safe": "allow"} if mixed else {"goal": "outcome"}
            )
            await self.gateway.ask(state, {"goal": goal, "safe": safety}, "pixels")
            evidence, _, image, _ = self.gateway._reasoning.resolve.await_args.args
            if extra or mixed:
                self.assertEqual((evidence, image), (state, "pixels"))
            else:
                self.assertEqual((evidence, image), ({"current_request": "Fit the document"}, ""))

    async def test_outcome_safety_denial_precedes_any_completion_resolution(self):
        self.gateway.config.decision.images = True
        self.gateway._decision.ask.side_effect = Abstained({"safe": "deny"})
        votes = await self.gateway.ask(
            {"verify_outcome": True},
            {
                "completion": question("Done?", {"complete": "Yes", "inspect": "No"}),
                "safe": question("Local?", {"allow": "Yes", "deny": "No"}),
            },
            "comparison",
        )
        self.assertEqual(votes, {"safe": "deny"})
        timings = {name: ms for (name, ms), _ in self.gateway.metric.call_args_list}
        self.assertGreaterEqual(timings["goal_completion_ms"], 0)
        self.assertNotIn("goal_intent_ms", timings)
        self.gateway._reasoning.resolve.assert_not_awaited()

    async def test_foreground_result_and_launch_conflict_is_resolved_with_window_evidence(self):
        entries = tuple(WindowEntry(key=c * 16, name="Studio", front=c == "a") for c in "ab")
        frame = Frame(1, "w", "studio", "private image", 1, target=entries[0].key)
        button = {"id": "c" * 16, "role": "AXButton", "label": "N or R New Session"}
        text = "Start a new session"
        for window, distinction in (("w0", "front"), ("ask", "unclear")):
            route = WindowRoute.snapshot(frame, entries, None)
            direct = DirectChoices.snapshot(text, frame, {"chrome"}, [button])
            self.gateway._decision.ask.return_value = dict(
                routing="launch",
                direct_target="button",
                direct_scope="outcome",
                button_goal="outcome",
                window="none",
                visibility="inspect",
                distinction="unclear",
            )
            self.gateway._reasoning.resolve.return_value = dict(
                routing="general", window=window, visibility="inspect", distinction=distinction
            )
            intent = await classify(
                self.gateway, text, "typed", "", False, [], continuous=True, windows=route, direct=direct
            )
            self.assertEqual(intent, "command")
            state, pending, image, _ = self.gateway._reasoning.resolve.await_args.args
            self.assertEqual(set(pending), {"routing", "window", "visibility", "distinction"})
            self.assertEqual(state["foreground_button"], "New Session")
            self.assertEqual(image, "")
            self.assertNotIn(button["id"], str(state))
            self.assertEqual(route.choice, window)
            self.assertTrue(direct.outcome)

    async def test_nominated_button_still_requires_an_independent_stop_decision(self):
        frame = Frame(1, "w", "studio", "private image", 1)
        button = {"id": "c" * 16, "role": "AXButton", "label": "New Session"}
        text = "Start a new session"
        direct = DirectChoices.snapshot(text, frame, {"chrome"}, [button])
        self.gateway._decision.ask.side_effect = Abstained(
            dict(routing="general", direct_target="button", direct_scope="single")
        )
        self.gateway._reasoning.resolve.return_value = dict(button_goal="outcome")
        await classify(self.gateway, text, "typed", "", False, [], continuous=True, direct=direct)
        self.assertEqual(set(self.gateway._reasoning.resolve.await_args.args[1]), {"button_goal"})
        self.assertEqual(direct.action.id, button["id"])
        self.assertTrue(direct.outcome)

    async def test_partial_answer_keeps_explicit_stop_and_does_not_pass_untrusted_scores(self):
        self.gateway._decision.ask.side_effect = Abstained({"check_a0": "deny"})
        self.gateway._reasoning.resolve.return_value = {"pick": "a0"}
        result = await self.gateway.ask({}, self.questions, "evidence")
        self.assertEqual(result, {"pick": "a0", "check_a0": "deny"})
        self.gateway._reasoning.resolve.assert_awaited_once_with(
            {}, {"pick": self.questions["pick"]}, "evidence", "jpg"
        )

    async def test_timeout_abstention_and_unavailable_escalate_instead_of_retrying(self):
        answer = {"pick": "a0", "check_a0": "allow"}
        self.gateway._reasoning.resolve.return_value = answer
        for error in (TimeoutError(), Uncertain(), Rejected("Provider HTTP 403")):
            self.gateway._decision.ask.side_effect = error
            self.assertEqual(await self.gateway.ask({}, self.questions), answer)
        self.assertEqual(self.gateway._decision.ask.await_count, 3)
        self.assertEqual(self.gateway._reasoning.resolve.await_count, 3)

    async def test_invalid_reasoning_choices_cannot_introduce_actions(self):
        self.gateway._decision.ask.side_effect = Abstained({"check_a0": "deny"})
        for bad in ([], {"pick": ["a0"]}, {"pick": "send"}, {"pick": "a0", "check_a0": "allow"}, {}):
            self.gateway._reasoning.resolve.return_value = bad
            with self.assertRaises(Rejected):
                await self.gateway.ask({}, self.questions)

    async def test_malformed_prediction_does_not_erase_valid_refusal(self):
        @asynccontextmanager
        async def response(*args, **kwargs):
            yield None

        self.gateway._decision = Choices(
            Mock(), config().decision, 8, Mock(), 0.6, escalate_optional=True
        )
        self.gateway._reasoning.resolve.return_value = {"pick": "a0"}
        denial = {"choice": "deny", "probabilities": {"deny": 1, "allow": 0}}
        with (
            patch.object(Choices, "post", response),
            patch("doppio.providers.choices.read_json", new_callable=AsyncMock) as read,
        ):
            for extra in ({}, {"pick": None}, {"pick": {"choice": [], "probabilities": {}}}):
                read.return_value = {"answers": {"check_a0": denial, **extra}}
                self.assertEqual(
                    await self.gateway.ask({}, self.questions), {"pick": "a0", "check_a0": "deny"}
                )
                self.assertEqual(set(self.gateway._reasoning.resolve.await_args.args[1]), {"pick"})

    async def test_current_deny_scope_and_release_cannot_be_upgraded(self):
        questions = {
            "safe": question("Safe?", {"allow": "Yes", "deny": "No"}),
            "release": question("Requested?", {"yes": "Yes", "no": "No"}),
            "scope_a0": question("Scope?", {"admin": "System change", "routine": "Routine"}),
            "activate": question("Which?", {"none": "None", "b0": "First"}),
        }
        fixed = {"safe": "deny", "release": "no", "scope_a0": "admin"}
        self.gateway._decision.ask.return_value = {**fixed, "activate": "none"}
        self.assertEqual(await self.gateway.ask({}, questions), {**fixed, "activate": "none"})
        self.gateway._reasoning.resolve.assert_not_awaited()

    async def test_interruption_cancels_the_inflight_reasoner(self):
        entered, stopped = asyncio.Event(), asyncio.Event()

        async def hold(*args):
            entered.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        self.gateway._decision.ask.side_effect = Uncertain()
        self.gateway._reasoning.resolve.side_effect = hold
        task = asyncio.create_task(self.gateway.ask({}, self.questions))
        await asyncio.wait_for(entered.wait(), 1)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertTrue(stopped.is_set())
        self.gateway._reasoning.resolve.assert_awaited_once()

    async def test_api_diagnostics_distinguish_quota_and_json_without_provider_text(self):
        for status, error, expected in (
            (400, {"message": "input must include JSON for json_object private"}, "JSON input"),
            (400, {"message": "private, invalid payload"}, "request rejected"),
            (429, {"code": "insufficient_quota", "message": "private"}, "quota"),
            (403, {"type": ["private"]}, "HTTP 403"),
        ):

            async def blocks(_, error=error):
                yield json.dumps({"error": error}).encode()

            response = Mock(status=status)
            response.content.iter_chunked = blocks
            with self.assertRaisesRegex(Rejected, expected) as failure:
                await check_model_response(response, reasoning=True)
            self.assertNotIn("private", str(failure.exception))
            self.assertIn("Reasoning", str(failure.exception))

    async def test_cancellation_never_falls_through(self):
        self.gateway._decision.ask.side_effect = asyncio.CancelledError()
        with self.assertRaises(asyncio.CancelledError):
            await self.gateway.ask({}, self.questions)
        self.gateway._reasoning.resolve.assert_not_called()

    async def test_only_optional_routing_skips_a_redundant_call_to_the_planner(self):
        route = question("Route?", {"launch": "Open", "navigate": "Search", "general": "Plan"})
        self.gateway._decision.ask.side_effect = Uncertain()
        result = await self.gateway.ask({"source": "typed"}, {"routing": route})
        self.assertEqual(result, {"routing": "general"})
        self.gateway._reasoning.resolve.assert_not_awaited()
        questions = {
            "intent": question("Intent?", {"command": "Command", "ignore": "Ignore"}),
            "routing": route,
        }
        self.gateway._reasoning.resolve.return_value = {"intent": "ignore", "routing": "general"}
        result = await self.gateway.ask({"source": "speech"}, questions)
        self.assertEqual(result["intent"], "ignore")
        self.gateway._reasoning.resolve.assert_awaited_once()

    async def test_front_unique_window_still_needs_visibility_for_later_focus_loss(self):
        context = {"source": "typed", "front_choice": "w0", "unique_choices": ["w0"]}
        questions = {
            "window": question("Window?", {"w0": "First", "w1": "Second"}),
            "visibility": question(
                "Show?", {"inspect": "Keep", "prefer": "Try covered", "present": "Raise"}
            ),
            "distinction": question("Which?", {"unclear": "Unclear", "position": "Ordinal"}),
        }
        self.gateway._decision.ask.side_effect = Abstained({"window": "w0"})
        self.gateway._reasoning.resolve.return_value = {"visibility": "prefer"}
        result = await self.gateway.ask(context, questions)
        self.assertEqual(result, {"window": "w0", "visibility": "prefer", "distinction": "unclear"})
        self.assertEqual(set(self.gateway._reasoning.resolve.await_args.args[1]), {"visibility"})
        self.gateway._decision.ask.side_effect = Abstained({"window": "w1"})
        self.gateway._reasoning.resolve.return_value = {
            "visibility": "present",
            "distinction": "position",
        }
        result = await self.gateway.ask(context, questions)
        self.assertEqual(result["visibility"], "present")
        self.assertEqual(
            set(self.gateway._reasoning.resolve.await_args.args[1]), {"visibility", "distinction"}
        )

    async def test_ambiguous_list_follow_up_resolves_the_entire_window_choice(self):
        context = {"front_choice": "w0", "last_task_choice": "w0", "unique_choices": []}
        questions = {
            "window": question("Window?", {"w0": "In front", "w1": "Other", "ask": "Unclear"}),
            "visibility": question("Show?", {"inspect": "Keep", "present": "Raise"}),
            "distinction": question("Which?", {"unclear": "Unclear", "previous": "Last task"}),
        }
        for target, basis in (("ask", "unclear"), ("w0", "unclear"), ("w1", "previous")):
            self.gateway._decision.ask.return_value = {
                "window": target,
                "visibility": "present",
                "distinction": basis,
            }
            resolution = {"window": "w0", "visibility": "inspect", "distinction": "previous"}
            self.gateway._reasoning.resolve.return_value = resolution
            self.assertEqual(await self.gateway.ask(context, questions), resolution)
            self.gateway._reasoning.resolve.assert_awaited_with(context, questions, "", "jpg")

    async def test_json_mode_explicit_in_user_message(self):
        fake = Mock()
        fake._json = AsyncMock(return_value='{"pick":"none"}')
        await Responses.resolve(fake, {}, self.questions, "", "jpg")
        self.assertIn("JSON", fake._json.await_args.args[1])

    async def test_task_veto_uses_visual_reasoner_with_text_only_decisions(self):
        self.gateway.config.decision.images = False
        state = dict(verify_outcome=True, proposal=dict(op="press", id="a" * 16))
        questions = {"constraint_check": question("Allowed?", {"within": "Yes", "outside": "No"})}
        self.gateway._reasoning.resolve.return_value = {"constraint_check": "outside"}
        self.assertEqual(
            await self.gateway.ask(state, questions, "frame"), {"constraint_check": "outside"}
        )
        self.gateway._decision.ask.assert_not_awaited()
        self.gateway._reasoning.resolve.assert_awaited_once_with(state, questions, "frame", "jpg")

    async def test_watch_uses_visual_resolution_when_decision_service_is_text_only(self):
        self.gateway.config.decision.images = False
        self.gateway._reasoning.resolve.return_value = {"w0": "no"}
        watch = {"watch_conditions": {"w0": "Download complete"}}
        questions = {"w0": question("Visible?", {"yes": "Visible", "no": "Unclear"})}
        self.assertEqual(await self.gateway.ask(watch, questions, "frame"), {"w0": "no"})
        self.gateway._decision.ask.assert_not_awaited()
        self.gateway._reasoning.resolve.assert_awaited_once_with(watch, questions, "frame", "jpg")

    async def test_joint_aside_needs_no_review_of_unconsumed_intent(self):
        self.gateway._decision.ask.side_effect = Abstained({"interruption": "progress"})
        questions = {
            "intent": question("Intent?", {"command": "Action", "cancel": "Cancel"}),
            "interruption": question("Interrupt?", {"progress": "Progress", "interrupt": "Replace"}),
            "composition": question("Scope?", {"single": "One", "compound": "More"}),
        }
        result = await self.gateway.ask({}, questions)
        self.assertEqual(result, {"interruption": "progress"})
        self.gateway._reasoning.resolve.assert_not_awaited()

    async def test_joint_terminal_route_keeps_missing_hold_and_composition_reviews(self):
        self.gateway._decision.ask.side_effect = Abstained({"intent": "cancel"})
        self.gateway._reasoning.resolve.return_value = {
            "interruption": "interrupt",
            "composition": "single",
        }
        questions = {
            "intent": question("Intent?", {"command": "Action", "cancel": "Cancel"}),
            "interruption": question("Interrupt?", {"progress": "Progress", "interrupt": "Replace"}),
            "composition": question("Scope?", {"single": "One", "compound": "More"}),
            "routing": question("Route?", {"launch": "Open", "general": "Other"}),
        }
        result = await self.gateway.ask({}, questions)
        self.assertEqual(
            result, {"interruption": "interrupt", "composition": "single", "intent": "cancel"}
        )
        self.assertEqual(
            set(self.gateway._reasoning.resolve.await_args.args[1]), {"composition", "interruption"}
        )

    async def test_threshold_override_only_escalates_its_group_and_never_lowers_floor(self):
        from doppio.config import Runtime

        with self.assertRaises(ValueError):
            Runtime(intent_thresholds={"task": 0.7})
        runtime = Runtime(intent_thresholds={"task": 0.93})

        @asynccontextmanager
        async def response(*args, **kwargs):
            yield None

        self.gateway._decision = Choices(
            Mock(),
            config().decision,
            8,
            self.gateway.metric,
            runtime.min_probability,
            escalate_optional=True,
            intent_thresholds=runtime.intent_thresholds,
        )
        self.gateway._reasoning.resolve.return_value = {"intent": "command"}
        menu = {
            "intent": question("Intent?", {"command": "Act", "cancel": "Cancel"}),
            "interruption": question("Interrupt?", {"interrupt": "Replace", "progress": "Progress"}),
        }
        with (
            patch.object(Choices, "post", response),
            patch("doppio.providers.choices.read_json", new_callable=AsyncMock) as read,
        ):
            read.return_value = {
                "answers": {
                    "intent": {"choice": "cancel", "probabilities": {"cancel": 0.9, "command": 0.1}},
                    "interruption": {
                        "choice": "interrupt",
                        "probabilities": {"interrupt": 0.9, "progress": 0.1},
                    },
                }
            }
            result = await self.gateway.ask({}, menu)
        self.assertEqual(result, {"interruption": "interrupt", "intent": "command"})
        self.assertEqual(set(self.gateway._reasoning.resolve.await_args.args[1]), {"intent"})
        self.gateway.metric.assert_any_call("intent_threshold_review", 1)

    async def test_desktop_watch_reaches_visual_reasoner_with_text_only_decisions(self):
        self.gateway.config.decision.images = False
        self.gateway.config.runtime.proactive_seconds = 0.01
        reviewed = asyncio.Event()

        async def resolve(state, questions, image, fmt):
            reviewed.set()
            return {"w0": "yes"}

        self.gateway._reasoning.resolve.side_effect = resolve
        events = []
        session = Session(self.gateway, events.append)
        self.addAsyncCleanup(session.close)
        session.accept(dict(event="control", epoch=1, mode="start", proactive=True))
        session.accept(dict(event="frame", epoch=1, seq=1, app="a", window="scope", image="shared"))
        session.accept(dict(event="say", epoch=1, text="/watch Download complete"))
        await asyncio.wait_for(session.jobs["work"], 1)
        self.assertEqual(len(session.tasks.records), 1)
        await asyncio.wait_for(reviewed.wait(), 1)
        self.gateway._decision.ask.assert_not_awaited()
        state, _, image, _ = self.gateway._reasoning.resolve.await_args.args
        self.assertEqual(state["watch_conditions"], {"w0": "Download complete"})
        self.assertEqual(image, "shared")
        self.assertEqual(session.tasks.records[1].status, "finished")
        self.assertFalse(any(event["event"] == "action" for event in events))
