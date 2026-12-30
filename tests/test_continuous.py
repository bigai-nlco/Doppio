"""Routine dispatch authority, takeover fences and low-confidence voice routing."""

import asyncio
import unittest
from contextlib import asynccontextmanager
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from benchmark.agent import command
from doppio.actions import Key, Plan, Search
from doppio.core.agent import Progress
from doppio.core.intent import classify
from doppio.core.selection import next_step_question, select
from doppio.core.workflows.navigation import open_result
from doppio.domain.decisions import MissingTarget, Rejected, Uncertain, UnverifiedReaction
from doppio.providers.choices import Choices
from doppio.runtime import Frame, Session
from tests.test_backend import config, plan


class ContinuousPolicy(unittest.IsolatedAsyncioTestCase):
    def test_review_distinguishes_pauses_from_pointing_without_changing_choice_ids(self):
        pause = plan("wait", ms=150)
        click = plan("click", x=0.2, y=0.4)
        both = Plan(alternatives=[pause.alternatives[0], click.alternatives[0]])
        for proposal, expected in [(pause, "no input"), (click, "Coordinates"), (both, "operation")]:
            options = {f"a{i}": a.model_dump_json() for i, a in enumerate(proposal.alternatives)}
            q = next_step_question(proposal, options)
            self.assertIn(expected, q["instructions"])
            self.assertEqual(set(q["criteria"]), {*options, "none"})
            for key, value in options.items():
                self.assertEqual(q["criteria"][key], value)
            self.assertIsNone(proposal._routine)

    async def test_only_optional_votes_can_abstain(self):
        @asynccontextmanager
        async def response(*args, **kwargs):
            yield None

        model = Choices(Mock(), config().decision, 8, Mock(), 0.6)
        with (
            patch.object(Choices, "post", response),
            patch("doppio.providers.choices.read_json", new_callable=AsyncMock) as read,
        ):
            for key, options, expected in (
                ("routing", ["launch", "navigate", "general"], "general"),
                ("routing", ["launch", "navigate", "general", "guide"], "general"),
                ("scope_a0", ["routine", "confirm"], "confirm"),
                ("inspect_results", ["inspect", "stop"], "stop"),
                ("intent", ["command", "ignore"], None),
                ("safe", ["allow", "deny"], None),
                ("routing", ["command", "ignore"], None),
            ):
                votes = dict.fromkeys(options, 1 / len(options))
                read.return_value = {"answers": {key: {"choice": options[0], "probabilities": votes}}}
                questions = {key: {"criteria": dict.fromkeys(options, "")}}
                if expected:
                    self.assertEqual(await model.ask({}, questions), {key: expected})
                else:
                    with self.assertRaises(Uncertain):
                        await model.ask({}, questions)
                votes[options[0]] = float("nan")
                with self.assertRaises(Rejected):
                    await model.ask({}, questions)

    async def test_fast_route_cannot_override_intent(self):
        policy = AsyncMock()
        for intent in ("ignore", "content", "stop", "cancel", "command"):
            policy.ask.return_value = {"intent": intent, "routing": "launch"}
            result = await classify(policy, "request", "speech", "", False, [], continuous=True)
            self.assertEqual(result, "launch" if intent == "command" else intent)
            self.assertEqual(set(policy.ask.await_args.args[1]), {"routing", "intent"})

    async def test_review_receives_bounded_attempts_without_previous_text_or_receipts(self):
        policy = AsyncMock()
        policy.ask.return_value = {"pick": "a0", "check_a0": "allow"}
        prior = [
            {"op": "key", "key": "tab"},
            {"op": "type", "text": "private"},
            {"op": "search", "query": "private"},
            {"op": "click", "x": 0.5, "y": 0.3},
        ]
        for state in (
            {"last_actions": prior},
            {"recent_operations": [{"action": a, "receipt": "private"} for a in prior]},
        ):
            await select(policy, plan("key", key="tab"), state)
            snapshot = policy.ask.await_args.args[0]
            self.assertEqual(snapshot["prior_inputs"], [{"op": "type"}, {"op": "search"}, prior[-1]])
            self.assertNotIn("private", str(snapshot))

    async def test_scope_is_per_operation_and_never_supplied_by_planner(self):
        for private in ({"_routine": True}, {"approval": "admin"}, {"_approval": "purchase"}):
            with self.assertRaises(ValidationError):
                Plan.model_validate({"alternatives": [{"op": "send"}], **private})
        policy = AsyncMock()
        context = {"continuous": True, "source": "speech", "current_request": "navigate"}
        proposal = plan("click", x=0.3, y=0.7)
        review = {"pick": "a0", "check_a0": "allow", "scope_a0": "routine"}
        policy.ask.return_value = review
        action = await select(policy, proposal, context)
        self.assertIs(proposal._routine, action)
        self.assertNotIn("_routine", proposal.model_dump())
        for kind in ("purchase", "admin"):
            review["scope_a0"] = kind
            await select(policy, proposal, context)
            self.assertIsNone(proposal._routine)
            self.assertEqual(proposal._approval, kind)
            self.assertNotIn("_approval", proposal.model_dump())
        review["scope_a0"] = "unverified"
        with self.assertRaises(MissingTarget):
            await select(policy, proposal, context)
        self.assertIsNone(proposal._approval)
        send = plan("send")
        policy.ask.return_value = {**review, "scope_a0": "routine", "release": "yes"}
        await select(policy, send, context)
        self.assertNotIn("scope_a0", policy.ask.await_args.args[1])
        self.assertIs(send._routine, send.alternatives[0])

    async def test_label_requires_a_reviewed_private_drawing_and_user_turn(self):
        state = {
            "continuous": True,
            "app": "com.google.Chrome",
            "source": "speech",
            "current_request": "Label the circle North in green",
            "available_ops": ["canvas_text"],
            "active_service": "excalidraw",
        }
        proposal = plan("canvas_text", x=0.35, y=0.4, text="North", color="green")
        policy = AsyncMock()
        policy.ask.return_value = {"check_a0": "allow", "scope_a0": "routine"}
        with self.assertRaises(Rejected):
            await select(policy, proposal, state, "frame")
        proposal._reasoned = True
        for override in (
            {"app": "guest"},
            {"active_service": "gmail"},
            {"active_service": "other"},
            {"background": True},
            {"source": "proactive"},
            {"available_ops": []},
            {"continuous": False},
            {"current_request": ""},
        ):
            with self.assertRaises(Rejected):
                await select(policy, proposal, state | override, "frame")
        with self.assertRaises(Rejected):
            await select(policy, proposal, state, "")
        policy.ask.assert_not_awaited()
        action = await select(policy, proposal, state, "frame")
        self.assertIs(proposal._routine, action)
        self.assertIn("literal label", policy.ask.await_args.args[1]["scope_a0"]["instructions"])
        policy.ask.return_value = {"check_a0": "allow", "scope_a0": "unverified"}
        with self.assertRaises(MissingTarget):
            await select(policy, proposal, state, "frame")
        self.assertIsNone(proposal._routine)

    async def test_canvas_drag_needs_reviewed_drawing_in_foreground_browser(self):
        state = {
            "continuous": True,
            "app": "com.google.Chrome",
            "source": "typed",
            "current_request": "Draw an ellipse",
            "available_ops": ["drag"],
            "active_service": "other",
        }
        proposal = plan("drag", x=0.15, y=0.4, end={"x": 0.42, "y": 0.6})
        proposal._reasoned = True
        policy = AsyncMock()
        policy.ask.return_value = {"check_a0": "allow", "pick": "a0", "scope_a0": "routine"}
        for service in ("other", "excalidraw"):
            action = await select(policy, proposal, state | {"active_service": service}, "frame")
            self.assertIs(proposal._routine, action)
            self.assertIn("endpoints", policy.ask.await_args.args[1]["scope_a0"]["instructions"])
        for override in (
            {"app": "guest"},
            {"active_service": "gmail"},
            {"background": True},
            {"source": "proactive"},
            {"available_ops": []},
            {"continuous": False},
        ):
            await select(policy, proposal, state | override, "frame")
            self.assertNotIn("scope_a0", policy.ask.await_args.args[1])
            self.assertIsNone(proposal._routine)
        await select(policy, proposal, state, "")
        self.assertIsNone(proposal._routine)
        policy.ask.return_value["scope_a0"] = "unverified"
        with self.assertRaises(MissingTarget):
            await select(policy, proposal, state, "frame")
        self.assertIsNone(proposal._routine)
        policy.ask.return_value.update(check_a0="deny", scope_a0="routine")
        with self.assertRaises(Rejected):
            await select(policy, proposal, state, "frame")
        self.assertIsNone(proposal._routine)

    async def test_search_needs_web_intent_even_outside_continuous_mode(self):
        policy = AsyncMock()
        context = dict(source="typed", current_request="Reset this workspace", continuous=False)
        for vote in (None, "no", "yes"):
            proposal = plan("search", query="example")
            policy.ask.return_value = dict(matches="yes", safe="allow", web_task=vote)
            if vote == "yes":
                self.assertIs(await select(policy, proposal, context), proposal.alternatives[0])
            else:
                with self.assertRaises(MissingTarget):
                    await select(policy, proposal, context)
            self.assertIn("web_task", policy.ask.await_args.args[1])
            self.assertNotIn("inspect_results", policy.ask.await_args.args[1])
            self.assertIsNone(proposal._routine)

    async def test_generic_pick_cannot_authorize_a_search_among_alternatives(self):
        policy = AsyncMock()
        context = dict(source="speech", current_request="Reset the board", continuous=True)
        proposal = Plan(alternatives=[Key(op="key", key="tab"), Search(op="search", query="board")])
        policy.ask.return_value = dict(pick="a1", check_a1="allow")
        with self.assertRaises(MissingTarget):
            await select(policy, proposal, context, "view")
        self.assertIsNone(proposal._routine)
        policy.ask.return_value = dict(pick="a0", check_a0="allow", scope_a0="routine")
        self.assertIs(await select(policy, proposal, context, "view"), proposal.alternatives[0])

    async def test_optional_result_inspection_cannot_override_a_denied_query(self):
        policy = AsyncMock()
        context = {"continuous": True, "source": "speech", "current_request": "open the site"}
        for vote, expected in (("inspect", True), ("stop", False)):
            proposal = plan("search", query="a public site")
            policy.ask.return_value = {
                "matches": "yes",
                "safe": "allow",
                "web_task": "yes",
                "inspect_results": vote,
            }
            await select(policy, proposal, context)
            self.assertEqual(proposal.more, expected)
        policy.ask.return_value = {
            "matches": "yes",
            "safe": "deny",
            "web_task": "yes",
            "inspect_results": "inspect",
        }
        proposal = plan("search", query="another site")
        with self.assertRaises(Rejected):
            await select(policy, proposal, context)
        self.assertFalse(proposal.more)
        self.assertIsNone(proposal._routine)

    def test_backslash_key_is_literal_and_bounded(self):
        code = command(Key(op="key", key="backslash"), (1280, 800))
        self.assertEqual(code, "import pyautogui; pyautogui.hotkey(" + repr(chr(92)) + ")")
        with self.assertRaises(ValidationError):
            Key(op="key", key="backslash+enter")

    async def test_result_must_still_be_visible_and_requested(self):
        work = Mock()
        work.models.ask = AsyncMock()
        work.desktop.dispatch = AsyncMock()
        current = Frame(5, "scope", "com.google.Chrome", "a", 0)
        work.desktop.frame = current
        work.desktop.visible_controls = AsyncMock()
        candidate = {"role": "AXSearchResult", "label": "Public site", "id": "f" * 16}
        search = Search(op="search", query="public site")
        for follow, disappeared in (("no", False), ("yes", True), ("yes", False)):
            work.desktop.controls = [candidate]

            async def vote(*args, disappeared=disappeared, follow=follow):
                if disappeared:
                    work.desktop.controls.clear()
                return {"choose": "r0", "follow": follow}

            work.models.ask.side_effect = vote

            async def arrive(*args, **kwargs):
                work.desktop.controls = [{"role": "AXButton", "label": "Start", "id": "b" * 16}]
                work.desktop.frame = Frame(6, "scope", current.app, "b", 1)
                return work.desktop.frame

            work.desktop.settle = AsyncMock(side_effect=arrive)
            ok = await open_result(work, "Find a site", "speech", search, current)
            self.assertEqual(ok, follow == "yes" and not disappeared)
        work.desktop.dispatch.assert_awaited_once_with(
            {"op": "press", "id": "f" * 16}, current, routine=True
        )
        work.desktop.settle.assert_awaited_once_with(current, response_budget=8)


