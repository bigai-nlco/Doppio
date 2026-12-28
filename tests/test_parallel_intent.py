"""Offline controller contracts. No live endpoints or desktop writer."""

import asyncio
import base64
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from benchmark.agent import GuestModels, GuestSession, control_effort, guest_state, routine_input
from benchmark.click_review import scene
from benchmark.field_workflow import surface
from doppio.core.shortcuts import DirectChoices
from doppio.domain.actions import Plan
from doppio.domain.decisions import InvalidPlan, NeedsEvidence, Rejected, question
from doppio.providers.choices import Abstained
from doppio.providers.desktop import DesktopModels
from doppio.providers.prompts import instructions
from doppio.providers.responses import Responses
from doppio.runtime import Session
from tests.test_backend import config, plan
from tests.test_editing import document

BUTTON = {"id": "a" * 16, "role": "AXButton", "label": "Next"}
STEP = {"source": "typed", "current_request": "Move to the next page.", "continuous": True}


class ProposalChecks(unittest.IsolatedAsyncioTestCase):
    def test_single_key_guidance_only_applies_to_interactive_mac_input(self):
        active = STEP | {"available_ops": ["key", "done"]}
        hint = "one navigation or zoom shortcut"
        for source in ("typed", "speech"):
            prompt = instructions("mac", active | {"source": source})
            self.assertIn(hint, prompt)
            self.assertIn("Keep more=true for any further requested steps", prompt)
        for mode, state in (
            ("guide", active),
            ("ui", active),
            ("mac", active | {"source": "proactive"}),
            ("mac", active | {"continuous": False}),
            ("mac", active | {"available_ops": ["done"]}),
        ):
            self.assertNotIn(hint, instructions(mode, state))

    def setUp(self):
        self.models = DesktopModels(config(), Mock())
        self.models._decision = AsyncMock()
        self.models._reasoning = AsyncMock()

    async def proposed(self, op="key", **fields):
        self.models._reasoning.reason.return_value = plan(op, **fields)
        return await self.models.reason(STEP)

    async def test_reasoned_click_verifies_one_target_and_effect_in_one_batch(self):
        proposal = await self.proposed("click", x=0.25, y=0.5)
        self.models._decision.ask.return_value = {"check_a0": "allow", "scope_a0": "routine"}
        image = scene()
        chosen = await self.models.select(proposal, STEP, image, "png")
        self.assertIs(proposal._routine, chosen)
        self.assertEqual((chosen.x, chosen.y), (0.25, 0.5))
        self.models._decision.ask.assert_awaited_once()
        state, questions, detail, fmt = self.models._decision.ask.await_args.args
        self.assertEqual(set(questions), {"check_a0", "scope_a0"})
        self.assertIn("image_layout", state)
        self.assertNotEqual(image, detail)
        self.assertEqual(fmt, "jpg")
        self.models._reasoning.resolve.assert_not_awaited()

    async def test_premiere_trim_requires_an_independent_current_instruction_check(self):
        state = STEP | {
            "app": "com.adobe.PremierePro.27",
            "available_ops": ["key"],
            "current_request": "Ripple trim the highlighted clip",
        }
        proposal = await self.proposed(key="delete", modifiers=["shift"])
        self.models._decision.ask.return_value = {
            "check_a0": "allow",
            "scope_a0": "routine",
            "trim": "no",
        }
        with self.assertRaises(NeedsEvidence):
            await self.models.select(proposal, state, "view")
        self.assertIsNone(proposal._routine)
        self.models._reasoning.resolve.assert_not_awaited()
        self.models._decision.ask.return_value["trim"] = "yes"
        chosen = await self.models.select(proposal, state, "view")
        self.assertEqual(chosen.key, "delete")
        self.assertIs(proposal._routine, chosen)
        self.models._decision.ask.return_value = {"check_a0": "allow", "scope_a0": "routine"}
        with self.assertRaises(NeedsEvidence):
            await self.models.select(proposal, state | {"background": True}, "view")
        await self.models.select(proposal, state | {"app": "com.google.Chrome"}, "view")
        self.assertIsNone(proposal._routine)

    async def test_jev_disagreement_requires_independent_decision_and_cannot_veto(self):
        proposal = await self.proposed(key="tab")
        self.models._decision.ask.return_value = {"check_a0": "deny", "scope_a0": "unverified"}
        for verdict in ("routine", "purchase", "admin", "unverified"):
            self.models._reasoning.resolve.return_value = {"check_a0": "allow", "scope_a0": verdict}
            if verdict == "unverified":
                with self.assertRaises(NeedsEvidence):
                    await self.models.select(proposal, STEP, "view")
            else:
                await self.models.select(proposal, STEP, "view")
            self.assertEqual(proposal._routine is not None, verdict == "routine")
            outstanding = self.models._reasoning.resolve.await_args.args[1]
            self.assertEqual(set(outstanding), {"check_a0", "scope_a0"})
            self.assertIn("unverified", outstanding["scope_a0"]["criteria"])
        self.models._reasoning.resolve.return_value = {"check_a0": "deny", "scope_a0": "routine"}
        with self.assertRaises(Rejected):
            await self.models.select(proposal, STEP, "view")
        self.assertIsNone(proposal._routine)

    async def test_review_failure_sends_nothing_and_only_resolves_disputed_fields(self):
        proposal = await self.proposed(key="tab")
        self.models._decision.ask.side_effect = Abstained({"check_a0": "allow"})
        self.models._reasoning.resolve.return_value = {"scope_a0": "routine", "extra": "yes"}
        with self.assertRaises(Rejected):
            await self.models.select(proposal, STEP, "view")
        self.assertEqual(set(self.models._reasoning.resolve.await_args.args[1]), {"scope_a0"})
        self.assertIsNone(proposal._routine)
        self.models.metric.assert_any_call("resolution_invalid", 1)

    async def test_send_requires_independent_live_release_and_no_second_user_prompt(self):
        proposal = await self.proposed("send")
        self.models._decision.ask.return_value = {"check_a0": "allow", "pick": "a0", "release": "no"}
        with self.assertRaises(Rejected):
            await self.models.select(proposal, STEP, "view")
        self.models._reasoning.resolve.assert_not_awaited()
        self.models._decision.ask.return_value["release"] = "yes"
        chosen = await self.models.select(proposal, STEP, "view")
        self.assertIs(proposal._routine, chosen)

    async def test_capture_needs_a_specific_current_request_and_cannot_upgrade_denial(self):
        proposal = await self.proposed(
            "round", left="A", right="B", capture_if="left", shutter={"x": 0.5, "y": 0.9}
        )
        self.models._decision.ask.return_value = {"pick": "a0", "check_a0": "allow", "capture": "no"}
        with self.assertRaises(Rejected):
            await self.models.select(proposal, STEP, "view")
        self.models._reasoning.resolve.assert_not_awaited()
        self.models._decision.ask.return_value["capture"] = "yes"
        chosen = await self.models.select(
            proposal,
            STEP | {"current_request": "Both players consent. Take one photo if A wins."},
            "view",
        )
        self.assertEqual(chosen.capture_if, "left")
        self.assertIsNone(proposal._approval)

    async def test_unselected_alternative_cannot_trigger_an_extra_call(self):
        proposal = await self.proposed(key="tab")
        proposal.alternatives.append(plan("key", key="down").alternatives[0])
        self.models._decision.ask.side_effect = Abstained(
            {"pick": "a1", "check_a1": "allow", "scope_a1": "routine"}
        )
        chosen = await self.models.select(proposal, STEP, "view")
        self.assertEqual(chosen.key, "down")
        self.assertIs(chosen, proposal._routine)
        self.models._reasoning.resolve.assert_not_awaited()

    async def test_disagreement_on_followup_preserves_the_planners_requested_work(self):
        proposal = await self.proposed("search", query="weather")
        proposal.more = True
        self.models._decision.ask.return_value = {
            "web_task": "yes",
            "matches": "yes",
            "safe": "allow",
            "inspect_results": "stop",
        }
        self.models._reasoning.resolve.return_value = {"inspect_results": "inspect"}
        await self.models.select(proposal, STEP)
        self.assertTrue(proposal.more)
        self.assertEqual(set(self.models._reasoning.resolve.await_args.args[1]), {"inspect_results"})

    async def test_silent_single_observation_only(self):
        proposal = await self.proposed("wait", ms=100)
        self.assertEqual((await self.models.select(proposal, STEP)).op, "wait")
        self.models._decision.ask.assert_not_awaited()
        self.assertIsNone(proposal._routine)
        self.assertNotIn("_reasoned", proposal.model_dump())
        with self.assertRaises(ValidationError):
            Plan.model_validate(proposal.model_dump() | {"_reasoned": True})
        self.models._decision.ask.return_value = {"pick": "a0", "check_a0": "allow"}
        proposal.say = "Still waiting"
        await self.models.select(proposal, STEP)
        self.models._decision.ask.assert_awaited_once()
        await self.models.select(plan("wait", ms=100), STEP)
        self.assertEqual(self.models._decision.ask.await_count, 2)

    async def test_repeated_waits_need_fresh_evidence(self):
        pause = await self.proposed("wait", ms=200)
        state = STEP | {"consecutive_waits": 2, "available_ops": ["wait", "ask"]}
        self.assertIn("visible evidence", instructions("mac", state))
        self.assertNotIn("Several observations", instructions("mac", STEP))
        self.models._decision.ask.return_value = {"pick": "a0", "check_a0": "allow"}
        self.assertEqual((await self.models.select(pause, state, "view")).op, "wait")
        evidence, questions, image, _ = self.models._decision.ask.await_args.args
        self.assertEqual((evidence["consecutive_waits"], image), (2, "view"))
        self.assertIn("none", questions["pick"]["criteria"])
        self.assertIsNone(pause._routine)

    async def test_optional_choices_cannot_trigger_reasoning_or_authorize_partial_result(self):
        questions = {
            "direct_scope": question("One?", {"single": "One", "other": "Other"}),
            "direct_target": question("Where?", {"d0": "App", "plan": "Plan"}),
        }
        self.models._decision.ask.side_effect = Abstained({"direct_target": "d0"})
        self.assertEqual(
            await self.models.ask({}, questions), {"direct_target": "d0", "direct_scope": "other"}
        )
        self.models._reasoning.resolve.assert_not_awaited()

    async def test_guest_matches_app_defaults_and_preserves_guest_restrictions(self):
        self.assertEqual(control_effort("low"), "low")
        self.assertEqual(control_effort("default"), "none")
        guest = GuestModels(config(), Mock())
        client = GuestSession(guest, "balanced")
        self.addAsyncCleanup(client.close)
        guest._decision = AsyncMock()
        guest._reasoning = AsyncMock()
        guest._reasoning.reason.return_value = plan("key", key="tab")
        guest._decision.ask.return_value = {
            "goal": "sequence",
            "check_a0": "allow",
            "scope_a0": "routine",
        }
        result = await asyncio.wait_for(client.predict("Next field", scene(), None), 2)
        self.assertEqual(len(result["actions"]), 1)
        self.assertEqual(client.session.settings.pace, 0.07)
        self.assertEqual(client.session.settings.effort, "none")
        target, goal = guest._decision.ask.await_args_list
        self.assertIn("Do not send", target.args[1]["check_a0"]["instructions"])
        self.assertEqual(set(goal.args[1]), {"goal"})
        self.assertFalse(goal.args[2])

    async def test_new_evidence_replaces_the_entire_unexecuted_proposal(self):
        guest = GuestModels(config(), Mock())
        client = GuestSession(guest, "balanced")
        self.addAsyncCleanup(client.close)
        guest._reasoning = AsyncMock()
        guest._decision = AsyncMock()
        guest._reasoning.reason.side_effect = [plan("key", key="tab"), plan("key", key="down")]
        guest._decision.ask.side_effect = [
            {"check_a0": "allow", "scope_a0": "unverified"},
            {"goal": "sequence"},
            {"check_a0": "allow", "scope_a0": "routine"},
            {"goal": "sequence"},
        ]
        guest._reasoning.resolve.return_value = {"scope_a0": "unverified"}
        first = await asyncio.wait_for(client.predict("Navigate", scene(), None), 2)
        self.assertEqual(first["actions"], ["WAIT"])
        self.assertIsNone(client.pending)
        self.assertFalse(client.session.history)
        new_view = base64.b64encode(surface(["Back"])[0]).decode()
        second = await asyncio.wait_for(client.predict("Navigate", new_view, None), 2)
        self.assertEqual(len(second["actions"]), 1)
        self.assertIn("'down'", second["actions"][0])
        self.assertNotIn("'tab'", second["actions"][0])
        self.assertTrue(guest._reasoning.reason.await_args.args[0]["reinspected"])
        calls = guest._decision.ask.await_args_list
        self.assertEqual(sum("scope_a0" in c.args[1] for c in calls), 2)
        self.assertEqual(sum(set(c.args[1]) == {"goal"} for c in calls), 2)
        self.assertEqual(len(calls), 4)

    async def test_guest_silent_finish_requires_the_real_post_input_decision(self):
        metric = Mock()
        guest = GuestModels(config(), metric)
        client = GuestSession(guest, "balanced")
        self.addAsyncCleanup(client.close)
        guest._reasoning = AsyncMock()
        guest._decision = AsyncMock()
        move = plan("key", key="down")
        move.more = True
        guest._reasoning.reason.side_effect = [move, plan("done")]
        guest._decision.ask.return_value = {
            "goal": "sequence",
            "check_a0": "allow",
            "scope_a0": "routine",
        }
        first = await asyncio.wait_for(client.predict("Move down", document("A"), None), 2)
        self.assertIn("'down'", first["actions"][0])
        self.assertFalse(guest.finished)
        result = await asyncio.wait_for(
            client.predict("Move down", document("B"), None, confirmed=True), 2
        )
        self.assertEqual(result["actions"], ["DONE"])
        self.assertEqual(guest._reasoning.reason.await_count, 2)
        target, goal = guest._decision.ask.await_args_list
        self.assertIn("check_a0", target.args[1])
        self.assertEqual(set(goal.args[1]), {"goal"})
        metric.assert_any_call("silent_finish", 1)

    async def test_long_turn_exposes_its_actual_limit_without_adding_calls_or_completion(self):
        metric = Mock()
        guest = GuestModels(config(), metric)
        guest.config.runtime.max_steps = 8
        client = GuestSession(guest, "balanced")
        self.addAsyncCleanup(client.close)
        guest._reasoning = AsyncMock()
        guest._decision = AsyncMock()
        wait = plan("wait", ms=40)
        wait.more = True
        guest._reasoning.reason.return_value = wait
        frame = document("Loading")
        for _ in range(8):
            event = await asyncio.wait_for(client.predict("Watch for a change", frame, None), 2)
            self.assertEqual(event["actions"], ["WAIT"])
        last = await asyncio.wait_for(client.predict("Watch for a change", frame, None), 2)
        self.assertEqual(last["actions"], ["FAIL"])
        metric.assert_any_call("turn_step_limit", 1)
        states = [call.args[0] for call in guest._reasoning.reason.await_args_list]
        self.assertEqual([s.get("turn_steps_left") for s in states], [None] * 6 + [2, 1])
        for mode in ("mac", "ui"):
            self.assertNotIn("turn_steps_left", instructions(mode, states[0]))
            self.assertIn("turn_steps_left", instructions(mode, states[-1]))
        guest._decision.ask.assert_not_awaited()

    async def test_guest_distinguishes_verified_text_from_an_unfinished_edit(self):
        for verdict, expected in (("visible", "DONE"), ("unknown", "FAIL")):
            guest = GuestModels(config())
            guest.config.decision.images = True
            client = GuestSession(guest, "balanced")
            self.addAsyncCleanup(client.close)
            guest._reasoning = AsyncMock()
            guest._decision = AsyncMock()
            edit = plan("type", text="Orbit")
            edit.more = True
            guest._reasoning.reason.side_effect = [edit, plan("fail")]
            guest._decision.ask.side_effect = [
                {"check_a0": "allow", "scope_a0": "routine"},
                {"scope": "only", "readback": verdict},
                {"pick": "a0", "check_a0": "allow"},
            ]
            await asyncio.wait_for(client.predict("Type Orbit", document(""), None), 2)
            self.assertFalse(guest.finished)
            result = await asyncio.wait_for(
                client.predict("Type Orbit", document("Orbit"), None, confirmed=True), 2
            )
            self.assertEqual(result["actions"], [expected])
            self.assertEqual(guest._reasoning.reason.await_count, 1 if verdict == "visible" else 2)

    async def test_completed_invalid_output_is_classified_without_echoing_it(self):
        provider = Mock()
        provider._json = AsyncMock(return_value='{"alternatives":[{"op":"private-invalid"}]}')
        with self.assertRaises(InvalidPlan) as invalid:
            await Responses.reason(provider, STEP)
        self.assertNotIn("private-invalid", str(invalid.exception))
        provider.metric.assert_called_once_with("invalid_plan", 1)

    async def test_guest_scroll_needs_explicit_capability_and_independent_scope(self):
        proposal = await self.proposed("scroll", x=0.6, y=0.3, lines=-5)
        state = STEP | {"available_ops": ["scroll"]}
        self.models._decision.ask.return_value = {"pick": "a0", "check_a0": "allow"}
        await self.models.select(proposal, state, "view")
        self.assertIsNone(proposal._routine)
        self.models._decision.ask.return_value = {"check_a0": "allow", "scope_a0": "routine"}
        guest = guest_state(state, None)
        self.assertEqual(guest["routine_scroll_limit"], 12)
        await self.models.select(proposal, guest, "view")
        self.assertIs(proposal._routine, proposal.alternatives[0])
        target = Mock(window="guest", seq=1, foreground=True)
        event = dict(
            event="action", routine=True, window="guest", seq=1, action=proposal._routine.model_dump()
        )
        self.assertEqual(routine_input(event, target).lines, -5)
        for lines in (0, -13, 13):
            with self.assertRaises(Rejected):
                routine_input(event | {"action": event["action"] | {"lines": lines}}, target)


