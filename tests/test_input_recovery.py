"""Offline desktop replays. No live providers, capture or host input."""

import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from doppio.adapters.desktop import NativeDesktop
from doppio.core.workflows.outcomes import TurnGoal
from doppio.domain.actions import Plan, Press
from doppio.domain.decisions import Rejected, UnverifiedReaction, ViewNotPosted
from doppio.domain.events import Controls, Receipt
from doppio.runtime import Session
from tests.test_backend import config, plan
from tests.test_window_routing import WINDOWS, A, B, C, frame

BUTTON = dict(id="c" * 16, role="AXButton", label="Next")
COVERED = dict(BUTTON, id="d" * 16)
OTHER_FRONT = (
    WINDOWS[1].model_copy(update={"front": True}),
    WINDOWS[0].model_copy(update={"front": False}),
)


class RepaintTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.emitted = []
        self.outcome = dict(result="ok")

        def acknowledge(event, **fields):
            self.emitted.append(fields)
            self.desktop.receive(Receipt(event="receipt", epoch=1, id=fields["id"], **self.outcome))

        self.desktop = NativeDesktop(acknowledge, Mock(), Mock(), lambda: True)

    def labels(self, seq, *items):
        self.desktop.labels(
            Controls(event="controls", epoch=1, window="window-" + A, seq=seq, items=list(items))
        )

    async def test_navigation_rechecks_evidence_after_speech_without_waiting_for_pixels(self):
        origin = dict(BUTTON, role="AXFocusedField", tab_origin=True)
        action = dict(op="key", key="tab", modifiers=[], origin=origin["id"])

        def observe(seq, clock):
            self.desktop.observe(frame(seq).model_copy(update={"captured_at_ns": clock}))

        async def change(case, seq):
            if case == "surface":
                self.desktop.observe(frame(seq, B))
                seq += 1
            if case == "old_copy":
                self.desktop.observe(
                    frame(seq).model_copy(
                        update={"captured_at_ns": 8, "image": self.desktop.frame.image}
                    )
                )
            else:
                observe(seq, 8 if case == "clock" else 20)
            if case == "pending":
                return
            if case == "incomplete":
                self.desktop.labels(
                    Controls(
                        event="controls",
                        epoch=1,
                        window="window-" + A,
                        seq=seq,
                        items=[],
                        incomplete=True,
                    )
                )
                seq += 1
                observe(seq, 30)
            if case == "scope":
                self.labels(seq, origin, COVERED)
            else:
                self.labels(seq, dict(origin, tab_origin=case != "focus"))

        for i, case in enumerate(
            (
                "fresh",
                "pending",
                "incomplete",
                "focus",
                "scope",
                "surface",
                "clock",
                "old_copy",
                "expired",
            )
        ):
            with self.subTest(case=case):
                start = i * 4 + 1
                observe(start, 10)
                self.labels(start, origin)
                original = self.desktop.frame
                self.emitted.clear()
                self.desktop.before_input = lambda case=case, seq=start + 1: change(case, seq)
                if case == "expired":
                    original = replace(original, received=original.received - 13)
                with patch.object(
                    self.desktop, "_reviewed_frame", side_effect=AssertionError("unexpected wait")
                ):
                    if case == "fresh":
                        await self.desktop.dispatch(action, original, routine=True)
                        self.assertEqual([p["seq"] for p in self.emitted], [start + 1])
                    else:
                        with self.assertRaises(Rejected):
                            await self.desktop.dispatch(action, original, routine=True)
                        self.assertFalse(self.emitted)

    async def test_unchanged_named_target_survives_unrelated_animation(self):
        for op in ("press", "fill"):
            with self.subTest(op=op):
                item = BUTTON if op == "press" else dict(BUTTON, role="AXEmptyField")
                start = 1 if op == "press" else 3
                self.desktop.observe(frame(start))
                self.labels(start, item)
                reviewed = self.desktop.frame
                self.desktop.observe(frame(start + 1))
                self.labels(start + 1, item)
                action = (
                    dict(op="press", id=item["id"])
                    if op == "press"
                    else dict(op="fill", fields=[dict(id=item["id"], text="x")])
                )
                with patch("doppio.adapters.desktop._TYPING_SETTLE_SECONDS", 0):
                    await self.desktop.dispatch(action, reviewed, routine=True)
        self.assertEqual([e["seq"] for e in self.emitted], [2, 4])

    async def test_scan_after_repaint_can_finish_the_review_without_another_image(self):
        self.desktop.observe(frame(1))
        self.labels(1, BUTTON)
        original = self.desktop.frame
        self.desktop.observe(frame(2))
        pending = asyncio.create_task(
            self.desktop.dispatch(dict(op="press", id=BUTTON["id"]), original, routine=True)
        )
        await asyncio.sleep(0)
        self.assertFalse(self.emitted)
        self.labels(2, BUTTON)
        await asyncio.wait_for(pending, 0.2)
        self.assertEqual(len(self.emitted), 1)

    async def test_changed_button_during_speech_hold_retires_repaint_review(self):
        ready = asyncio.Event()
        ready.set()
        self.desktop.before_input = ready.wait
        self.desktop.observe(frame(1))
        self.labels(1, BUTTON)
        reviewed = self.desktop.frame
        self.desktop.observe(frame(2))
        pending = asyncio.create_task(
            self.desktop.dispatch(dict(op="press", id=BUTTON["id"]), reviewed, routine=True)
        )
        await asyncio.sleep(0)
        ready.clear()
        self.labels(2, BUTTON)
        await asyncio.sleep(0)
        self.assertFalse(self.emitted)
        ready.set()
        self.labels(2, COVERED)
        with self.assertRaises(Rejected):
            await asyncio.wait_for(pending, 0.2)
        self.assertFalse(self.emitted)

    async def test_incomplete_scan_retires_review_even_if_the_same_button_returns(self):
        self.desktop.observe(frame(1))
        self.labels(1, BUTTON)
        reviewed = self.desktop.frame
        action = dict(op="press", id=BUTTON["id"])
        self.desktop.observe(frame(2))
        pending = asyncio.create_task(self.desktop.dispatch(action, reviewed, routine=True))
        await asyncio.sleep(0)
        self.desktop.labels(
            Controls(event="controls", epoch=1, window=reviewed.window, seq=2, items=[], incomplete=True)
        )
        self.assertFalse(self.desktop.frame.bindings)
        self.desktop.observe(frame(3))
        self.labels(3, BUTTON)
        with self.assertRaises(Rejected):
            await asyncio.wait_for(pending, 0.2)
        self.assertFalse(self.emitted)
        await self.desktop.dispatch(action, self.desktop.frame, routine=True)
        self.assertEqual([e["seq"] for e in self.emitted], [3])

    def test_rebinding_an_outcome_retires_visual_proofs_but_keeps_replay_protection(self):
        goal = TurnGoal(scope="outcome")
        self.desktop.observe(frame(1))
        before = self.desktop.frame
        goal.issued(Press(op="press", id=BUTTON["id"]), self.desktop, [BUTTON])
        self.desktop.observe(frame(2))
        goal.observed(before, self.desktop.frame, self.desktop)
        deadline = goal.deadline
        goal.distinct = COVERED["id"], goal.settled
        self.desktop.observe(
            frame(3, A, foreground=False, windows=OTHER_FRONT).model_copy(
                update=dict(rebound_from=A, binding_turn=1)
            )
        )
        goal.rebind(self.desktop.frame, [dict(COVERED, label=" NEXT ")])
        self.assertEqual(goal.deadline, deadline)
        self.assertIsNone(goal.origin)
        self.assertIsNone(goal.settled)
        self.assertIsNone(goal.distinct)
        with self.assertRaises(UnverifiedReaction):
            goal.check_replay(Press(op="press", id=COVERED["id"]))

    async def test_changed_disabled_ambiguous_and_modal_controls_do_not_rebind(self):
        self.desktop.observe(frame(1))
        self.labels(1, BUTTON)
        first = self.desktop.frame
        for seq, items in enumerate(
            (
                [COVERED],
                [dict(BUTTON, enabled=False)],
                [dict(BUTTON, modal=True)],
                [dict(BUTTON, label="Other")],
                [BUTTON, COVERED],
                [BUTTON, BUTTON],
                [dict(BUTTON, role="AXLink")],
                [],
            ),
            start=2,
        ):
            with self.subTest(seq=seq), patch("doppio.adapters.desktop._TYPING_SETTLE_SECONDS", 0):
                self.desktop.observe(frame(seq))
                self.labels(seq, *items)
                with self.assertRaises(ViewNotPosted):
                    await self.desktop.dispatch(dict(op="press", id=BUTTON["id"]), first, routine=True)
        self.assertFalse(self.emitted)

    async def test_partial_and_unknown_delivery_are_never_preflight(self):
        self.desktop.observe(frame(1))
        for delivery in ("started", "unknown"):
            self.outcome = dict(result="Input refused", reason="foreground", delivery=delivery)
            with self.assertRaises(UnverifiedReaction):
                await self.desktop.dispatch(dict(op="key", key="tab"), self.desktop.frame, routine=True)
        self.assertEqual(len(self.emitted), 2)

    async def test_old_generic_field_error_is_not_evidence_of_zero_input(self):
        self.desktop.observe(frame(1).model_copy(update=dict(app="com.google.Chrome")))
        self.outcome = dict(result="View changed before dispatch")
        with self.assertRaises(Rejected) as error:
            await self.desktop.dispatch(
                dict(op="insert", id=A, text="x"), self.desktop.frame, routine=True
            )
        self.assertNotIsInstance(error.exception, ViewNotPosted)

    def test_refusal_fields_must_agree(self):
        refusal = dict(
            event="receipt",
            id="proposal",
            epoch=1,
            result="Input refused",
            reason="foreground",
            delivery="none",
        )
        for change in (
            dict(reason=None),
            dict(delivery=None),
            dict(posted_at_ns=9),
            dict(focus_verified=True),
            dict(completed_fields=1),
            dict(result="ok"),
        ):
            with self.subTest(change=change), self.assertRaises(ValidationError):
                Receipt.model_validate(refusal | change)

    async def test_partial_form_reports_the_verified_count_and_stops(self):
        self.desktop.observe(frame(1))
        self.outcome = dict(
            result="Input refused", reason="interrupted", delivery="started", completed_fields=1
        )
        with self.assertRaisesRegex(Rejected, "Verified 1 of 2 fields"):
            await self.desktop.dispatch(
                dict(op="fill", fields=[dict(id=A, text="x"), dict(id=B, text="y")]),
                self.desktop.frame,
                routine=True,
            )
        self.assertEqual(len(self.emitted), 1)

    def test_transition_cannot_bridge_an_unrelated_binding_or_turn(self):
        self.desktop.observe(frame(1))
        first = self.desktop.frame
        self.desktop.observe(
            frame(2, A, foreground=False, windows=OTHER_FRONT).model_copy(
                update=dict(rebound_from=A, binding_turn=7)
            )
        )
        self.assertTrue(self.desktop.frame.rebound(first, 7))
        self.assertFalse(self.desktop.frame.rebound(first, 8))
        self.desktop.observe(frame(3, B, windows=OTHER_FRONT))
        self.desktop.observe(frame(4, A, foreground=False, windows=OTHER_FRONT))
        self.assertFalse(self.desktop.frame.rebound(first, 7))

    async def test_named_insertion_keeps_the_snapshot_with_the_original_caret(self):
        for seq in (1, 2):
            self.desktop.observe(frame(seq).model_copy(update=dict(app="com.google.Chrome")))
            self.labels(seq, dict(BUTTON, role="AXInsertField"))
            if seq == 1:
                first = self.desktop.frame
        await self.desktop.dispatch(dict(op="insert", id=BUTTON["id"], text="x"), first, routine=True)
        self.assertEqual([e["seq"] for e in self.emitted], [1])


class InputRecoveryTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.ask.return_value = dict(
            intent="command", routing="general", window="w0", visibility="prefer"
        )

        def select(p, *_):
            p._routine = p.alternatives[0]
            return p._routine

        self.models.select.side_effect = select
        self.events = []
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, continuous=True, apps=["preview"])
        self.observe(1, True, BUTTON)

    def send(self, event, **fields):
        self.session.accept(dict(event=event, epoch=1, **fields))

    def observe(self, seq, front, *items):
        view = frame(seq, A, foreground=front, windows=WINDOWS if front else OTHER_FRONT)
        if (
            self.session.frame
            and self.session.frame.foreground != front
            and not front
            and "work" in self.session.jobs
        ):
            view = view.model_copy(update=dict(rebound_from=A, binding_turn=self.session.turn))
        self.session.accept(view)
        self.send("controls", seq=seq, window="window-" + A, items=list(items))

    def emitted(self, event):
        return [e for e in self.events if e["event"] == event]

    async def drain(self):
        for _ in range(25):
            await asyncio.sleep(0)

    async def test_speech_during_repaint_holds_the_revalidated_press_until_final(self):
        self.models.config.runtime.speech_interruption = "selective"
        self.models.ask.return_value = {"interruption": "backchannel"}
        reviewed = self.session.frame
        self.session.accept(frame(2))
        action = dict(op="press", id=BUTTON["id"])
        work = self.session.start("work", self.session.desktop.dispatch(action, reviewed, routine=True))
        await self.drain()

        self.session.heard("start", "")
        self.send("controls", seq=2, window=reviewed.window, items=[BUTTON])
        await self.drain()
        self.assertFalse(self.emitted("action"))

        self.session.heard("final", "mm hmm")
        await self.drain()
        (press,) = self.emitted("action")
        self.assertEqual((press["action"], press["seq"]), (action, 2))
        self.send("receipt", id=press["id"], result="ok")
        await work

    async def test_bound_window_can_become_covered_during_control_discovery(self):
        app = "com.google.Chrome"
        self.session.accept(frame(2).model_copy(update={"app": app}))
        self.models.reason.return_value = plan("press", id=COVERED["id"])
        self.send("say", text="Advance one page")
        await self.drain()
        self.models.reason.assert_not_awaited()
        view = frame(3, A, foreground=False, windows=OTHER_FRONT)
        self.session.accept(
            view.model_copy(
                update={
                    "app": app,
                    "rebound_from": A,
                    "binding_turn": self.session.turn,
                }
            )
        )
        self.send("controls", seq=3, window=view.window, items=[COVERED])
        await self.drain()
        (action,) = self.emitted("action")
        self.assertEqual((action["seq"], action["action"]["id"]), (3, COVERED["id"]))
        self.assertTrue(self.models.reason.await_args.args[0]["background"])
        self.send("receipt", id=action["id"], result="ok")
        await self.drain()
        self.assertFalse(self.emitted("error"))

    async def test_shared_mac_focus_switch_during_plan_uses_new_background_control(self):
        def reason(state, image, **kwargs):
            if self.models.reason.await_count == 1:
                self.observe(2, False, COVERED)
                return plan("press", id=BUTTON["id"])
            return plan("press", id=COVERED["id"])

        self.models.reason.side_effect = reason
        self.send("say", text="Advance one page")
        await self.drain()
        self.assertEqual([a["action"]["id"] for a in self.emitted("action")], [COVERED["id"]])
        self.assertFalse(self.emitted("target_window"))
        self.assertTrue(self.models.reason.await_args.args[0]["background"])
        self.send("receipt", id=self.emitted("action")[0]["id"], result="ok")
        await self.drain()
        self.assertFalse(self.emitted("error"))
        self.assertEqual(len(self.session.history), 1)

    async def test_handoff_raises_covered_target_then_reviews_fresh_pixels(self):
        self.models.ask.return_value["visibility"] = "present"

        def reason(state, image, **kwargs):
            if self.models.reason.await_count == 1:
                self.observe(2, False)
            return plan("key", key="tab")

        self.models.reason.side_effect = reason
        self.session.submit("Advance to the next field", "speech")
        await self.drain()
        self.assertEqual([w["key"] for w in self.emitted("target_window")], [A])
        switch = self.emitted("target_window")[0]
        self.assertTrue(switch["present"])
        self.assertFalse(self.emitted("action"))
        self.send("receipt", id=switch["id"], result="ok")
        await self.drain()
        self.assertFalse(self.emitted("action"))
        self.observe(3, True)
        await self.drain()
        self.assertEqual([a["seq"] for a in self.emitted("action")], [3])
        self.assertEqual(self.models.reason.await_args.args[1], "image-3")
        self.send("receipt", id=self.emitted("action")[0]["id"], result="ok")
        await self.drain()
        self.assertFalse(self.emitted("error"))

    async def test_switch_while_selecting_discards_the_coordinate_and_uses_a_covered_button(self):
        original = self.models.select.side_effect

        def select(p, *args):
            if self.models.select.await_count == 1:
                self.observe(2, False, COVERED)
            return original(p, *args)

        self.models.select.side_effect = select
        self.models.reason.side_effect = [plan("click", x=0.3, y=0.4), plan("press", id=COVERED["id"])]
        self.send("say", text="Advance one page")
        await self.drain()
        self.assertEqual(
            [e["action"] for e in self.emitted("action")], [dict(op="press", id=COVERED["id"])]
        )
        self.assertEqual(self.models.select.await_count, 2)
        self.assertFalse(self.emitted("target_window"))

    async def test_covered_lookup_failure_before_axpress_can_present_once_image_first(self):
        self.observe(2, False, COVERED)
        self.models.ask.return_value.update(window="w1")
        self.models.reason.side_effect = [
            plan("press", id=COVERED["id"]),
            plan("press", id=BUTTON["id"]),
        ]
        self.send("say", text="Advance one page")
        await self.drain()
        (first,) = self.emitted("action")
        self.send(
            "receipt", id=first["id"], result="Input refused", reason="background", delivery="none"
        )
        await self.drain()
        (switch,) = self.emitted("target_window")
        self.assertTrue(switch["present"])
        self.observe(3, True, BUTTON)
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 1)
        self.send("receipt", id=switch["id"], result="ok")
        await self.drain()
        first, second = self.emitted("action")
        self.assertEqual(second["action"]["id"], BUTTON["id"])
        self.assertNotEqual(first["id"], second["id"])
        self.send("receipt", id=second["id"], result="ok")
        await self.drain()
        self.assertEqual(len(self.session.history), 1)
        self.assertEqual(len(self.emitted("target_window")), 1)

    async def test_unknown_press_after_handoff_never_falls_back_to_a_click(self):
        self.observe(2, False, COVERED)
        self.models.ask.return_value.update(window="w1")
        ask = Plan.model_validate({"alternatives": [{"op": "ask"}], "say": "Did the page advance?"})
        self.models.reason.side_effect = [plan("press", id=COVERED["id"]), ask]
        self.send("say", text="Advance one page")
        await self.drain()
        (first,) = self.emitted("action")
        self.send(
            "receipt", id=first["id"], result="Input refused", reason="interrupted", delivery="unknown"
        )
        self.send(
            "receipt", id=first["id"], result="Input refused", reason="background", delivery="none"
        )
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertFalse(self.emitted("target_window"))
        self.assertEqual(self.models.reason.await_args.args[0]["verification"], "unconfirmed_input")

    async def test_explicit_background_never_presents_after_lookup_failure(self):
        self.observe(2, False, COVERED)
        self.models.ask.return_value.update(window="w1", visibility="inspect")
        self.models.reason.return_value = plan("press", id=COVERED["id"])
        self.send("say", text="Advance without switching windows")
        await self.drain()
        (first,) = self.emitted("action")
        self.send(
            "receipt", id=first["id"], result="Input refused", reason="background", delivery="none"
        )
        await self.drain()
        self.assertFalse(self.emitted("target_window"))
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertIn("background", self.emitted("error")[-1]["message"])

    async def test_preflight_precedes_transition_and_takeover_cancels_the_raise(self):
        self.models.ask.return_value.update(visibility="present")
        self.models.reason.return_value = plan("key", key="tab")
        self.send("say", text="Go to the next field")
        await self.drain()
        (first,) = self.emitted("action")
        self.send(
            "receipt", id=first["id"], result="Input refused", reason="foreground", delivery="none"
        )
        await self.drain()
        self.assertFalse(self.emitted("target_window"))
        self.observe(2, False)
        await self.drain()
        (switch,) = self.emitted("target_window")
        self.send("takeover", serial=2)
        self.send("receipt", id=switch["id"], result="ok")
        self.observe(3, True)
        await self.drain()
        self.assertEqual(len(self.emitted("action")), 1)
        self.assertEqual(self.models.reason.await_count, 1)

    async def test_continued_activity_yields_without_repeated_activation(self):
        self.observe(2, False)
        self.models.ask.return_value.update(window="w1")
        self.send("say", text="Advance one page")
        await self.drain()
        (switch,) = self.emitted("target_window")
        self.send("receipt", id=switch["id"], result="User active")
        await self.drain()
        self.assertEqual(len(self.emitted("target_window")), 1)
        self.assertFalse(self.emitted("action"))
        self.models.reason.assert_not_called()
        self.assertIn("other app", self.emitted("error")[-1]["message"])

    async def test_checklist_replans_after_proven_refusal_and_records_only_delivered_input(self):
        self.models.reason.side_effect = [
            Plan(alternatives=[{"op": "key", "key": "tab"}], subgoals=["Show totals", "hide notes"]),
            plan("key", key="tab"),
        ]
        self.models.ask.side_effect = [
            self.models.ask.return_value,
            {"progress": "remaining", "g1": "remaining", "g2": "remaining"},
            {"progress": "done", "g1": "visible", "g2": "visible"},
        ]
        self.send("say", text="Show totals and hide notes")
        await self.drain()
        (first,) = self.emitted("action")
        task = self.session.tasks.current
        self.observe(2, True)
        self.send("receipt", id=first["id"], result="Input refused", reason="repaint", delivery="none")
        self.assertFalse(task.needs_review)
        self.assertEqual(task.snapshot()["progress"], [])
        self.assertEqual(task.receipt, "none")
        await self.drain()
        _, second = self.emitted("action")
        self.send("receipt", id=second["id"], result="ok")
        self.observe(3, True)
        await self.drain()
        self.assertEqual(task.status, "finished")
        self.assertEqual(task.proposals, 2)
        self.assertEqual([m.outcome for m in task.progress], ["observed"])
        self.assertEqual(len(self.emitted("action")), 2)

    async def test_late_refusal_cannot_erase_an_uncertain_delivery(self):
        self.models.reason.return_value = plan("key", key="tab")
        self.send("say", text="Advance one field")
        await self.drain()
        (first,) = self.emitted("action")
        task = self.session.tasks.current
        self.send(
            "receipt", id=first["id"], result="Input refused", reason="interrupted", delivery="unknown"
        )
        self.send("receipt", id=first["id"], result="Input refused", reason="repaint", delivery="none")
        await self.drain()
        self.assertTrue(task.needs_review)
        self.assertEqual(task.receipt, "unconfirmed")
        self.assertEqual(len(self.emitted("action")), 1)

    async def test_refused_proposal_cannot_evict_an_older_effect_or_weaken_replay_checks(self):
        task = self.session.tasks.begin("Review entries", self.session.frame)
        for i in range(12):
            task.propose({"op": "press", "id": str(i)}, False)
            task.acknowledge(True)
            task.observed()
        original = task.snapshot()["progress"]
        refused = {"op": "key", "key": "tab"}
        task.propose(refused, True)
        self.assertEqual(len(task.snapshot()["progress"]), 12)
        self.assertTrue(task.needs_review)
        task.acknowledge(False, not_delivered=True)
        self.assertFalse(task.needs_review)
        self.assertEqual(task.snapshot()["progress"], original)
        task.check_new_action(refused, self.session.frame)
        with self.assertRaises(Rejected):
            task.check_new_action({"op": "press", "id": "0"}, self.session.frame)
        task.propose(refused, False)
        task.acknowledge(False)
        task.propose({"op": "click"}, False)
        task.acknowledge(False, not_delivered=True)
        self.assertTrue(task.verification_blocked)
        self.assertEqual(task.receipt, "unconfirmed")

    async def test_refused_write_does_not_consume_the_write_or_loop(self):
        self.models.reason.side_effect = [plan("type", text="x"), plan("type", text="x")]
        self.send("say", text="Type one letter")
        await self.drain()
        for seq in (2, 3):
            self.assertEqual(len(self.emitted("action")), seq - 1)
            self.observe(seq, True)
            self.send(
                "receipt",
                id=self.emitted("action")[-1]["id"],
                result="Input refused",
                reason="repaint",
                delivery="none",
            )
            await self.drain()
        self.assertEqual(len(self.emitted("action")), 2)
        self.assertFalse(self.session.history)
        self.assertEqual(self.models.reason.await_count, 2)
        self.assertIn("changed again", self.emitted("error")[-1]["message"])

    async def test_legacy_button_preflight_preserves_one_retry_but_a_timed_failure_blocks(self):
        proposal = plan("press", id=BUTTON["id"])
        proposal._goal = "outcome"
        self.models.reason.return_value = proposal
        self.send("say", text="Advance one page")
        await self.drain()
        (first,) = self.emitted("action")
        task = self.session.tasks.current
        self.observe(2, True, BUTTON)
        self.send("receipt", id=first["id"], result="View changed before dispatch")
        self.assertEqual(task.receipt, "none")
        await self.drain()
        _, second = self.emitted("action")
        self.send("receipt", id=second["id"], result="View changed before dispatch", posted_at_ns=10)
        await self.drain()
        self.assertTrue(task.needs_review)
        self.assertEqual(task.receipt, "unconfirmed")
        self.assertEqual(len(task.progress), 1)
        self.assertEqual(len(self.emitted("action")), 2)

    async def test_outcome_repaint_rechecks_only_the_original_button_once(self):
        proposal = plan("press", id=BUTTON["id"])
        proposal._goal = "outcome"
        self.models.reason.return_value = proposal
        self.send("say", text="Advance one page")
        await self.drain()
        for seq in (2, 3):
            self.assertEqual(len(self.emitted("action")), seq - 1)
            self.observe(seq, True, BUTTON)
            self.send(
                "receipt",
                id=self.emitted("action")[-1]["id"],
                result="Input refused",
                reason="repaint",
                delivery="none",
            )
            await self.drain()
        self.models.reason.assert_awaited_once()
        self.assertEqual(
            [call.args[2] for call in self.models.select.await_args_list], ["image-1", "image-2"]
        )
        self.assertEqual([a["seq"] for a in self.emitted("action")], [1, 2])
        self.assertFalse(self.session.history)

    async def test_native_geometry_transition_requires_the_original_window_and_turn(self):
        def reason(*args, **kwargs):
            if self.models.reason.await_count == 1:
                windows = (WINDOWS[0].model_copy(update=dict(key=C)), WINDOWS[1])
                self.session.accept(
                    frame(2, C, windows=windows).model_copy(
                        update=dict(rebound_from=A, binding_turn=self.session.turn)
                    )
                )
                self.send("controls", window="window-" + C, seq=2, items=[])
            return plan("key", key="tab")

        self.models.reason.side_effect = reason
        self.send("say", text="Go to next field")
        await self.drain()
        self.assertEqual([a["window"] for a in self.emitted("action")], ["window-" + C])
        self.assertEqual(self.session.state.task_window, C)
        self.assertEqual(self.session.tasks.current.target, ("example", "window-" + C, C))

    async def test_rebind_while_routing_preserves_the_verified_target_for_resume(self):
        def rebind(*args, **kwargs):
            windows = (WINDOWS[0].model_copy(update=dict(key=C)), WINDOWS[1])
            self.session.accept(
                frame(2, C, windows=windows).model_copy(
                    update=dict(rebound_from=A, binding_turn=self.session.turn)
                )
            )
            self.send("controls", window="window-" + C, seq=2, items=[])
            return dict(intent="command", routing="general", window="w0", visibility="prefer")

        self.models.ask.side_effect = rebind
        self.models.reason.return_value = plan("key", key="tab")
        self.send("say", text="Go to next field")
        await self.drain()
        self.assertEqual([a["window"] for a in self.emitted("action")], ["window-" + C])
        self.assertEqual(self.session.tasks.current.target, ("example", "window-" + C, C))

    async def test_replacement_window_never_inherits_the_task(self):
        def reason(*args, **kwargs):
            self.session.accept(frame(2, B, windows=OTHER_FRONT))
            return plan("key", key="tab")

        self.models.reason.side_effect = reason
        self.send("say", text="Go to next field")
        await self.drain()
        self.assertFalse(self.emitted("target_window"))
        self.assertFalse(self.emitted("action"))

    async def test_local_repaint_replans_coordinates_without_sending_the_old_point(self):
        def reason(*args, **kwargs):
            if self.models.reason.await_count == 1:
                self.observe(2, True)
                return plan("click", x=0.1, y=0.2)
            return plan("click", x=0.7, y=0.8)

        self.models.reason.side_effect = reason
        with patch("doppio.adapters.desktop._TYPING_SETTLE_SECONDS", 0):
            self.send("say", text="Click the arrow")
            await self.drain()
        self.assertEqual([(a["seq"], a["action"]["x"]) for a in self.emitted("action")], [(2, 0.7)])
        self.assertEqual(self.models.select.await_count, 2)

    async def test_focus_switch_during_intent_evaluation_keeps_the_selected_window(self):
        def choose(*args):
            self.observe(2, False, COVERED)
            return dict(intent="command", routing="general", window="w0", visibility="prefer")

        self.models.ask.side_effect = choose
        self.models.reason.return_value = plan("press", id=COVERED["id"])
        self.send("say", text="Advance one page")
        await self.drain()
        self.assertEqual([a["seq"] for a in self.emitted("action")], [2])
        self.assertFalse(self.emitted("target_window"))

    async def test_focus_loss_while_waiting_for_exact_pixels_uses_the_new_binding(self):
        self.models.ask.return_value.update(visibility="present")

        def reason(*args, **kwargs):
            self.observe(2, True)
            return plan("key", key="tab")

        self.models.reason.side_effect = reason
        self.send("say", text="Go to the next field")
        await self.drain()
        self.assertFalse(self.emitted("action"))
        self.observe(3, False)
        await self.drain()
        self.assertEqual([e["key"] for e in self.emitted("target_window")], [A])
        self.assertFalse(self.emitted("action"))

    async def test_old_heartbeat_cannot_satisfy_a_native_focus_refusal(self):
        self.models.ask.return_value.update(visibility="present")
        self.models.reason.return_value = plan("key", key="tab")
        self.send("say", text="Go to the next field")
        await self.drain()
        (first,) = self.emitted("action")
        self.session.accept(frame(2).model_copy(update=dict(image="")))
        self.send(
            "receipt", id=first["id"], result="Input refused", reason="foreground", delivery="none"
        )
        await self.drain()
        self.assertEqual(self.models.reason.await_count, 1)
        self.observe(3, False)
        await self.drain()
        self.assertEqual([e["key"] for e in self.emitted("target_window")], [A])
        self.assertEqual(len(self.emitted("action")), 1)
