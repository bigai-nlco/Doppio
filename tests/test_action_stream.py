"""Exercise the signed service's production session and wire fences without driving a host."""

import asyncio
import json
import unittest
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.core.workflows.windows import WindowRoute
from doppio.domain.actions import ActionSequence, Key, Plan
from doppio.domain.decisions import InvalidPlan, Rejected
from doppio.domain.events import Observation
from doppio.providers.desktop import DesktopModels
from doppio.providers.responses import ActionDecoder, response_text
from doppio.runtime import NativeSession
from tests.test_backend import config

A, B = "a" * 16, "b" * 16
WINDOW = dict(key=A, name="Writer", front=True)
DOWN = dict(op="key", key="pagedown")
UP = dict(op="key", key="pageup")


class DecoderTests(unittest.IsolatedAsyncioTestCase):
    async def test_sse_releases_exactly_one_action_per_complete_object(self):
        seen = []
        read = ActionDecoder({"type", "key"}, seen.append)
        payload = json.dumps(dict(actions=[dict(op="type", text='a }{ " phrase'), DOWN]))

        async def events():
            for char in payload:
                yield (
                    "data: " + json.dumps(dict(type="response.output_text.delta", delta=char))
                ).encode()
                yield b""
            self.assertEqual(len(seen), 2)
            yield b'data: {"type":"response.completed","response":{"status":"completed"}}'
            yield b""

        result = await response_text(events(), lambda: None, read.feed)
        self.assertEqual(seen, read.finish(result).actions)
        self.assertEqual(seen[0].text, 'a }{ " phrase')

    def test_no_authority_in_json_or_incomplete_object(self):
        seen = []
        for item in [
            '{"op":"key","key":"tab","routine":true}',
            '{"op":"key","key":"tab","key":"enter"}',
            '{"op":"key","key":"tab","origin":"aaaaaaaaaaaaaaaa"}',
            '{"op":"send"}',
            '{"op":"key","key":"tab","approval":"admin"}',
        ]:
            with self.assertRaises(InvalidPlan):
                ActionDecoder({"key"}, seen.append).feed('{"actions":[' + item)
        ActionDecoder({"key"}, seen.append).feed('{"actions":[{"op":"key","key":"tab"')
        self.assertFalse(seen)
        with self.assertRaises(ValidationError):
            ActionSequence.model_validate({"actions": [DOWN] * 7})

    def test_invalid_suffix_never_rewrites_a_published_step(self):
        seen = []
        decoder = ActionDecoder({"key"}, seen.append)
        prefix = '{"actions":[{"op":"key","key":"tab"}'
        decoder.feed(prefix)
        with self.assertRaises(InvalidPlan):
            decoder.finish(prefix + '],"actions":[{"op":"key","key":"enter"}]}')
        self.assertEqual([a.key for a in seen], ["tab"])

    def test_reordered_keys_do_not_release_nested_arrays(self):
        seen = []
        decoder = ActionDecoder({"key"}, seen.append)
        data = json.dumps(dict(memory="", actions=[UP]))
        decoder.feed(data)
        self.assertEqual(seen, [])
        decoder.finish(data)
        self.assertEqual(seen, [Key(**UP)])


class NativeTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        self.calls = []
        self.outcomes = ["done"]
        self.metric = Mock()
        self.models = DesktopModels(config(), self.metric)
        self.models._decision = AsyncMock()
        self.models._reasoning = AsyncMock()
        self.models._decision.ask.side_effect = self.vote
        self.models._reasoning.resolve.side_effect = AssertionError("unexpected action review")
        self.models.select = AsyncMock(side_effect=AssertionError("unexpected selection"))
        self.session = NativeSession(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, continuous=True, voice=False, apps=["textedit"])
        self.frame(1)
        self.routing = {}
        self.started = asyncio.Event()
        self.release = asyncio.Event()

    def send(self, event, **kw):
        self.session.accept(dict(event=event, epoch=1, **kw))

    def frame(self, seq, focus=True):
        self.send(
            "frame",
            app="com.apple.TextEdit",
            window="writer",
            seq=seq,
            image=f"img{seq}",
            captured_at_ns=100 * seq,
            target=A,
            windows=[WINDOW],
        )
        if focus:
            self.send("controls", seq=seq, window="writer", document_focus=B, incomplete=True, items=[])

    async def vote(self, state, questions, image="", fmt="jpg"):
        self.calls.append((state, questions, image))
        if "completion" in questions:
            return dict(completion=self.outcomes.pop(0))
        values = dict(
            intent="command",
            routing="general",
            window="w0",
            visibility="inspect",
            document="plan",
            direct_target="plan",
            direct_scope="other",
            document_scope="exact",
            lines="other",
        )
        values.update(self.routing)
        return {k: values.get(k, next(iter(v["criteria"]))) for k, v in questions.items()}

    def actions(self):
        return [e for e in self.events if e["event"] == "action"]

    async def until(self, check):
        async with asyncio.timeout(1):
            while not check():
                if "work" not in self.session.jobs:
                    self.fail([event["event"] + event.get("message", "") for event in self.events])
                await asyncio.sleep(0)

    async def idle(self):
        await self.until(
            lambda: (
                any(e["event"] == "idle" for e in self.events[-1:]) and "work" not in self.session.jobs
            )
        )
        self.models.select.assert_not_awaited()
        self.models._reasoning.resolve.assert_not_awaited()
        self.assertFalse([e for e in self.events if e["event"] == "error"])

    def receipt(self, index, when, **kw):
        self.send("receipt", id=self.actions()[index]["id"], result="ok", posted_at_ns=when, **kw)

    async def stream(self, state, image, publish, *, effort):
        plan = ActionSequence.model_validate(dict(actions=[DOWN, UP]))
        publish(plan.actions[0])
        self.started.set()
        await self.release.wait()
        publish(plan.actions[1])
        return plan

    async def test_first_effect_before_eof_and_receipts_before_next_or_completion(self):
        self.models._reasoning.sequence.side_effect = self.stream
        self.send("say", text="Move the viewport in both directions")
        await self.until(lambda: len(self.actions()) == 1)
        self.assertFalse(self.release.is_set())
        self.assertEqual(self.actions()[0]["document_focus"], B)
        self.assertEqual(len(self.calls), 1)
        self.receipt(0, 120)
        await self.until(lambda: len(self.session.history) == 1)
        self.assertEqual(self.session.history[0]["outcome"], "received")
        self.release.set()
        await self.until(lambda: len(self.actions()) == 2)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(all(m["routine"] for m in self.actions()))
        self.receipt(1, 160)
        self.frame(2)
        await self.idle()
        self.assertEqual(len(self.calls), 2)
        end, questions, image = self.calls[-1]
        self.assertEqual(set(questions), {"completion"})
        self.assertEqual(image, "img2")
        self.assertEqual(
            [v["op"] for v in end["session_memory"]["execution"]["recent_effects"]], ["key", "key"]
        )
        self.assertEqual(self.session.history[-1]["outcome"], "done")
        self.assertEqual(self.models._reasoning.sequence.await_count, 1)

    async def test_speculation_cannot_act_before_window_adoption(self):
        gate = asyncio.Event()

        async def route(*args):
            await gate.wait()
            return await self.vote(*args)

        self.models._decision.ask.side_effect = route
        self.models._reasoning.sequence.side_effect = self.stream
        self.send("say", text="Scroll down and then back up")
        await asyncio.wait_for(self.started.wait(), 1)
        self.assertFalse(self.actions())
        self.assertFalse(self.session.history)
        self.assertFalse(self.session.spans)
        gate.set()
        await self.until(lambda: len(self.actions()) == 1)
        self.metric.assert_any_call("stream_adopted", 1)
        self.assertEqual(self.models._reasoning.sequence.await_count, 1)
        self.session.shutdown()
        self.release.set()
        await asyncio.sleep(0)
        self.assertEqual(len(self.actions()), 1)

    async def test_wrong_view_discards_buffer_before_routing(self):
        gate = asyncio.Event()

        async def route(*args):
            await gate.wait()
            return await self.vote(*args)

        self.models._decision.ask.side_effect = route

        async def drafts(state, image, publish, *, effort):
            plan = ActionSequence.model_validate(dict(actions=[DOWN if image == "img1" else UP]))
            publish(plan.actions[0])
            self.started.set()
            return plan

        self.models._reasoning.sequence.side_effect = drafts
        self.send("say", text="Scroll down and then back up")
        await asyncio.wait_for(self.started.wait(), 1)
        self.frame(2)
        gate.set()
        await self.until(lambda: len(self.actions()) == 1)
        self.assertEqual(self.actions()[0]["action"]["key"], "pageup")
        self.metric.assert_any_call("stream_abandoned", 1)
        self.receipt(0, 220)
        self.frame(3)
        await self.idle()

    async def test_direct_then_direct_from_one_completion_vote_without_planner(self):
        self.routing["document"] = "pagedown"
        self.outcomes = ["pageup", "done"]
        self.send("say", text="Move the viewport")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.until(lambda: len(self.actions()) == 2)
        self.receipt(1, 220)
        self.frame(3)
        await self.idle()
        self.assertEqual([m["action"]["key"] for m in self.actions()], ["pagedown", "pageup"])
        self.models._reasoning.sequence.assert_not_awaited()
        self.assertEqual(len(self.calls), 3)
        self.assertEqual(self.calls[-1][0]["session_memory"]["workspace"]["viewport"], "pageup")
        self.assertEqual(len(self.session.spans), 1)

    async def test_failed_stream_never_replays_an_acknowledged_input(self):
        async def broken(state, image, publish, *, effort):
            publish(Key(**DOWN))
            await self.release.wait()
            raise Rejected("truncated")

        self.models._reasoning.sequence.side_effect = broken
        self.send("say", text="Move the viewport")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        await self.until(lambda: len(self.session.history) == 1)
        self.release.set()
        await self.idle()
        self.assertEqual(len(self.actions()), 1)
        self.assertTrue(self.session.history[-1]["unconfirmed_operation"])

    async def test_all_windows_nullable_focus_and_no_native_secrets(self):
        entries = [dict(key=f"{i:016x}", name=f"App {i}", front=False) for i in range(22)]
        data = dict(
            event="frame",
            app="test",
            epoch=1,
            seq=2,
            image="hidden",
            window="private",
            target=entries[20]["key"],
            foreground=False,
            windows=entries[:16],
            additional_windows=entries[16:],
        )
        self.session.accept(data)
        desktop = self.session.desktop
        route = WindowRoute.snapshot(desktop.frame, desktop.windows, None)
        self.assertIsNone(route.routing_context()["front_choice"])
        memory = self.models.memory()
        self.assertEqual(len(memory["workspace"]["windows"]), 22)
        self.assertIsNone(memory["workspace"]["focus"])
        self.assertNotIn(entries[20]["key"], str(memory))
        self.assertNotIn("hidden", str(memory))
        with self.assertRaises(ValidationError):
            Observation.model_validate(data | dict(additional_windows=[entries[1]]))

    async def test_selection_receipt_is_in_next_turn_and_never_confers_input_permission(self):
        self.routing["document"] = "select"
        self.outcomes = ["done", "done"]
        self.send("say", text="Select “North”")
        await self.until(lambda: len(self.actions()) == 1)
        self.assertEqual(self.actions()[0]["action"]["op"], "select_text")
        self.receipt(0, 120, info="Exact selection verified.")
        self.frame(2)
        await self.idle()
        self.routing["document"] = "bold_on"
        self.send("say", text="Make it bold")
        await self.until(lambda: len(self.actions()) == 2)
        memory = self.calls[-1][0]["session_memory"]
        self.assertIn("selection", memory["workspace"])
        self.assertEqual(memory["workspace"]["task_window"], "w0")
        self.assertEqual(
            memory["execution"]["recent_effects"][-1],
            {"op": "select_text", "result": "done", "readback": "selection verified"},
        )
        self.assertEqual(self.actions()[1]["action"]["op"], "style_text")
        self.receipt(1, 220, info="Style verified.")
        self.frame(3)
        await self.idle()
        self.assertNotIn("selection", self.models.memory()["workspace"])
        self.assertEqual(len(self.calls), 2)
        self.models._reasoning.sequence.assert_not_awaited()

    async def test_memory_change_retires_an_identical_speech_prediction(self):
        self.session.intents.delay = 0
        self.session.intents.prepare("Continue")
        await self.session.jobs["intent"]
        self.session.state.memory = "new context"
        self.session.state.history.append({"action": DOWN, "outcome": "done"})
        await self.session.intents.resolve_turn("Continue", "speech")
        self.assertEqual(len(self.calls), 2)
        previous, current = [state["session_memory"] for state, _, _ in self.calls]
        self.assertEqual(previous["execution"]["recent_effects"], [])
        self.assertEqual(current["conversation"]["context"], "new context")
        self.assertEqual(current["execution"]["recent_effects"], [{"op": "key", "result": "done"}])

    async def test_replan_receives_latest_memory_and_no_review_after_first_batch(self):
        self.routing["document"] = "pagedown"
        self.outcomes = ["plan", "done"]

        async def next_batch(state, image, publish, *, effort):
            self.assertEqual(image, "img2")
            self.assertEqual(
                state["session_memory"]["execution"]["recent_effects"][-1]["result"], "in_progress"
            )
            self.assertEqual(state["session_memory"]["workspace"]["viewport"], "pagedown")
            plan = ActionSequence.model_validate(dict(actions=[UP]))
            publish(plan.actions[0])
            return plan

        self.models._reasoning.sequence.side_effect = next_batch
        self.send("say", text="Move the viewport")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.until(lambda: len(self.actions()) == 2)
        self.receipt(1, 220)
        self.frame(3)
        await self.idle()
        self.assertEqual(self.models._reasoning.sequence.await_count, 1)
        self.assertEqual(len(self.calls), 3)

    async def test_cancelled_speculation_has_no_visible_or_memory_effect(self):
        async def held(*args):
            await self.release.wait()
            return await self.vote(*args)

        self.models._decision.ask.side_effect = held
        self.models._reasoning.sequence.side_effect = self.stream
        self.send("say", text="Go down then back up")
        await asyncio.wait_for(self.started.wait(), 1)
        self.send("takeover", serial=1)
        self.release.set()
        await self.session.close()
        self.assertFalse(self.session.history)
        self.assertFalse(self.session.spans)
        self.assertFalse([m for m in self.events if m["event"] in {"action", "reply", "question"}])

    async def test_receipt_with_unknown_delivery_discards_buffer_and_never_retries(self):
        self.release.set()
        self.models._reasoning.sequence.side_effect = self.stream
        self.send("say", text="Move the viewport")
        await self.until(lambda: len(self.actions()) == 1)
        self.send(
            "receipt",
            id=self.actions()[0]["id"],
            result="Input refused",
            reason="interrupted",
            delivery="unknown",
        )
        await self.idle()
        self.assertEqual(len(self.actions()), 1)
        self.assertEqual(len(self.calls), 1)
        self.assertTrue(self.session.spans[-1]["unconfirmed_operation"])
        self.assertFalse([m for m in self.events if m["event"] == "question"])

    def dialog_frame(self, seq, button, *, incomplete=False, target=A):
        from base64 import b64encode
        from io import BytesIO

        from PIL import Image

        pixels = BytesIO()
        Image.new("RGB", (320, 280), (seq * 30, 80, 20)).save(pixels, "PNG")
        self.send(
            "frame",
            app="com.apple.TextEdit",
            window="writer",
            seq=seq,
            image=b64encode(pixels.getvalue()).decode(),
            captured_at_ns=100 * seq,
            target=target,
            windows=[WINDOW | {"key": target}],
        )
        self.send(
            "controls",
            seq=seq,
            window="writer",
            incomplete=incomplete,
            items=[]
            if incomplete
            else [dict(role="AXButton", id=button, label="Continue", enabled=True, modal=True)],
        )

    async def dialog_reasoner(self, case):
        self.models.config.decision.images = False
        del self.models.select
        self.outcomes = []
        self.dialog_frame(2, B)
        self.sequence(dict(op="press", id=B), DOWN)
        self.send("say", text="Proceed through both steps to generate the preview")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 220)
        reviews = []
        target = "c" * 16

        async def resolve(state, questions, image, fmt):
            self.assertTrue(image)
            if "completion" in questions:
                self.assertEqual(set(questions["completion"]["criteria"]), {"plan", "done", "unknown"})
                self.assertEqual(image, self.session.desktop.frame.image)
                if case == "unknown":
                    return dict(completion="unknown")
                return dict(completion="done" if reviews else "plan")
            if "matches" in questions:
                reviews.append("compare")
                return dict(matches="yes", safe="allow")
            if "next_button" in questions:
                reviews.append("nominate")
                return dict(next_button="b0", after_press="admin" if case == "protected" else "inspect")
            self.assertEqual(set(questions), {"pick", "check_a0", "scope_a0"})
            self.assertEqual(image, self.session.desktop.frame.image)
            reviews.append("review")
            if case == "stale":
                self.dialog_frame(4, target)
            return dict(
                pick="a0",
                check_a0="deny" if case == "deny" else "allow",
                scope_a0="admin" if case == "admin" else "routine",
            )

        self.models._reasoning.resolve.side_effect = resolve
        self.dialog_frame(3, target)
        await self.until(lambda: len(self.actions()) == 2 or "work" not in self.session.jobs)
        if case == "unknown":
            self.assertEqual(reviews, [])
            self.assertEqual(self.models._reasoning.resolve.await_count, 1)
            self.assertEqual(len(self.actions()), 1)
            self.assertNotEqual(self.session.history[-1]["outcome"], "done")
            return
        self.assertEqual(reviews, ["compare", "nominate"] + ([] if case == "protected" else ["review"]))
        if case == "allow":
            self.assertEqual(len(self.actions()), 2)
            self.assertEqual(self.actions()[1]["action"], dict(op="press", id=target))
            self.receipt(1, 320)
            self.frame(4, focus=False)
            await self.until(lambda: "work" not in self.session.jobs)
            self.assertEqual(self.session.history[-1]["outcome"], "done")
        else:
            self.assertEqual(len(self.actions()), 1)
            self.assertNotEqual(self.session.history[-1]["outcome"], "done")

    async def test_dialog_reasoner_review(self):
        await self.dialog_reasoner("allow")

    async def test_dialog_reasoner_inconclusive_completion(self):
        await self.dialog_reasoner("unknown")

    async def test_dialog_reasoner_denial(self):
        await self.dialog_reasoner("deny")

    async def test_dialog_reasoner_protected_nomination(self):
        await self.dialog_reasoner("protected")

    async def test_dialog_reasoner_protected_scope(self):
        await self.dialog_reasoner("admin")

    async def test_dialog_reasoner_stale_review(self):
        await self.dialog_reasoner("stale")

    async def dialog_rescan(self, replacement):
        self.dialog_frame(2, B)
        button = dict(role="AXButton", id=B, label="Continue", enabled=True, modal=True)
        cancel = button | dict(id="c" * 16, label="Cancel")
        self.send("controls", seq=2, window="writer", items=[button, cancel])

        async def rescan():
            other = cancel | dict(id="d" * 16) if replacement else cancel
            self.send("controls", seq=2, window="writer", items=[other, button])

        self.session.desktop.before_input = rescan
        self.sequence(dict(op="press", id=B))
        self.send("say", text="Press Continue")
        await self.until(lambda: self.actions() or "work" not in self.session.jobs)
        self.assertEqual(len(self.actions()), 0 if replacement else 1)
        if not replacement:
            self.assertEqual(self.actions()[0]["action"], dict(op="press", id=B))
            self.receipt(0, 220)
            self.frame(3, focus=False)
            await self.idle()

    async def test_dialog_rescan_reordered(self):
        await self.dialog_rescan(False)

    async def test_dialog_rescan_replaced_peer(self):
        await self.dialog_rescan(True)

    async def planned_dialog(self, case, *, fresh=False, distinct=False):
        del self.models.select
        self.outcomes = ["plan", "done"]
        self.dialog_frame(2, B)
        self.sequence(dict(op="press", id=B), DOWN)
        self.send("say", text="Complete both preview steps using the current settings")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 220)
        target = "c" * 16
        rebuilt = "d" * 16
        votes = []

        async def reason(state, image, **kwargs):
            self.assertEqual(image, self.session.desktop.frame.image)
            self.assertTrue(state["verify_outcome"])
            candidates = [target, rebuilt] if distinct else [target]
            self.assertEqual(state["new_buttons"], candidates)
            self.assertEqual(set(state["available_ops"]), {"press", "ask", "fail", "done"})
            self.assertEqual([c["id"] for c in state["controls"] if c["role"] == "AXButton"], candidates)
            self.assertNotIn(B, json.dumps(state))
            if fresh and not distinct:
                self.assertNotIn(rebuilt, json.dumps(state))
            votes.append("plan")
            if case == "stale":
                self.dialog_frame(4, target)
            chosen = {"consumed": B, "repeat": rebuilt}.get(case, target)
            return Plan(alternatives=[dict(op="press", id=chosen)])

        async def review(state, questions, image="", fmt="jpg"):
            if "matches" in questions:
                votes.append("compare")
                return dict(
                    matches="no" if fresh and not distinct else "yes",
                    safe="deny" if case == "veto" else "allow",
                )
            if "pick" in questions:
                self.assertEqual(set(questions), {"pick", "check_a0", "scope_a0"})
                self.assertEqual(image, self.session.desktop.frame.image)
                votes.append("review")
                return dict(
                    pick="a0",
                    check_a0="deny" if case == "deny" else "allow",
                    scope_a0="purchase" if case == "protected" else "routine",
                )
            return await self.vote(state, questions, image, fmt)

        self.models._decision.ask.side_effect = review
        self.models._reasoning.reason.side_effect = reason
        self.dialog_frame(3, target)
        self.send(
            "controls",
            seq=3,
            window="writer",
            items=[
                dict(
                    role="AXButton",
                    id=target,
                    label="Apply" if fresh else "Continue",
                    enabled=True,
                    modal=True,
                ),
                dict(role="AXButton", id=rebuilt, label="Continue", enabled=True, modal=True)
                if fresh
                else dict(role="AXFocusedField", id=rebuilt, label="Layout", enabled=True, modal=True),
            ],
        )
        await self.until(lambda: len(self.actions()) == 2 or "work" not in self.session.jobs)
        expected = ["compare"]
        if case != "veto":
            expected.append("plan")
            if case not in {"stale", "consumed", "repeat"}:
                expected.append("review")
        self.assertEqual(votes, expected)
        if case == "allow":
            self.assertEqual(len(self.actions()), 2)
            self.assertEqual(self.actions()[1]["action"], dict(op="press", id=target))
            self.receipt(1, 320)
            self.frame(4, focus=False)
            await self.until(lambda: "work" not in self.session.jobs)
            self.assertEqual(self.session.history[-1]["outcome"], "done")
        else:
            self.assertEqual(len(self.actions()), 1)
            self.assertNotEqual(self.session.history[-1]["outcome"], "done")
        self.models._reasoning.sequence.assert_awaited_once()

    async def test_dialog_focused_field_review(self):
        await self.planned_dialog("allow")

    async def test_dialog_focused_field_consumed_button(self):
        await self.planned_dialog("consumed")

    async def test_dialog_focused_field_stale_plan(self):
        await self.planned_dialog("stale")

    async def test_dialog_focused_field_denied(self):
        await self.planned_dialog("deny")

    async def test_dialog_focused_field_protected(self):
        await self.planned_dialog("protected")

    async def test_dialog_plans_new_button_after_rejecting_repeated_label(self):
        await self.planned_dialog("allow", fresh=True)

    async def test_dialog_rejected_label_is_not_a_fresh_target(self):
        await self.planned_dialog("repeat", fresh=True)

    async def test_dialog_new_button_does_not_override_comparison_veto(self):
        await self.planned_dialog("veto", fresh=True)

    async def test_dialog_new_button_requires_independent_review(self):
        await self.planned_dialog("deny", fresh=True)

    async def test_dialog_new_button_plan_expires_on_repaint(self):
        await self.planned_dialog("stale", fresh=True)

    async def test_dialog_new_button_remains_available_alongside_distinct_label(self):
        await self.planned_dialog("allow", fresh=True, distinct=True)

    async def dialog_run(self, case):
        self.outcomes = ["done"] if case == "gesture" else ["plan", "done"]
        next_id = B if case == "repeat" else "c" * 16
        self.dialog_frame(2, B)
        self.sequence(dict(op="press", id=B), DOWN)
        self.send("say", text="Proceed through both steps to generate the preview")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 220)
        decisions = []

        async def review(state, questions, image="", fmt="jpg"):
            if "matches" in questions:
                decisions.append("compare")
                return dict(
                    matches="no" if case == "validation" and decisions.count("compare") == 2 else "yes",
                    safe="allow",
                )
            if "next_button" in questions:
                decisions.append("nominate")
                count = decisions.count("nominate")
                if count == 1 and case != "stable":
                    self.dialog_frame(
                        4,
                        "d" * 16 if case == "replacement" else next_id,
                        incomplete=case == "incomplete",
                        target=B if case == "switch" else A,
                    )
                    if case == "double":
                        self.dialog_frame(5, next_id)
                if count == 2 and case == "late":

                    async def repaint_before_input():
                        self.dialog_frame(5, next_id)

                    self.session.desktop.before_input = repaint_before_input
                if count == 2 and case == "repaint":
                    self.dialog_frame(5, next_id)
                return dict(
                    next_button="b0",
                    after_press="inspect",
                    scope_b0="routine",
                    check_b0="deny" if case == "denied" else "allow",
                )
            return await self.vote(state, questions, image, fmt)

        self.models._decision.ask.side_effect = review
        self.dialog_frame(3, next_id)
        await self.until(lambda: len(self.actions()) == 2 or "work" not in self.session.jobs)
        if case in {"valid", "stable"}:
            self.assertEqual(len(self.actions()), 2)
            self.assertEqual(self.actions()[1]["action"], dict(op="press", id=next_id))
            self.receipt(1, 420)
            self.frame(6, focus=False)
            await self.idle()
        else:
            self.assertEqual(len(self.actions()), 1)
            if case == "gesture":
                self.assertEqual(self.session.history[-1]["outcome"], "done")
            else:
                self.assertNotEqual(self.session.history[-1]["outcome"], "done")
        self.assertEqual(self.models._reasoning.sequence.await_count, 1)
        return decisions

    async def test_stream_dialog_completed_gesture_needs_no_new_nomination(self):
        self.assertEqual(await self.dialog_run("gesture"), [])

    async def test_stream_dialog_rechecks_both_votes(self):
        self.assertEqual(await self.dialog_run("valid"), ["compare", "nominate"] * 2)
        self.metric.assert_any_call("dialog_rebound", 1)

    async def test_stream_dialog_cannot_reissue_the_same_button(self):
        self.assertEqual(await self.dialog_run("repeat"), [])

    async def test_stream_dialog_final_input_fence_rejects_late_change(self):
        self.assertEqual(await self.dialog_run("late"), ["compare", "nominate"] * 2)

    async def test_stream_dialog_stable_stage(self):
        self.assertEqual(await self.dialog_run("stable"), ["compare", "nominate"])

    async def test_stream_dialog_validation(self):
        self.assertEqual(await self.dialog_run("validation"), ["compare", "nominate", "compare"])

    async def test_stream_dialog_stops_on_another_repaint(self):
        self.assertEqual(await self.dialog_run("repaint"), ["compare", "nominate"] * 2)

    async def test_stream_dialog_two_paints_during_one_vote(self):
        self.assertEqual(await self.dialog_run("double"), ["compare", "nominate"])

    async def test_stream_dialog_replaced_control(self):
        self.assertEqual(await self.dialog_run("replacement"), ["compare", "nominate"])

    async def test_stream_dialog_incomplete_scan(self):
        self.assertEqual(await self.dialog_run("incomplete"), ["compare", "nominate"])

    async def test_stream_dialog_owner_change(self):
        self.assertEqual(await self.dialog_run("switch"), ["compare", "nominate"])

    async def test_stream_dialog_denial_survives_repaint(self):
        self.assertEqual(await self.dialog_run("denied"), ["compare", "nominate"])

    def sequence(self, *actions):
        async def stream(state, image, publish, *, effort):
            plan = ActionSequence.model_validate(dict(actions=list(actions)))
            for action in plan.actions:
                publish(action)
            return plan

        self.models._reasoning.sequence.side_effect = stream

    def form(self, seq, modal=False):
        self.send(
            "frame",
            app="com.google.Chrome",
            window="form",
            seq=seq,
            image=f"form{seq}",
            captured_at_ns=100 * seq,
            target=B,
            windows=[dict(key=B, name="Browser", front=True)],
        )
        self.send(
            "controls",
            window="form",
            seq=seq,
            service="other",
            items=[dict(id=A, role="AXEmptyField", label="Name", modal=modal)],
        )

    async def test_form_receipts_chain_without_paint_or_review(self):
        self.form(2)
        self.sequence(
            dict(op="click", button="left", x=0.3, y=0.3),
            dict(op="type", text="Oak"),
            dict(op="key", key="tab"),
            dict(op="type", text="Ash"),
        )
        self.send("say", text="Fill the two draft fields")
        for i, proof in enumerate(("type", "tab", "type", None)):
            await self.until(lambda i=i: len(self.actions()) == i + 1)
            item = self.actions()[i]
            self.assertEqual(item["seq"], 2)
            self.assertEqual(item.get("continue_from"), self.actions()[i - 1]["id"] if i else None)
            self.assertEqual(len(self.calls), 1)
            self.receipt(i, 210 + i, focus_verified=i == 0, next_input=proof)
        self.form(3)
        await self.idle()
        memory = self.calls[-1][0]["session_memory"]
        self.assertEqual(
            [s["result"] for s in memory["tasks"]["current"]["steps"]],
            ["field focused", "caret advanced", "field focused", "dispatched"],
        )
        self.assertNotIn(self.actions()[0]["id"], str(memory))
        self.assertEqual(len(self.calls), 2)
        self.assertEqual(self.models._reasoning.sequence.await_count, 1)

    async def test_no_field_continuation_on_click_ack_or_modal(self):
        self.form(2)
        self.sequence(dict(op="click", button="left", x=0.3, y=0.3), dict(op="type", text="Birch"))
        self.send("say", text="Complete the draft")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 210, focus_verified=True)
        self.form(3)
        await self.idle()
        self.assertEqual(len(self.actions()), 1)
        self.assertEqual(len(self.calls), 2)

    async def test_new_modal_retires_field_even_with_exact_receipt(self):
        self.form(2)
        self.sequence(dict(op="click", button="left", x=0.3, y=0.3), dict(op="type", text="Ash"))
        self.send("say", text="Complete the draft")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 210, focus_verified=True, next_input="type")
        self.form(3, modal=True)
        await self.idle()
        self.assertEqual(len(self.actions()), 1)
        self.assertEqual(set(self.calls[-1][1]["completion"]["criteria"]), {"done", "plan", "unknown"})

    async def test_posted_tab_may_not_authorize_a_different_key(self):
        self.form(2)
        self.sequence(dict(op="type", text="A"), dict(op="key", key="tab", modifiers=["shift"]))
        self.send("say", text="Move back after the draft")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 210, next_input="tab")
        self.form(3)
        await self.idle()
        self.assertEqual(len(self.actions()), 1)

    async def test_exact_insertion_needs_neither_pixels_nor_a_completion_provider(self):
        self.routing["document"] = "literal0"
        self.outcomes = []
        self.send("say", text="Insert “North”")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120, info="Insertion verified.")
        await self.idle()
        self.assertEqual(len(self.calls), 1)
        self.assertEqual(self.models.memory()["tasks"]["recent"][0]["result"], "done")
        self.metric.assert_any_call("stream_native_completed", 1)

    async def test_dispatch_alone_never_finishes_a_direct_edit(self):
        self.routing["document"] = "literal0"
        self.outcomes = ["unknown"]
        self.send("say", text="Insert “North”")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.idle()
        self.assertEqual(len(self.calls), 2)
        task = self.models.memory()["tasks"]["recent"][0]
        self.assertTrue(task["unconfirmed_operation"])
        self.assertEqual(task["result"], "uncertain")

    async def test_completion_can_insert_select_and_format_without_replanning(self):
        self.sequence(DOWN)
        self.outcomes = ["literal0", "select", "bold_on", "done"]
        self.send("say", text="On the next screen insert “River” and make it bold")
        for i, (op, info) in enumerate(
            (
                ("key", ""),
                ("type", "Insertion verified."),
                ("select_text", "Exact selection verified."),
                ("style_text", "Style verified."),
            )
        ):
            await self.until(lambda i=i: len(self.actions()) == i + 1)
            item = self.actions()[i]
            self.assertEqual(item["action"]["op"], op)
            self.assertEqual(item["document_focus"], B)
            self.receipt(i, i * 100 + 120, info=info)
            self.frame(i + 2)
        await self.idle()
        self.assertEqual(self.models._reasoning.sequence.await_count, 1)
        self.assertEqual(len(self.calls), 5)
        self.assertNotIn("literal0", self.calls[2][1]["completion"]["criteria"])
        self.assertEqual(self.actions()[3]["action"]["style"], "bold")

    async def test_exact_insert_selection_style_batch_uses_one_paint(self):
        self.sequence(
            dict(op="type", text="April"),
            dict(op="select_text", text="April"),
            dict(op="style_text", style="italic", enabled=True),
        )
        self.send("say", text="Write “April” in italics")
        for i, info in enumerate(
            ("Insertion verified.", "Exact selection verified.", "Style verified.")
        ):
            await self.until(lambda i=i: len(self.actions()) == i + 1)
            self.assertEqual(self.actions()[i]["seq"], 1)
            self.assertEqual(len(self.calls), 1)
            self.receipt(i, 120 + i, info=info)
        self.frame(2)
        await self.idle()
        self.assertEqual(len(self.calls), 2)

    async def test_completion_for_scroll_uses_latest_viewport_and_no_new_plan(self):
        self.routing["document"] = "pagedown"
        self.outcomes = ["scroll_up_4", "done"]
        self.send("say", text="Adjust the viewport")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.until(lambda: len(self.actions()) == 2)
        self.assertEqual(self.actions()[1]["action"], dict(op="scroll", x=0.5, y=0.5, lines=4))
        self.receipt(1, 220)
        self.frame(3)
        await self.idle()
        self.assertEqual(self.calls[-1][0]["session_memory"]["workspace"]["viewport"], 4)
        self.models._reasoning.sequence.assert_not_awaited()

    async def test_completion_shortcut_expires_with_the_workspace(self):
        self.routing["document"] = "pagedown"
        self.outcomes = ["k0"]

        async def vote(state, questions, *args):
            result = await self.vote(state, questions, *args)
            if "completion" in questions:
                self.send("controls", seq=2, window="writer", items=[])
            return result

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Continue in this workspace")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2, focus=False)
        self.send("controls", seq=2, window="writer", shortcut_scope="drawing", items=[])
        await self.idle()
        self.assertIn("k0", self.calls[-1][1]["completion"]["criteria"])
        self.assertEqual(len(self.actions()), 1)

    async def test_interrupted_request_retains_uncertain_state_without_replaying(self):
        self.routing["document"] = "pagedown"
        self.send("say", text="Move one screen")
        await self.until(lambda: len(self.actions()) == 1)
        self.send("takeover", serial=1)
        await asyncio.sleep(0)
        self.receipt(0, 120)
        self.frame(2)
        task = self.models.memory()["tasks"]["recent"][0]
        self.assertTrue(task["unconfirmed_operation"])
        self.assertEqual(task["result"], "interrupted")
        self.assertEqual(len(self.actions()), 1)
        self.session.shutdown()
        self.assertFalse(self.models.memory()["tasks"])

    async def test_only_nominated_task_enters_reasoning_even_after_intervening_work(self):
        self.routing["document"] = "pagedown"
        self.outcomes = ["done", "done", "done"]
        for i, text in enumerate(("First goal", "Second unrelated goal")):
            self.send("say", text=text)
            await self.until(lambda i=i: len(self.actions()) == i + 1)
            self.receipt(i, 120 + 100 * i)
            self.frame(i + 2)
            await self.idle()
        first = self.models.memory()["tasks"]["recent"][1]["id"]
        self.routing.update(look_back=first, document="plan")
        self.sequence(UP)
        self.send("say", text="Go back to the earlier request")
        await self.until(lambda: len(self.actions()) == 3)
        state = self.models._reasoning.sequence.await_args.args[0]
        self.assertIn(first, self.calls[-1][1]["look_back"]["criteria"])
        self.assertEqual(state["session_memory"]["tasks"]["look_back"]["request"], "First goal")
        self.assertNotIn("Second unrelated goal", str(state))
        self.assertNotIn(self.actions()[0]["id"], str(state))
        self.receipt(2, 320)
        self.frame(4)
        await self.idle()

    async def test_resolve_earlier_window_to_fresh_control_after_switch(self):
        self.routing["document"] = "pagedown"
        self.outcomes = ["done", "done"]
        self.send("say", text="Read further in the document")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.idle()
        task = self.models.memory()["tasks"]["recent"][0]["id"]
        self.send(
            "frame",
            app="com.apple.Preview",
            window="preview",
            seq=3,
            image="preview",
            captured_at_ns=300,
            target=B,
            windows=[dict(key=B, name="Preview", front=True), WINDOW | {"front": False}],
        )
        self.send(
            "controls",
            seq=3,
            window="preview",
            items=[dict(role="AXButton", id=B, label="Close", window_action="close")],
        )
        self.routing.update(
            look_back=task, window="w1", routing="window", window_action="close", document="plan"
        )
        self.send("say", text="Close that earlier window")
        await self.until(lambda: any(e["event"] == "target_window" for e in self.events))
        switch = next(e for e in self.events if e["event"] == "target_window")
        self.assertEqual(switch["key"], A)
        self.assertTrue(switch["present"])
        self.assertEqual(len(self.actions()), 1)
        self.send("receipt", id=switch["id"], result="ok")
        self.frame(4, focus=False)
        self.send(
            "controls",
            seq=4,
            window="writer",
            items=[dict(role="AXButton", id="c" * 16, label="Close", window_action="close")],
        )
        await self.until(lambda: len(self.actions()) == 2)
        self.assertEqual(self.actions()[1]["action"], dict(op="press", id="c" * 16))
        self.receipt(1, 420)
        self.form(5)
        await self.idle()
        self.models._reasoning.sequence.assert_not_awaited()

    async def test_old_task_with_missing_window_does_not_land_on_similarly_named_window(self):
        self.routing["document"] = "pagedown"
        self.send("say", text="Check this writer")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.idle()
        key = self.models.memory()["tasks"]["recent"][0]["id"]
        self.send(
            "frame",
            seq=3,
            window="other",
            app="com.apple.TextEdit",
            image="other",
            target=B,
            windows=[dict(key=B, name="Writer", front=True)],
            captured_at_ns=300,
        )
        self.send(
            "controls",
            seq=3,
            window="other",
            items=[dict(role="AXButton", id=B, label="Close", window_action="close")],
        )
        self.routing.update(look_back=key, window="w0", routing="window", window_action="close")
        self.send("say", text="Close that one")
        await self.idle()
        self.assertEqual(len(self.actions()), 1)
        self.assertFalse([m for m in self.events if m["event"] in {"target_window", "question"}])
        self.assertIsNone(self.models.memory()["tasks"]["recent"][1]["window"])

    async def test_look_back_abstention_never_needs_a_separate_call_or_leaks_into_new_task(self):
        self.routing["document"] = "pagedown"
        self.outcomes = ["done", "done"]
        self.send("say", text="Older document request")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.idle()

        async def abstain(*args):
            result = await self.vote(*args)
            result.pop("look_back", None)
            return result

        self.models._decision.ask.side_effect = abstain
        self.routing.update(document="plan")
        self.sequence(UP)
        self.send("say", text="An independent request")
        await self.until(lambda: len(self.actions()) == 2)
        self.assertNotIn(
            "Older document request", str(self.models._reasoning.sequence.await_args.args[0])
        )
        self.receipt(1, 220)
        self.frame(3)
        await self.idle()
        self.assertEqual(len(self.calls), 4)

    async def test_history_folds_details_keeps_incomplete_effect_and_has_a_fixed_limit(self):
        tasks = self.session.state.tasks
        tasks.start(100, "Prepare a draft", "new", None)
        tasks.record({"op": "press", "id": A}, "dispatched")
        tasks.end(100, "awaiting_details")
        tasks.start(101, "New subject", "t100", {"request": "Prepare a draft"})
        tasks.active.remaining = "Finish the draft"
        tasks.end(101, "interrupted", uncertain=True)
        recent = self.models.memory()["tasks"]["recent"]
        self.assertEqual(len(recent), 1)
        self.assertEqual(recent[0]["request"], "Prepare a draft")
        self.assertEqual(recent[0]["details"], ["New subject"])
        self.assertEqual(recent[0]["remaining"], "Finish the draft")
        self.assertTrue(recent[0]["unconfirmed_operation"])
        self.assertNotIn(A, str(recent))
        for turn in range(102, 114):
            tasks.start(turn, str(turn), "new", None)
            tasks.end(turn, "done")
        self.assertEqual(len(tasks.recent), 8)
        self.assertIsNone(tasks.find("t101"))

    async def test_completion_provider_outage_does_not_replay_the_batch(self):
        self.sequence(DOWN)

        async def unavailable(state, questions, *args):
            if "completion" in questions:
                raise TimeoutError
            return await self.vote(state, questions, *args)

        self.models._decision.ask.side_effect = unavailable
        self.send("say", text="Move one screen")
        await self.until(lambda: len(self.actions()) == 1)
        self.receipt(0, 120)
        self.frame(2)
        await self.idle()
        self.assertEqual(len(self.actions()), 1)
        self.assertEqual(self.models._reasoning.sequence.await_count, 1)
        self.assertTrue(self.models.memory()["tasks"]["recent"][0]["unconfirmed_operation"])
        self.metric.assert_any_call("goal_completion_pending", 1)