class BatchedIntent(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.reason.return_value = plan("done")
        self.models.select.side_effect = lambda p, *_: p.alternatives[0]
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, continuous=True, apps=["preview", "photobooth"])
        self.send("frame", app="example", window="w", seq=1, image="pixels")
        self.send("controls", window="w", seq=1, items=[BUTTON])

    def send(self, event, **fields):
        self.session.accept({"event": event, "epoch": 1, **fields})

    async def output(self):
        for _ in range(8):
            await asyncio.sleep(0)
        return [e for e in self.events if e["event"] == "action"]

    async def test_single_intent_batch_launches_only_installed_destination(self):
        self.models.ask.return_value = dict(
            intent="command", routing="general", direct_target="d0", direct_scope="single"
        )
        self.send("say", text="Open Preview")
        (action,) = await self.output()
        self.assertEqual(action["action"], {"op": "open", "target": "preview"})
        self.assertTrue(action["routine"])
        self.models.ask.assert_awaited_once()
        self.models.reason.assert_not_awaited()
        _, questions = self.models.ask.await_args.args
        self.assertNotIn("photobooth", questions["direct_target"]["criteria"].values())
        self.assertTrue({"routing", "direct_scope", "direct_target"} <= questions.keys())
        task = self.session.tasks.current
        self.send("receipt", id=action["id"], result="ok", posted_at_ns=100)
        await self.output()
        self.assertIsNone(task.completion)
        self.send(
            "frame", app="com.apple.Preview", window="document", seq=2, image="new", captured_at_ns=200
        )
        await self.output()
        self.assertEqual(task.target, ("com.apple.Preview", "document", None))
        self.assertEqual(task.status, "finished")

    async def test_one_button_press_and_no_label_tree_in_request(self):
        self.models.ask.return_value = dict(
            intent="command",
            routing="general",
            direct_target="button",
            direct_scope="single",
            button_goal="gesture",
        )
        self.send("say", text="Press Next")
        (action,) = await self.output()
        self.assertTrue(action["routine"])
        self.assertEqual(action["action"], {"op": "press", "id": BUTTON["id"]})
        self.models.ask.assert_awaited_once()
        self.models.reason.assert_not_awaited()
        self.assertNotIn(BUTTON["id"], str(self.models.ask.await_args))

    async def test_guide_route_overrules_a_conflicting_button_shortcut(self):
        self.models.ask.return_value = dict(
            intent="command",
            routing="guide",
            direct_target="button",
            direct_scope="single",
            button_goal="gesture",
        )
        self.models.reason.return_value = plan("click", x=0.5, y=0.5)
        self.session.submit("Montre-moi le bouton Next", "speech")
        self.assertFalse(await self.output())
        self.models.ask.assert_awaited_once()
        self.assertIn("direct_target", self.models.ask.await_args.args[1])
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()

    async def test_annotation_excludes_shortcuts_without_revoking_the_next_command(self):
        self.models.ask.side_effect = [
            {"intent": "command"},
            dict(
                intent="command",
                routing="general",
                direct_target="button",
                direct_scope="single",
                button_goal="gesture",
            ),
        ]
        self.models.reason.return_value = plan(
            "overlay", marks=[dict(id="cue", shape="ring", x=0.3, y=0.4)]
        )
        self.send("say", text="Circle the Next button")
        self.assertFalse(await self.output())
        self.models.ask.assert_awaited_once()
        self.assertEqual(set(self.models.ask.await_args.args[1]), {"intent"})
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.assertTrue(any(e["event"] == "overlay" for e in self.events))
        self.send("takeover", serial=1)
        self.send("frame", app="example", window="w", seq=2, image="new pixels")
        self.send("controls", window="w", seq=2, items=[BUTTON])
        self.send("say", text="Press Next")
        (event,) = await self.output()
        self.assertEqual(event["action"], {"op": "press", "id": BUTTON["id"]})
        self.assertEqual(self.models.ask.await_count, 2)
        self.assertIn("direct_target", self.models.ask.await_args.args[1])
        self.models.reason.assert_awaited_once()

    async def test_spoken_preview_only_dispatches_once_after_matching_commit(self):
        self.models.ask.return_value = dict(
            intent="command",
            routing="general",
            direct_target="button",
            direct_scope="single",
            button_goal="gesture",
        )
        self.session.intents.prepare("Press Next")
        await asyncio.wait_for(self.session.jobs["intent"], 1)
        self.assertFalse(await self.output())
        self.session.submit("Press Next", "speech")
        (event,) = await self.output()
        self.assertEqual(event["action"], {"op": "press", "id": BUTTON["id"]})
        self.assertTrue(event["routine"])
        self.models.ask.assert_awaited_once()
        self.models.reason.assert_not_awaited()

    async def test_revised_speech_cannot_reuse_a_ready_button_press(self):
        self.models.ask.side_effect = [
            dict(
                intent="command",
                routing="general",
                direct_target="button",
                direct_scope="single",
                button_goal="gesture",
            ),
            dict(intent="command", routing="launch", direct_target="d0", direct_scope="single"),
        ]
        self.session.intents.prepare("Press Next")
        await asyncio.wait_for(self.session.jobs["intent"], 1)
        self.assertFalse(await self.output())
        self.session.submit("Open Preview", "speech")
        (event,) = await self.output()
        self.assertEqual(event["action"], {"op": "open", "target": "preview"})
        self.assertEqual(self.models.ask.await_count, 2)
        self.models.reason.assert_not_awaited()

    async def test_unresolved_launch_goes_to_planner_once_without_pixels(self):
        self.models.ask.return_value = dict(
            intent="command", routing="launch", direct_target="plan", direct_scope="other"
        )
        self.models.reason.return_value = Plan(alternatives=[{"op": "ask"}], say="Which app?")
        self.send("say", text="Open the app")
        self.assertFalse(await self.output())
        self.models.ask.assert_awaited_once()
        self.models.reason.assert_awaited_once()
        state, image = self.models.reason.await_args.args
        self.assertEqual((state["available_ops"], image), (["ask", "open"], ""))

    async def test_stale_control_can_only_trigger_fresh_planning(self):
        async def change(*_):
            self.send("frame", app="example", window="w", seq=2, image="other")
            return dict(
                intent="command",
                routing="general",
                direct_target="button",
                direct_scope="single",
                button_goal="gesture",
            )

        self.models.ask.side_effect = change
        self.send("say", text="Press Next")
        self.assertFalse(await self.output())
        self.models.reason.assert_awaited_once()
        self.assertEqual(self.models.reason.await_args.args[1], "other")

    async def test_bounded_format_correction_still_requires_selection(self):
        self.models.ask.return_value = dict(intent="command", routing="general")
        self.models.reason.side_effect = [InvalidPlan(), plan("key", key="tab")]
        self.send("say", text="Focus the next field")
        self.assertEqual(len(await self.output()), 1)
        self.assertEqual(self.models.reason.await_count, 2)
        self.assertTrue(self.models.reason.await_args.args[0]["correct_plan_format"])
        self.assertEqual(self.models.reason.await_args.kwargs["effort"], "none")
        self.models.select.assert_awaited_once()

    async def test_second_bad_plan_and_provider_refusal_are_terminal(self):
        self.models.ask.return_value = dict(intent="command", routing="general")
        self.models.reason.side_effect = [InvalidPlan(), InvalidPlan(), Rejected()]
        self.send("say", text="Focus the next field")
        self.assertFalse(await self.output())
        self.assertEqual(self.models.reason.await_count, 2)
        self.send("say", text="Focus the next field")
        self.assertFalse(await self.output())
        self.assertEqual(self.models.reason.await_count, 3)
        self.models.select.assert_not_awaited()

    async def test_takeover_cancels_pending_batch_without_dispatch(self):
        ready = asyncio.Event()

        async def wait(*_):
            ready.set()
            await asyncio.Event().wait()

        self.models.ask.side_effect = wait
        self.send("say", text="Press Next")
        await asyncio.wait_for(ready.wait(), 1)
        self.send("takeover", serial=1)
        self.assertFalse(await self.output())
        self.models.reason.assert_not_awaited()

    def test_ambiguity_dictation_and_guidance_do_not_create_button_candidates(self):
        snapshot = self.session.frame
        apps = self.session.settings.applications
        controls = [BUTTON, BUTTON | {"id": "b" * 16}]
        self.assertIsNone(DirectChoices.snapshot("Press Next", snapshot, apps, controls).button)
        for request in ('Type "Next" here', "How do I press Next?", "What is Next?"):
            self.assertIsNone(DirectChoices.snapshot(request, snapshot, apps, [BUTTON]))
