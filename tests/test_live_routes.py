"""Route semantics, privacy and window binding with synthetic, non-executable observations."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock, patch

from doppio.core.live.intent import classify
from doppio.core.live.windows import WindowRoute
from doppio.domain.actions import Plan
from doppio.domain.decisions import Rejected
from doppio.domain.events import WindowEntry
from doppio.providers.choices import Abstained
from doppio.providers.live import LiveModels as DesktopModels
from doppio.providers.live_responses import Responses
from doppio.runtime import LiveSession as Session
from tests.test_backend import config, plan
from tests.test_window_routing import A, B, frame

LAYOUT = (
    WindowEntry(key=A, name="Studio", front=True, focused=True, relations=["right", "rightmost"]),
    WindowEntry(key=B, name="Studio", front=False, relations=["left", "leftmost"]),
)


class LiveRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.reason.return_value = plan()
        self.models.select.side_effect = lambda p, *_: p.alternatives[0]
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.session.accept(
            dict(event="control", epoch=1, mode="start", control=True, continuous=True, apps=["preview"])
        )
        self.session.accept(frame(windows=LAYOUT))

    def sent(self, kind):
        return [e for e in self.events if e["event"] == kind]

    async def drain(self):
        for _ in range(12):
            await asyncio.sleep(0)

    async def test_single_short_decision_and_no_desktop_resolution(self):
        for intent in ("inspect", "chat", "ignore", "cancel", "stop", "left"):
            client = DesktopModels(config(), Mock())
            client._decision = AsyncMock()
            client._reasoning = AsyncMock()
            client._decision.ask.side_effect = Abstained({"intent": intent})
            route = WindowRoute.snapshot(self.session.frame, LAYOUT, None)
            self.assertEqual(
                await classify(client, "短句", "speech", "", False, [], continuous=True, windows=route),
                intent,
            )
            client._decision.ask.assert_awaited_once()
            client._reasoning.resolve.assert_not_awaited()
            self.assertFalse(route.choice)

    async def test_committed_single_action_uses_no_reasoner_when_optional_votes_are_missing(self):
        from doppio.core.live.shortcuts import DirectChoices

        client = DesktopModels(config(), Mock())
        client._decision = AsyncMock()
        client._reasoning = AsyncMock()
        route = WindowRoute.snapshot(self.session.frame, LAYOUT, None)
        text = "Activate Preview"
        direct = DirectChoices(self.session.frame, {"d0": "preview"}, None)
        client._decision.ask.side_effect = Abstained(
            {
                "intent": "command",
                "routing": "launch",
                "direct_target": "d0",
                "direct_scope": "single",
                "distinction": "unclear",
            }
        )
        intent = await classify(
            client, text, "speech", "", False, [], continuous=True, windows=route, direct=direct
        )
        self.assertEqual((intent, route.choice, direct.action.target), ("launch", "none", "preview"))
        client._decision.ask.assert_awaited_once()
        self.assertFalse(client._reasoning.mock_calls)

    async def test_foreground_reference_needs_no_second_vote_for_ordinal(self):
        client = DesktopModels(config(), Mock())
        client._decision = AsyncMock()
        client._reasoning = AsyncMock()
        route = WindowRoute.snapshot(self.session.frame, LAYOUT, None)
        client._decision.ask.side_effect = Abstained({"intent": "command", "window": "current"})
        intent = await classify(
            client, "Modify this workspace", "speech", "", False, [], continuous=True, windows=route
        )
        self.assertEqual((intent, route.choice, route.distinction), ("command", "w0", "front"))
        client._decision.ask.assert_awaited_once()
        self.assertFalse(client._reasoning.mock_calls)

    async def test_read_only_is_bound_to_shared_pixels_and_has_no_plan(self):
        self.models.ask.side_effect = [
            {"intent": "inspect", "window": "w1", "visibility": "present"},
            {"useful": "yes", "safe": "allow"},
        ]
        self.models.inspect.return_value = "A visible document."
        self.session.submit("Describe the visible work.", "speech")
        await self.drain()
        state, image = self.models.inspect.await_args.args
        self.assertEqual(image, "image-1")
        self.assertNotIn("available_ops", state)
        self.assertEqual(self.models.ask.await_args.args[2], image)
        self.assertTrue(self.sent("reply"))
        self.assertFalse(self.session.state.chat)
        for kind in ("action", "target_window", "question"):
            self.assertFalse(self.sent(kind))
        self.models.reason.assert_not_awaited()
        self.models.select.assert_not_awaited()

    async def test_read_only_target_switch_never_presents_or_runs_action(self):
        self.models.ask.side_effect = [
            dict(intent="inspect_target", window="app0", visibility="present", distinction="left"),
            {"spatial_scope": "window"},
            {"useful": "yes", "safe": "allow"},
        ]
        self.models.inspect.return_value = "This view is in the background."
        self.session.submit("Read the left window in Studio.", "speech")
        await self.drain()
        (req,) = self.sent("target_window")
        self.assertFalse(req["present"])
        self.assertEqual(req["key"], B)
        self.session.accept(dict(event="receipt", epoch=1, id=req["id"], result="ok"))
        self.session.accept(frame(2, B, foreground=False, windows=LAYOUT))
        await self.drain()
        state, image = self.models.inspect.await_args.args
        self.assertEqual((state["inspection"], image), ("background", "image-2"))
        self.assertTrue(self.sent("reply"))
        self.models.reason.assert_not_awaited()
        self.assertFalse(self.sent("action"))

    async def test_stale_read_only_result_does_not_escape(self):
        async def generate(*args, **kwargs):
            self.session.accept(frame(2, windows=LAYOUT))
            return "Obsolete answer."

        self.models.inspect.side_effect = generate
        self.models.ask.side_effect = [{"intent": "inspect"}, {"clarify": "yes", "safe": "allow"}]
        self.models.clarify.return_value = "Which view should I use?"
        self.session.submit("What is visible?", "speech")
        await self.drain()
        self.assertEqual([e["text"] for e in self.sent("reply")], ["Which view should I use?"])
        self.models.reason.assert_not_awaited()
        self.assertFalse(self.sent("action"))

    async def test_required_window_facts_never_leave_host(self):
        route = WindowRoute.snapshot(self.session.frame, LAYOUT, None)
        questions = {}
        route.include(questions)
        for value in (A, B, "image-1", "relations", "focused"):
            self.assertNotIn(value, str((questions, route.routing_context())))
        for k, expected in (("left", "w1"), ("rightmost", "w0"), ("below", "ask")):
            route = WindowRoute.snapshot(self.session.frame, LAYOUT, None)
            route.choose({"window": "app0", "distinction": k}, "command")
            self.assertEqual(route.choice, expected)
            self.assertTrue(route.constrained)

    async def test_onset_layout_change_cannot_retarget_utterance(self):
        self.session.heard("start", "")
        opposite = tuple(e.model_copy(update={"front": not e.front}) for e in LAYOUT)
        self.session.accept(frame(2, B, windows=opposite))
        self.models.ask.side_effect = [
            dict(intent="command", window="current", visibility="present", routing="general"),
            {"clarify": "yes", "safe": "allow"},
        ]
        self.models.clarify.return_value = "Which workspace?"
        self.session.heard("final", "Modify the active workspace.")
        await self.drain()
        self.assertTrue(self.sent("question"))
        self.assertFalse(self.sent("action") or self.sent("target_window"))
        self.models.reason.assert_not_awaited()

    async def test_ambiguous_spatial_vote_can_only_ask(self):
        self.models.ask.side_effect = [
            dict(
                intent="command",
                window="app0",
                visibility="present",
                distinction="above",
                routing="navigate",
            ),
            {"clarify": "yes", "safe": "allow"},
        ]
        self.models.clarify.return_value = "Which window do you mean?"
        self.session.submit("Navigate in the upper Studio.", "speech")
        await self.drain()
        self.session.accept(frame(2, windows=LAYOUT))
        await asyncio.wait_for(self.session.jobs["work"], 1)
        await self.drain()
        self.assertTrue(self.sent("question"))
        self.models.reason.assert_not_awaited()
        self.assertFalse(self.sent("action") or self.sent("target_window"))

    async def test_conflicting_focus_never_authorizes_input(self):
        self.session.accept(
            frame(2, windows=(LAYOUT[0].model_copy(update={"focused": False}), LAYOUT[1]))
        )
        self.models.ask.side_effect = [
            dict(intent="command", window="current", visibility="present", routing="general"),
            {"clarify": "no", "safe": "deny"},
        ]
        self.models.clarify.return_value = "Did focus change?"
        self.session.submit("Edit this document", "speech")
        await self.drain()
        self.assertFalse(self.sent("action") or self.sent("question"))
        self.models.reason.assert_not_awaited()

    async def test_bound_window_cannot_launch_global_search(self):
        self.models.ask.return_value = dict(
            intent="command",
            window="app0",
            visibility="present",
            distinction="right",
            routing="navigate",
        )
        self.models.reason.return_value = plan("search", query="example")
        self.session.submit("Search in the window on the right", "speech")
        await self.drain()
        state, _ = self.models.reason.await_args.args
        self.assertTrue(state["window_bound"])
        self.assertFalse(set(state["available_ops"]) & {"open", "search"})

    async def test_independent_launch_uses_one_choice_even_with_source_focus_conflict(self):
        windows = (
            LAYOUT[0].model_copy(update={"focused": False, "focus_evidence": "nonunique"}),
            LAYOUT[1],
        )
        self.session.accept(frame(2, windows=windows))
        self.models.ask.return_value = dict(
            intent="command",
            routing="launch",
            window="none",
            visibility="inspect",
            direct_target="d0",
            direct_scope="single",
        )
        self.session.submit("Open Preview", "speech")
        await self.drain()
        (request,) = self.sent("action")
        self.assertEqual(request["action"], dict(op="open", target="preview"))
        self.models.ask.assert_awaited_once()
        self.models.reason.assert_not_awaited()
        self.models.clarify.assert_not_awaited()
        self.session.accept(
            dict(event="receipt", epoch=1, id=request["id"], result="ok", posted_at_ns=100)
        )
        await self.drain()
        self.assertFalse(self.session.state.destination)
        self.session.accept(
            dict(
                event="frame",
                epoch=1,
                seq=3,
                app="com.apple.Preview",
                window="fresh",
                image="after",
                captured_at_ns=101,
            )
        )
        await self.drain()
        self.assertEqual(self.session.state.destination, "preview")
        self.models.metric.assert_any_call("launch_foreground_verified", 1)

    async def test_conflict_can_recover_only_on_new_positive_focus_evidence(self):
        self.session.accept(
            frame(2, windows=(LAYOUT[0].model_copy(update={"focused": False}), LAYOUT[1]))
        )
        self.models.ask.return_value = dict(
            intent="command", window="current", visibility="present", routing="general"
        )
        self.session.submit("Edit the foreground document", "speech")
        await self.drain()
        self.session.accept(
            frame(3, windows=(LAYOUT[0].model_copy(update={"focused": None}), LAYOUT[1]))
        )
        await self.drain()
        self.models.reason.assert_not_awaited()
        self.session.accept(frame(4, windows=LAYOUT))
        await self.drain()
        self.models.ask.assert_awaited_once()
        self.models.reason.assert_awaited_once()
        self.assertEqual(self.models.reason.await_args.args[1], "image-4")
        self.models.metric.assert_any_call("window_focus_recovered", 1)
        self.models.clarify.assert_not_awaited()

    async def test_focus_timeout_reports_host_blocker_and_retires_old_question(self):
        self.session.state.ask("request", "Which item?", None)
        self.session.accept(
            frame(2, windows=(LAYOUT[0].model_copy(update={"focused": False}), LAYOUT[1]))
        )
        self.models.ask.return_value = dict(intent="command", window="current", visibility="present")
        self.session.submit("The selected item", "speech")
        await self.drain()
        self.session.desktop.next_frame = AsyncMock(side_effect=TimeoutError)
        self.session.accept(
            frame(3, windows=(LAYOUT[0].model_copy(update={"focused": False}), LAYOUT[1]))
        )
        await self.drain()
        self.models.metric.assert_any_call("window_focus_timeout", 1)
        self.assertTrue(self.sent("error"))
        self.assertIsNone(self.session.state.clarification)
        self.models.clarify.assert_not_awaited()
        self.assertFalse(self.sent("action") or self.sent("question"))

    async def test_focus_recovery_cannot_follow_a_replacement_or_survive_cancel(self):
        for cancel in (False, True):
            with self.subTest(cancel=cancel):
                self.session.accept(
                    frame(
                        2 + 2 * cancel,
                        windows=(LAYOUT[0].model_copy(update={"focused": False}), LAYOUT[1]),
                    )
                )
                self.models.ask.return_value = dict(
                    intent="command", window="current", visibility="present"
                )
                self.session.submit("Edit this window", "speech")
                await self.drain()
                if cancel:
                    self.session.accept(dict(event="cancel", epoch=1))
                    self.session.accept(frame(5, windows=LAYOUT))
                else:
                    replacement = tuple(
                        e.model_copy(update={"front": not e.front, "focused": None}) for e in LAYOUT
                    )
                    self.session.accept(frame(3, B, windows=replacement))
                await self.drain()
                self.assertFalse(self.sent("action") or self.sent("question"))
                self.models.reason.assert_not_awaited()
                self.models.clarify.assert_not_awaited()

    async def test_missing_spatial_metadata_refreshes_once_without_reclassification(self):
        sparse = tuple(e.model_copy(update={"relations": []}) for e in LAYOUT)
        self.session.accept(frame(2, windows=sparse))
        self.models.ask.return_value = dict(
            intent="command", window="app0", distinction="left", visibility="present"
        )
        self.session.submit("Use the document to the left", "speech")
        await self.drain()
        self.assertFalse(self.sent("target_window"))
        self.session.accept(frame(3, windows=LAYOUT))
        await self.drain()
        (request,) = self.sent("target_window")
        self.assertEqual((request["key"], request["present"]), (B, True))
        self.models.ask.assert_awaited_once()
        self.models.clarify.assert_not_awaited()

    async def test_identical_unresolved_window_cannot_keep_asking(self):
        vote = dict(intent="command", window="ask", distinction="unclear", visibility="inspect")
        self.models.ask.side_effect = [vote, {"clarify": "yes", "safe": "allow"}, vote]
        self.models.clarify.return_value = "Which workspace?"
        for request in ("Edit a document", "That one"):
            self.session.submit(request, "speech")
            await self.drain()
        self.assertEqual(len(self.sent("question")), 1)
        self.models.clarify.assert_awaited_once()
        self.models.metric.assert_any_call("question_suppressed", 1)
        self.assertFalse(self.session.state.clarification or self.sent("action"))
        self.assertTrue(self.sent("error"))

    async def test_duplicate_planner_question_stops_before_speaking(self):
        self.models.ask.return_value = dict(intent="command", window="current", visibility="present")
        self.models.reason.return_value = Plan.model_validate(
            dict(alternatives=[{"op": "ask"}], say="Which option?")
        )
        for request in ("Select an option", "The first"):
            self.session.submit(request, "speech")
            await self.drain()
        self.assertEqual(len(self.sent("question")), 1)
        self.assertEqual(len(self.sent("reply")), 1)
        self.models.metric.assert_any_call("question_suppressed", 1)
        self.assertFalse(self.sent("action"))
        self.assertFalse(self.sent("action"))

    async def test_strict_output_types_reject_actions_and_crossovers(self):
        client = Responses(Mock(), config().reasoning, 8, Mock())
        with patch.object(Responses, "_json", new_callable=AsyncMock) as generate:
            for value in (
                '{"reply":"x","op":"send"}',
                '{"question":"x","more":true}',
                '{"alternatives":[]}',
                "{}",
            ):
                generate.return_value = value
                with self.assertRaises(Rejected):
                    await client.inspect({}, "pixels")
                with self.assertRaises(Rejected):
                    await client.clarify({})
            generate.return_value = '{"question":"Which detail?"}'
            self.assertEqual(await client.clarify({}), "Which detail?")
            self.assertFalse(generate.await_args.args[2])
            with self.assertRaises(Rejected):
                await client.inspect({}, "pixels")