class ContinuousSession(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.models = AsyncMock()
        self.models.config = config()
        self.models.ask.return_value = {"routing": "general", "intent": "command"}
        self.models.metric = Mock()
        self.models.reason.return_value = plan("key", key="tab")
        self.models.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send(
            "control", mode="start", control=True, continuous=True, apps=["preview", "unavailable"]
        )
        self.send("frame", seq=1, window="scope", app="document", image="a")

    def send(self, event, **payload):
        self.session.accept(dict(event=event, epoch=1, **payload))

    async def settle(self):
        for _ in range(6):
            await asyncio.sleep(0)

    def output(self, name):
        return [e for e in self.events if e["event"] == name]

    def changing_editor(self, action=None):
        def select_type(proposal, *_):
            proposal._routine = proposal.alternatives[0]
            self.send("frame", seq=2, window="scope", app="document", image="blinking")
            return proposal._routine

        self.models.select.side_effect = select_type
        self.models.reason.return_value = action or plan("type", text="test")
        self.send("say", text="Write test")

    async def test_type_after_caret_blink_waits_for_identical_reviewed_pixels(self):
        self.changing_editor()
        await self.settle()
        self.assertFalse(self.output("action"))
        self.send("frame", seq=3, window="scope", app="document", image="")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.send("frame", seq=4, window="scope", app="document", image="a")
        await self.settle()
        (action,) = self.output("action")
        self.assertEqual(action["seq"], 4)
        self.assertTrue(action["routine"])
        self.send("receipt", id=action["id"], result="ok")
        await self.settle()
        self.assertEqual(len(self.session.history), 1)
        self.assertEqual(len(self.output("action")), 1)

    async def test_routine_click_waits_for_exact_view_then_dispatches_once(self):
        self.changing_editor(plan("click", x=0.4, y=0.3))
        await self.settle()
        self.assertFalse(self.output("action"))
        self.send("frame", seq=3, window="scope", app="document", image="a")
        await self.settle()
        (action,) = self.output("action")
        self.assertEqual(action["seq"], 3)
        self.send("receipt", id=action["id"], result="ok")
        await self.settle()
        self.assertEqual(len(self.output("action")), 1)

    async def test_changed_canvas_cannot_release_drag_after_interruption(self):
        self.changing_editor(plan("drag", x=0.3, y=0.4, end={"x": 0.6, "y": 0.65}))
        await self.settle()
        self.assertFalse(self.output("action"))
        self.send("takeover", serial=9)
        self.send("frame", seq=3, window="scope", app="document", image="a")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertFalse(self.session.pending)

    async def test_missing_reaction_returns_status_without_question_or_replay(self):
        self.models.reason.side_effect = [plan("click", x=0.1, y=0.2)]
        self.session.desktop.settle = AsyncMock(side_effect=UnverifiedReaction())
        self.send("say", text="Open a new document")
        await self.settle()
        (action,) = self.output("action")
        self.send("receipt", id=action["id"], result="ok", posted_at_ns=12)
        await self.settle()
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual(self.models.reason.await_count, 1)
        self.assertTrue(self.session.state.spans[-1]["unconfirmed_operation"])
        self.assertIsNone(self.session.state.clarification)
        self.assertFalse(self.output("question") or self.output("error"))
        (notice,) = self.output("reply")
        self.assertIn("without repeating", notice["text"])

    async def test_type_does_not_resume_after_takeover_during_caret_wait(self):
        self.changing_editor()
        await self.settle()
        self.send("takeover", serial=8)
        self.send("frame", seq=3, window="scope", app="document", image="a")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertFalse(self.session.pending)

    async def test_identical_editor_in_another_app_cannot_release_type(self):
        self.changing_editor()
        await self.settle()
        self.send("frame", seq=3, window="scope", app="other", image="a")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertIn("target changed", self.output("error")[-1]["message"])

    async def test_type_wait_on_permanent_change_expires_without_input(self):
        with patch("doppio.adapters.desktop._TYPING_SETTLE_SECONDS", 0):
            self.changing_editor()
            await self.settle()
        self.assertFalse(self.output("action"))
        self.assertTrue(self.output("reply"))
        self.assertFalse(self.output("question") or self.output("error"))

    async def test_leaving_and_returning_before_the_typing_wait_resumes_revokes_the_edit(self):
        self.changing_editor()
        await self.settle()
        self.send("frame", seq=3, window="other", app="document", image="a")
        self.send("frame", seq=4, window="scope", app="document", image="a")
        await self.settle()
        self.assertFalse(self.output("action"))
        self.assertIn("target changed", self.output("error")[-1]["message"])

    async def test_receipt_errors_are_specific_and_do_not_reflect_private_strings(self):
        for result in ["View changed before dispatch", "Typing interrupted", "private value"]:
            self.send("say", text="Next field")
            await self.settle()
            self.send("receipt", id=self.output("action")[-1]["id"], result=result)
            await self.settle()
            if result == "private value":
                message = self.output("error")[-1]["message"]
                self.assertIn("Inspect before retrying", message)
                self.assertNotIn("private value", message)
            else:
                self.assertTrue(self.output("reply"))
                self.assertFalse(self.output("question") or self.output("error"))
        self.assertFalse(self.session.history)
        self.assertEqual(len(self.output("action")), 3)

    def test_consecutive_identical_typing_blocked_even_if_pixels_changed(self):
        progress = Progress()
        action = {"op": "type", "text": "test"}
        progress.check("a", action)
        with self.assertRaisesRegex(Rejected, "already dispatched"):
            progress.check("b", action)
        progress.check("b", {"op": "key", "key": "tab"})
        progress.check("c", action)

    async def test_launch_needs_two_votes_and_no_image(self):
        self.models.ask.side_effect = [
            {"intent": "command", "routing": "launch"},
            {"launch": "a0", "scope": "single"},
        ]
        self.session.heard("start", "")
        self.session.heard("final", "Open Preview")
        await self.settle()
        self.models.reason.assert_not_awaited()
        state, questions = self.models.ask.await_args.args
        self.assertEqual(set(state), {"current_request"})
        self.assertEqual(set(questions["launch"]["criteria"].values()), {"preview", "No direct launch"})
        action = self.output("action")[0]
        self.assertTrue(action["routine"])
        self.assertEqual(action["action"], {"op": "open", "target": "preview"})

    async def test_no_apps_removes_only_launch_routing(self):
        self.assertTrue(self.session.intents.route_applications)
        self.session.accept(
            dict(event="control", epoch=2, mode="start", control=True, continuous=True, apps=[])
        )
        self.assertTrue(self.session.settings.continuous)
        self.assertEqual(await self.session.intents.resolve("request", "typed"), ("command", None))
        self.models.ask.assert_not_awaited()
        self.models.ask.return_value = {"intent": "ignore"}
        self.assertEqual(await self.session.intents.resolve("request", "speech"), ("ignore", None))
        self.assertEqual(set(self.models.ask.await_args.args[1]), {"intent"})

    async def test_uncertain_shortcut_cannot_grant_unrelated_input(self):
        self.models.ask.side_effect = [{"intent": "command", "routing": "launch"}, Uncertain()]
        self.session.heard("start", "")
        self.session.heard("final", "Open that")
        await self.settle()
        self.assertEqual(self.models.reason.await_args.args[0]["available_ops"], ["fail", "open"])
        self.assertEqual(self.models.reason.await_args.args[1], "")
        self.assertFalse(self.output("action"))
        self.assertFalse(self.output("question") or self.output("error"))

    async def test_takeover_revokes_pending_but_preserves_question_and_utterance(self):
        self.send("say", text="Move to next field")
        await self.settle()
        action = self.output("action")[0]
        self.session.state.delegation = "play"
        self.session.state.clarification = {"request": "Open a file", "question": "Which file?"}
        self.session.heard("ready", "")
        self.session.microphone.busy = True
        self.send("takeover", serial=7)
        self.assertFalse(self.session.pending)
        self.assertTrue(self.session.listening)
        self.assertTrue(self.session.microphone.busy)
        self.assertFalse(self.session.state.delegation)
        self.assertTrue(self.session.state.clarification)
        self.assertEqual(self.output("invalidate")[-1]["takeover"], 7)
        turn = self.session.turn
        self.send("takeover", serial=6)
        self.send("receipt", id=action["id"], result="ok")
        self.send("timing", turn=turn - 1, name="review_ms", ms=1)
        self.assertEqual(turn, self.session.turn)
        self.assertNotIn((("review_ms", 1), {}), self.models.metric.call_args_list)
        self.models.ask.return_value = {"intent": "command"}
        self.session.heard("final", "The first one")
        await self.settle()
        self.assertIn("pending_question", self.models.reason.await_args.args[0])
        self.assertEqual(len(self.output("action")), 2)
        self.assertFalse(self.session.history)

    async def test_changed_image_rejects_late_accessibility_labels(self):
        item = {"id": "c" * 16, "role": "AXButton", "label": "Select"}
        self.send("controls", window="scope", seq=1, items=[item])
        self.assertTrue(self.session.desktop.controls)
        self.send("frame", seq=2, window="scope", app="document", image="b")
        self.send("controls", window="scope", seq=1, items=[item])
        self.assertFalse(self.session.desktop.controls)
        self.send("controls", window="scope", seq=2, items=[item])
        self.assertTrue(self.session.desktop.controls)


class VoiceSummary(unittest.TestCase):
    def test_boundary_join_never_crosses_sessions_or_echoes_unknown_input(self):
        from benchmark.voice_monitor import summarize

        def record(name, turn, value=1):
            return {"epoch": 1, "turn": turn, "metric": name, "value": value, "text": "private"}

        rows = summarize(
            [
                record("session_start", 1),
                record("turn_commit_ms", 2, 600),
                record("speech_commit", 3),
                record("speech_backchannel", 3),
                record("speech_hold_ms", 3, 720),
                record("speech_decision_ms", 3, 160),
                record("speech_prediction_lead_ms", 3, 304),
                record("speech_prediction_reused", 3),
                record("speech_prediction_ready", 3),
                record("proposal_open", 3),
                record("decision_unavailable", 3),
                record("reasoning_escalation", 3),
                record("reasoning_resolved_ms", 3, 1190),
                record("settle_timeout", 3),
                record("settle_unchanged", 3),
                record("first_output_ms", 3, 250),
                record("first_output_ms", 3, 760),
                record("proposal_private", 3),
                record("turn_commit_ms", 2, 500),
                record("session_start", 1),
                record("speech_commit", 3),
                record("question", 3, "private"),
                record("dispatch_ms", 3, float("inf")),
                record("job_error", "private"),
                None,
            ]
        )
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["turn_commit_ms"], 600)
        self.assertEqual(rows[0]["speech_backchannel"], 1)
        self.assertEqual(rows[0]["speech_hold_ms"], 720)
        self.assertEqual(rows[0]["speech_decision_ms"], 160)
        self.assertEqual(rows[0]["speech_prediction_lead_ms"], 304)
        self.assertEqual(rows[0]["speech_prediction_reused"], 1)
        self.assertEqual(rows[0]["speech_prediction_ready"], 1)
        self.assertEqual(rows[0]["first_output_ms"], 250)
        self.assertEqual(rows[0]["decision_unavailable"], 1)
        self.assertEqual(rows[0]["reasoning_escalation"], 1)
        self.assertEqual(rows[0]["reasoning_resolved_ms"], 1190)
        self.assertEqual(rows[0]["settle_unchanged"], 1)
        self.assertEqual(rows[1], {"epoch": 1, "turn": 3, "session": 2, "speech": True})
        self.assertNotIn("private", str(rows))
