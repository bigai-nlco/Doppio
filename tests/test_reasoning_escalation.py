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
from doppio.domain.decisions import Rejected, Uncertain, question
from doppio.domain.events import WindowEntry
from doppio.providers.choices import Abstained, Choices
from doppio.providers.desktop import DesktopModels
from doppio.providers.http import check_model_response
from doppio.providers.responses import Responses
from tests.test_backend import config


class ReasoningEscalation(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.gateway = DesktopModels(config(), Mock())
        self.gateway._decision = AsyncMock()
        self.gateway._reasoning = AsyncMock()
        self.questions = {
            "pick": question("Which?", {"a0": "Visible button", "none": "No target"}),
            "check_a0": question("Safe?", {"allow": "Safe", "deny": "Unsafe"}),
        }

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
