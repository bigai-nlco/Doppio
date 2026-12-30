"""Session-local task pause, manual edits and independently reviewed handback."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.domain.actions import ActionSequence
from doppio.runtime import NativeSession
from tests.test_backend import config

WINDOW = "1" * 16
FIRST = "2" * 16
LAST = "3" * 16


class HandbackTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.model = AsyncMock()
        self.model.config = config()
        self.model.metric = Mock()
        self.model.ask.side_effect = self.vote
        self.model.sequence.side_effect = self.plan
        self.model.outcome.return_value = "done"
        self.events = []
        self.s = NativeSession(self.model, self.events.append)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True, continuous=True, apps=["textedit"])
        self.frame(1)
        self.ready = asyncio.Event()
        self.task_choice = "resume"
        self.check = "remaining"
        self.next_field = LAST

    def send(self, event, **fields):
        self.s.accept(dict(epoch=1, event=event, **fields))

    def frame(self, seq, *, fields=(FIRST, LAST), window=WINDOW, editor=None):
        self.send(
            "frame",
            seq=seq,
            app="Writer",
            window=window,
            target=window,
            image="frame" + str(seq),
            windows=[dict(key=window, front=True, name="Writer")],
        )
        self.send(
            "controls",
            seq=seq,
            window=window,
            document_focus=editor,
            items=[dict(id=editor, label="Body", role="AXFocusedField")]
            if editor
            else [
                dict(id=k, label="First" if k == FIRST else "Last", role="AXEmptyField") for k in fields
            ],
        )

    async def vote(self, state, questions, *args):
        if "interruption" in questions:
            self.assertIn("pause", questions["interruption"]["criteria"])
            return {"interruption": "pause"}
        if "handback" in questions:
            return {"handback": self.task_choice}
        if "handback_check" in questions:
            return {"handback_check": "needed" if "proposed_step" in state else self.check}
        defaults = dict(
            intent="command",
            routing="general",
            window="w0",
            visibility="inspect",
            document="plan",
            direct_target="plan",
            direct_scope="other",
        )
        return {k: defaults.get(k, next(iter(v["criteria"]))) for k, v in questions.items()}

    async def plan(self, state, image, publish, **kw):
        if not state.get("resuming"):
            self.ready.set()
            await asyncio.Event().wait()
        self.assertEqual(state["session_memory"]["tasks"]["current"]["id"], self.key)
        self.assertEqual(state["current_request"], "Enter the names")
        plan = ActionSequence.model_validate(
            {"actions": [{"op": "fill", "fields": [{"id": self.next_field, "text": "Example"}]}]}
        )
        publish(plan.actions[0])
        return plan

    def actions(self):
        return [e for e in self.events if e["event"] == "action"]

    async def until(self, check):
        async with asyncio.timeout(1):
            while True:
                if check():
                    return
                await asyncio.sleep(0)

    async def pause(self, *, speech=False, takeover=False):
        self.send("say", text="Enter the names")
        await self.until(self.ready.is_set)
        self.key = self.s.state.tasks.active.key
        if takeover:
            self.send("takeover", serial=1)
        elif speech:
            self.s.heard("start", "")
            self.s.heard("final", "Pause this task")
        else:
            self.send("say", text="Pause this task", submission=2)
        await self.until(lambda: self.s.state.tasks.paused is not None)
        self.assertIsNone(self.s.state.tasks.active)
        self.assertFalse(self.actions())

    async def resume(self, seq=2, **kw):
        self.send("say", text="Continue")
        await asyncio.sleep(0)
        self.frame(seq, **kw)
        await self.until(lambda: self.actions() or "work" not in self.s.jobs)

    async def test_skip_field_completed_by_hand_and_replan_only_the_remaining_field(self):
        await self.pause()
        await self.resume(fields=(LAST,))
        self.assertEqual(len(self.actions()), 1, self.events)
        action = self.actions()[0]
        self.assertEqual([f["id"] for f in action["action"]["fields"]], [LAST])
        self.send(
            "receipt", id=action["id"], result="ok", info="Verified filled text. Nothing submitted."
        )
        self.frame(3, fields=())
        await self.until(lambda: "work" not in self.s.jobs)
        task = self.s.state.tasks.recent[0]
        self.assertEqual((task.key, task.result), (self.key, "done"))
        self.assertFalse(task.fields)
        self.assertIsNone(self.s.state.tasks.paused)

    async def test_spoken_pause_then_already_done(self):
        await self.pause(speech=True)
        self.check = "done"
        await self.resume()
        self.assertFalse(self.actions())
        self.assertEqual(self.s.state.tasks.recent[0].result, "done")
        self.assertEqual(self.model.sequence.await_count, 1)

    async def test_takeover_and_ambiguous_handback_do_not_resume(self):
        await self.pause(takeover=True)
        self.task_choice = "hold"
        await self.resume()
        self.assertIsNotNone(self.s.state.tasks.paused)
        self.assertFalse(self.actions())
        self.send("cancel")
        self.assertIsNone(self.s.state.tasks.paused)

    async def test_wrong_surface_then_return_does_not_revive_task(self):
        await self.pause()
        await self.resume(window="4" * 16)
        await self.resume(seq=3)
        self.assertFalse(self.actions())
        self.assertIsNotNone(self.s.state.tasks.paused)

    async def test_wrong_document_in_same_window(self):
        self.frame(2, editor="5" * 16)
        await self.pause()
        await self.resume(seq=3, editor="6" * 16)
        self.assertFalse(self.actions())
        self.assertIsNotNone(self.s.state.tasks.paused)

    async def test_visible_completion_cannot_replay_nonempty_field(self):
        await self.pause()
        self.next_field = FIRST
        await self.resume(fields=(LAST,))
        self.assertFalse(self.actions())
        self.assertIsNotNone(self.s.state.tasks.paused)

    async def test_uncertain_dispatch_blocks_even_explicit_resume(self):
        await self.pause()
        tasks = self.s.state.tasks
        task = tasks.paused
        tasks.resume(task, 10)
        tasks.record({"op": "press"}, "dispatched")
        tasks.pause(10)
        await self.resume()
        self.assertTrue(task.uncertain)
        self.assertFalse(self.actions())
        self.assertIs(task, tasks.paused)

    async def test_replacing_a_pause_with_full_history_preserves_the_extended_task(self):
        await self.pause()
        tasks = self.s.state.tasks
        tasks.start(10, "Fill the contact form", "new", None)
        tasks.end(10, "awaiting_details")
        for turn in range(11, 11 + tasks.recent.maxlen - 1):
            tasks.start(turn, "Another task", "new", None)
            tasks.end(turn, "done")
        tasks.start(20, "The second field", "t10", {"question": "Which field?"})
        tasks.active.bind(self.s.frame)
        self.assertTrue(tasks.pause(20))
        self.assertEqual(tasks.paused.details, ("The second field",))
        self.assertEqual(tasks.recent[0].result, "cancelled")
        self.assertIsNone(tasks.find("t10"))

    async def test_hold_preserves_explicit_handback_after_a_new_scan(self):
        await self.pause()
        self.task_choice = "hold"
        await self.resume()
        self.task_choice = "resume"
        self.send("say", text="Continue")
        await asyncio.sleep(0)
        self.send(
            "frame",
            seq=3,
            app="Writer",
            window=WINDOW,
            target=WINDOW,
            image="",
            windows=[dict(key=WINDOW, front=True, name="Writer")],
        )
        await asyncio.sleep(0)
        self.assertFalse(self.actions())
        self.send(
            "controls", seq=3, window=WINDOW, items=[dict(id=LAST, label="Last", role="AXEmptyField")]
        )
        await self.until(lambda: self.actions() or "work" not in self.s.jobs)
        self.assertEqual(len(self.actions()), 1)

    async def test_unresolved_change_cannot_be_ignored_on_resume(self):
        await self.pause()
        self.model.ask.side_effect = TimeoutError()
        self.send("say", text="Leave that one alone")
        await self.until(lambda: "work" not in self.s.jobs)
        self.model.ask.side_effect = self.vote
        await self.resume()
        self.assertFalse(self.actions())
        self.assertFalse(self.s.state.tasks.paused.resumable)

    async def test_missing_receipt_cannot_be_retried_by_another_resume(self):
        await self.pause()
        await self.resume(fields=(LAST,))
        self.s.pending[self.actions()[0]["id"]].set_exception(TimeoutError())
        await self.until(lambda: "work" not in self.s.jobs)
        self.assertTrue(self.s.state.tasks.paused.uncertain)
        self.events.clear()
        await self.resume(seq=3, fields=(LAST,))
        self.assertFalse(self.actions())
        self.assertEqual(self.model.sequence.await_count, 2)

    async def test_takeover_during_batch_cleanup_cannot_replay_missing_receipt(self):
        await self.pause()
        closing = asyncio.Event()
        release = asyncio.Event()

        async def streaming(*args, **kw):
            await self.plan(*args, **kw)
            try:
                await asyncio.Event().wait()
            finally:
                closing.set()
                await release.wait()

        self.model.sequence.side_effect = streaming
        await self.resume(fields=(LAST,))
        self.s.pending[self.actions()[0]["id"]].set_exception(TimeoutError())
        await self.until(closing.is_set)
        self.assertFalse(self.s.desktop.awaiting_evidence)
        self.send("takeover", serial=1)
        release.set()
        task = self.s.state.tasks.paused
        self.assertTrue(task.uncertain)
        self.assertEqual(task.steps[-1]["result"], "uncertain")
        self.events.clear()
        await self.resume(seq=3, fields=(LAST,))
        self.assertFalse(self.actions())
        self.assertEqual(self.model.sequence.await_count, 2)

    async def test_unclassified_receipt_keeps_delivery_unknown(self):
        await self.pause()
        await self.resume(fields=(LAST,))
        self.send("receipt", id=self.actions()[0]["id"], result="Unknown failure")
        await self.until(lambda: "work" not in self.s.jobs)
        self.assertTrue(self.s.state.tasks.paused.uncertain)

    async def test_changed_requirements_retire_the_original_resume_target(self):
        await self.pause()
        self.task_choice = "revise"
        self.send("say", text="Leave the last field blank instead")
        await self.until(lambda: "work" not in self.s.jobs)
        self.task_choice = "resume"
        await self.resume(seq=3)
        self.assertFalse(self.actions())
        self.assertIsNotNone(self.s.state.tasks.paused)
        self.assertEqual(self.model.sequence.await_count, 1)

    async def test_heartbeat_waits_for_new_control_evidence(self):
        await self.pause()
        self.send("say", text="Continue")
        await asyncio.sleep(0)
        self.send(
            "frame",
            seq=2,
            app="Writer",
            window=WINDOW,
            target=WINDOW,
            image="",
            windows=[dict(key=WINDOW, front=True, name="Writer")],
        )
        await asyncio.sleep(0)
        self.assertFalse(
            any("handback_check" in call.args[1] for call in self.model.ask.await_args_list)
        )
        self.send(
            "controls", seq=2, window=WINDOW, items=[dict(id=FIRST, label="First", role="AXEmptyField")]
        )
        await self.until(lambda: "work" not in self.s.jobs)
        self.assertFalse(self.actions())
        self.assertIsNotNone(self.s.state.tasks.paused)

    async def test_resumed_planner_cannot_open_an_unscoped_clarification(self):
        await self.pause()
        self.model.sequence.side_effect = None
        self.model.sequence.return_value = ActionSequence.model_validate(
            dict(actions=[dict(op="ask")], say="Replace both values?")
        )
        await self.resume()
        self.assertIsNone(self.s.state.clarification)
        self.assertIsNotNone(self.s.state.tasks.paused)
        self.assertFalse(self.actions())

    async def test_planner_cannot_overrule_remaining_progress_check(self):
        await self.pause()
        self.model.sequence.side_effect = None
        self.model.sequence.return_value = ActionSequence.model_validate(
            dict(actions=[dict(op="done")], say="All done")
        )
        await self.resume()
        self.assertIsNotNone(self.s.state.tasks.paused)
        self.assertNotIn("All done", [e.get("text") for e in self.events])

    async def test_takeover_during_review_invalidates_late_result(self):
        await self.pause()
        started = asyncio.Event()

        async def delayed(state, questions, *args):
            if "handback_check" in questions:
                started.set()
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return {"handback_check": "remaining"}
            return await self.vote(state, questions, *args)

        self.model.ask.side_effect = delayed
        self.send("say", text="Resume")
        await asyncio.sleep(0)
        self.frame(2)
        await self.until(started.is_set)
        self.send("takeover", serial=1)
        await asyncio.sleep(0)
        self.assertIsNotNone(self.s.state.tasks.paused)
        self.assertFalse(self.actions())

    async def test_explicit_cancel_discards_resume_target(self):
        await self.pause()
        self.task_choice = "cancel"
        await self.resume()
        self.assertIsNone(self.s.state.tasks.paused)
        self.assertEqual(self.s.state.tasks.recent[0].result, "cancelled")
        self.assertFalse(self.actions())

    async def test_cancel_active_task_never_routes_text_into_an_edit(self):
        self.send("say", text="Enter the names")
        await self.until(self.ready.is_set)
        self.model.ask.side_effect = None
        self.model.ask.return_value = {"interruption": "cancel"}
        self.send("say", text="Cancel this task")
        await self.until(lambda: "interruption" not in self.s.jobs)
        self.assertEqual(self.s.state.tasks.recent[0].result, "cancelled")
        self.assertIsNone(self.s.state.tasks.paused)
        self.assertFalse(self.actions())

    async def test_cancel_after_planner_asks_during_hold_retires_the_question(self):
        ask = asyncio.Event()
        cancel = asyncio.Event()

        async def question(*args, **kw):
            self.ready.set()
            await ask.wait()
            return ActionSequence.model_validate(dict(actions=[dict(op="ask")], say="Which field?"))

        async def delayed_vote(state, questions, *args):
            if "interruption" in questions:
                ask.set()
                await cancel.wait()
                return {"interruption": "cancel"}
            return await self.vote(state, questions, *args)

        self.model.sequence.side_effect = question
        self.model.ask.side_effect = delayed_vote
        self.send("say", text="Enter the names")
        await self.until(self.ready.is_set)
        tasks = self.s.state.tasks
        task = tasks.active
        self.send("say", text="Cancel this task", submission=2)
        await self.until(lambda: "work" not in self.s.jobs)
        self.assertIs(tasks.recent[0], task)
        self.assertEqual(task.result, "awaiting_details")
        self.assertIsNotNone(self.s.state.clarification)
        cancel.set()
        await self.until(lambda: "interruption" not in self.s.jobs)
        self.assertIsNone(self.s.state.clarification)
        self.assertEqual(task.result, "cancelled")
        self.assertFalse(self.actions())
        tasks.start(self.s.turn, "Last field", task.key, self.s.state.clarification)
        self.assertFalse(tasks.active.extends)
        self.assertEqual(tasks.active.request, "Last field")

    async def test_repaint_while_verifying_manual_progress_keeps_goal_paused(self):
        await self.pause()

        async def repaint(state, questions, *args):
            if "handback_check" in questions:
                self.frame(3)
            return await self.vote(state, questions, *args)

        self.model.ask.side_effect = repaint
        await self.resume()
        self.assertIsNotNone(self.s.state.tasks.paused)
        self.assertFalse(self.actions())

    async def test_late_receipt_after_takeover_cannot_trigger_second_fill(self):
        await self.pause()
        await self.resume(fields=(LAST,))
        self.send("takeover", serial=1)
        self.send("receipt", id=self.actions()[0]["id"], result="ok")
        await asyncio.sleep(0)
        self.assertEqual(len(self.actions()), 1)
        self.assertTrue(self.s.state.tasks.recent[0].uncertain)
        self.assertIsNone(self.s.state.tasks.paused)
