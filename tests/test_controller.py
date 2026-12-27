import asyncio
import time
import unittest
from unittest.mock import AsyncMock, Mock, patch

import yaml

from doppio.actions import Plan
from doppio.config import Config
from doppio.runtime import Session


class ControllerTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        with open("config/credentials.example.yaml") as f:
            self.config = Config.model_validate(yaml.safe_load(f))
        self.models = AsyncMock()
        self.models.config = self.config
        self.models.metric = Mock()
        self.models.select.side_effect = lambda p, state, image: p.alternatives[0]
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "key", "key": "left"}]}
        )
        self.events = []
        self.session = Session(self.models, self.events.append)

    async def asyncSetUp(self):
        self.send("control", mode="start", control=True)
        self.send("frame", app="Test", window="A", seq=1, image="abc")
        self.addAsyncCleanup(self.session.close)

    def send(self, event, epoch=1, **fields):
        self.session.accept(dict(event=event, epoch=epoch, **fields))

    def actions(self):
        return [m for m in self.events if m["event"] == "action"]

    async def settle(self):
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        await asyncio.sleep(0)

    async def test_approval_is_one_shot(self):
        self.send("say", text="left")
        await self.settle()
        self.assertEqual(len(self.actions()), 1)
        token = self.actions()[0]["id"]
        self.send("receipt", id=token, result="ok")
        self.send("receipt", id=token, result="ok")
        await self.settle()
        self.assertEqual(len(self.session.history), 1)
        self.assertFalse(self.session.pending)

    async def test_hung_reasoner_stops_locally(self):
        started = asyncio.Event()

        async def hang(*args, **kwargs):
            started.set()
            await asyncio.Event().wait()

        self.models.reason.side_effect = hang
        self.send("say", text="left")
        await started.wait()
        task = self.session.jobs["work"]
        self.send("control", epoch=2, mode="stop")
        self.send("say", text="late input")

        self.send("control", mode="start", control=True)
        await self.settle()
        self.assertTrue(task.cancelled())
        self.assertFalse(self.session.active)
        self.assertFalse(self.actions())
        self.assertFalse(self.session.frame)
        self.assertFalse(self.session.spans)

    async def test_only_newest_frame_can_ground(self):
        for seq in (2, 8, 3, 7):
            self.send("frame", app="test", seq=seq, window="A", image=str(seq))
        self.assertEqual(self.session.frame.image, "8")
        self.send("say", text="left")
        await self.settle()
        self.assertEqual(self.actions()[0]["seq"], 8)
        self.session.heard("start", "")
        self.assertFalse(self.session.pending)
        self.send("receipt", id=self.actions()[0]["id"], result="ok")
        self.assertFalse(self.session.history)

    async def test_text_only_and_proactive_are_read_only(self):
        self.send("control", epoch=2, mode="start", control=False)
        self.send("say", epoch=2, text="click")
        await self.settle()
        self.assertFalse(self.actions())
        self.assertTrue(any(m["event"] == "error" for m in self.events))
        self.send("control", epoch=3, mode="start", control=True)
        self.send("frame", epoch=3, seq=3, app="Test", window="B", image="abc")
        self.session.start("work", self.session.run("Any advice?", "proactive"))
        await self.settle()
        self.assertFalse(self.actions())

    async def test_stale_frame_cannot_authorize_input(self):
        async def changed(*args, **kwargs):
            self.send("frame", app="other", seq=2, window="B", image="new")
            return Plan.model_validate({"alternatives": [{"op": "type", "text": "message"}]})

        self.models.reason.side_effect = changed
        self.send("say", text="write")
        await self.settle()
        self.assertFalse(self.actions())

    async def test_partials_are_speculative_and_ignored_speech_is_inert(self):
        self.models.ask.return_value = {"intent": "ignore"}
        self.session.heard("start", "")
        self.session.heard("partial", "I said open")
        await asyncio.sleep(0.12)
        self.assertEqual(self.models.ask.await_count, 1)
        self.models.reason.assert_not_called()
        self.session.heard("final", "I said open")
        await self.settle()
        self.assertEqual(self.models.ask.await_count, 1)
        self.assertFalse(self.actions())
        self.assertFalse(self.session.spans)

    async def test_no_send_on_narration(self):
        self.send("control", epoch=2, mode="start", control=True, assisted=True)
        self.send("frame", epoch=2, app="com.google.Chrome", window="A", seq=1, image="abc")
        self.session.state.memory = "edit the diagram"
        self.models.ask.return_value = {"intent": "content"}
        self.models.reason.return_value = Plan.model_validate({"alternatives": [{"op": "send"}]})
        self.session.heard("final", "Someone said send it")
        await self.settle()
        self.assertFalse(self.actions())

    async def test_game_move_requires_model_selection(self):
        self.session.state.delegation = "play"
        self.session.state.play_until = time.monotonic() + 60
        self.models.ask.return_value = {"intent": "right"}
        self.session.heard("final", "go to the right")
        await self.settle()
        self.assertEqual(self.actions()[0]["action"], {"op": "move", "direction": "right"})
        self.models.reason.assert_not_called()

    async def test_voice_barge_in_stops_speech_and_pending_input(self):
        self.send("say", text="left")
        await self.settle()
        speaker = self.session.start("tts", asyncio.sleep(120))
        self.session.heard("start", "")
        await self.settle()
        self.assertTrue(speaker.cancelled())
        self.assertFalse(self.session.pending)
        self.assertTrue(self.session.active)

    def test_template_and_omitted_runtime_use_selective_prefetch(self):
        defaults = Config.model_validate(self.config.model_dump(exclude={"runtime"})).runtime
        for runtime in (defaults, self.config.runtime):
            self.assertEqual(runtime.speech_interruption, "selective")
            self.assertTrue(runtime.interruption_prefetch)

    def hold_move(self):
        work = self.session.start(
            "work", self.session.desktop.dispatch({"op": "key", "key": "left"}, self.session.frame)
        )
        self.session.heard("start", "")
        return work

    async def test_task_hold_resumes_once_and_keeps_receipt_with_original_goal(self):
        task = self.session.tasks.begin("Draft the report", self.session.frame)
        self.models.ask.return_value = {"interruption": "backchannel"}
        work = self.hold_move()
        await self.settle()
        self.assertEqual(task.proposals, 0)
        self.session.heard("final", "I'm listening")
        await self.settle()
        self.assertIs(self.session.tasks.current, task)
        self.assertEqual(task.receipt, "pending")
        self.assertEqual(task.proposals, 1)
        self.send("receipt", id=self.actions()[0]["id"], result="ok")
        await self.settle()
        self.assertEqual(task.receipt, "acknowledged")
        self.assertTrue(work.done())

    async def test_task_pause_reuses_prediction_without_dispatching_old_input(self):
        task = self.session.tasks.begin("Draft the report", self.session.frame)
        self.session.intents.delay = 0

        def classify(state, questions):
            if "interruption" in questions:
                return {"interruption": "interrupt"}
            if "task_number" in questions:
                return {"task_number": "implicit"}
            self.assertEqual(state["interrupted_task"]["goal"], task.goal)
            self.assertIn("pause_task", questions["intent"]["criteria"])
            return {"intent": "pause_task"}

        self.models.ask.side_effect = classify
        work = self.hold_move()
        self.session.heard("partial", "pause the report")
        await self.settle()
        self.assertEqual(task.status, "running")
        self.session.heard("final", "pause the report")
        await self.settle()
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertEqual(task.status, "paused")
        self.assertEqual(self.models.ask.await_count, 3)
        self.assertIn("task_number", self.models.ask.await_args.args[1])
        self.models.metric.assert_any_call("intent_reused", 1)
        self.assertFalse(self.actions())
        self.assertEqual(len(self.session.tasks.records), 1)

    async def test_manual_takeover_retires_held_task_and_its_pending_predictions(self):
        task = self.session.tasks.begin("Compose message", self.session.frame)
        self.session.intents.delay = 0
        self.models.ask.return_value = {"interruption": "backchannel", "intent": "ignore"}
        work = self.hold_move()
        self.session.heard("partial", "okay")
        await self.settle()
        self.send("takeover", serial=1)
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertEqual(task.status, "paused")
        self.assertTrue(task.handoff)
        self.assertFalse(self.actions())
        self.assertIsNone(self.session.tasks.current)

    async def test_backchannel_resumes_once_only_after_final(self):
        self.models.ask.return_value = {"interruption": "backchannel"}
        turn = self.session.turn
        work = self.hold_move()
        self.session.heard("partial", "mm")
        self.session.heard("resume", "")
        await self.settle()
        self.assertFalse(work.done())
        self.assertFalse(self.actions())
        self.models.ask.assert_not_called()
        self.send("frame", app="Test", window="A", seq=2, image="")
        self.session.heard("final", "mm hmm")
        await self.settle()
        self.assertEqual(self.session.turn, turn)
        self.assertEqual(len(self.actions()), 1)
        self.assertFalse(self.session.spans)
        self.assertFalse(any(m["event"] == "utterance" for m in self.events))
        self.models.ask.assert_awaited_once()
        self.assertEqual(self.models.ask.await_args.args[0]["utterance"], "mm hmm")
        self.models.metric.assert_any_call("speech_backchannel", 1)

    async def test_held_predictions_run_together_and_only_final_can_commit(self):
        self.session.intents.delay = 0
        release = asyncio.Event()
        both = asyncio.Event()
        seen = []

        async def decide(state, questions):
            seen.extend(questions)
            if len(seen) == 2:
                both.set()
            await release.wait()
            return {"interruption": "interrupt"} if "interruption" in questions else {"intent": "stop"}

        self.models.ask.side_effect = decide
        work = self.hold_move()
        self.session.heard("partial", "stop")
        self.session.heard("partial", "stop")
        await asyncio.wait_for(both.wait(), 1)
        self.assertCountEqual(seen, ["intent", "interruption"])
        release.set()
        await self.settle()
        self.assertFalse(work.done())
        self.assertTrue(self.session.active)
        self.assertFalse(self.actions())
        self.session.heard("final", "stop")
        await self.settle()
        self.assertFalse(self.session.active)
        self.assertTrue(work.cancelled())
        self.assertEqual(self.models.ask.await_count, 2)
        self.models.metric.assert_any_call("speech_prediction_reused", 1)
        self.models.metric.assert_any_call("intent_reused", 1)

    async def test_resumed_speech_discards_both_late_predictions_even_for_same_words(self):
        self.session.intents.delay = 0
        calls = []

        async def decide(state, questions):
            calls.append(next(iter(questions)))
            if len(calls) <= 2:
                try:
                    await asyncio.Event().wait()
                except asyncio.CancelledError:
                    return {"interruption": "backchannel", "intent": "ignore"}
            return {"interruption": "interrupt", "intent": "stop"}

        self.models.ask.side_effect = decide
        work = self.hold_move()
        self.session.heard("partial", "stop")
        await self.settle()
        self.session.heard("resume", "")
        self.session.heard("final", "stop")
        await self.settle()
        self.assertEqual(calls.count("interruption"), 2)
        self.assertEqual(calls.count("intent"), 2)
        self.assertTrue(work.cancelled())
        self.assertFalse(self.session.active)
        self.assertFalse(self.actions())
        self.models.metric.assert_any_call("speech_prediction_discarded", 1)

    async def test_context_change_prevents_reuse_of_completed_speech_predictions(self):
        self.session.intents.delay = 0

        async def decide(state, questions):
            if state.get("context") == "old":
                return {"interruption": "background", "intent": "ignore"}
            return {"interruption": "interrupt", "intent": "stop"}

        self.session.state.memory = "old"
        self.models.ask.side_effect = decide
        self.hold_move()
        self.session.heard("partial", "stop")
        await self.settle()
        self.session.state.memory = "new"
        self.session.heard("final", "stop")
        await self.settle()
        self.assertEqual(self.models.ask.await_count, 4)
        self.assertFalse(self.session.active)
        self.assertFalse(self.actions())

    async def test_changed_desktop_rechecks_ordinary_intent_before_handoff(self):
        self.session.intents.delay = 0
        self.models.ask.side_effect = [
            {"interruption": "interrupt"},
            {"intent": "command"},
            {"intent": "stop"},
        ]
        self.hold_move()
        self.session.heard("partial", "stop")
        await self.settle()
        self.send("frame", app="Test", window="A", seq=2, image="different")
        self.session.heard("final", "stop")
        await self.settle()
        self.assertEqual(self.models.ask.await_count, 3)
        self.assertFalse(self.session.active)
        self.assertFalse(self.actions())
        self.models.metric.assert_any_call("speech_intent_discarded", 1)

    async def test_failed_partial_cannot_cancel_work_before_final(self):
        self.session.intents.delay = 0
        self.models.ask.side_effect = [TimeoutError(), TimeoutError(), {"interruption": "backchannel"}]
        work = self.hold_move()
        self.session.heard("partial", "mm")
        await self.settle()
        self.assertFalse(work.done())
        self.assertFalse(self.actions())
        self.session.heard("final", "mm")
        await self.settle()
        self.assertEqual(len(self.actions()), 1)
        self.assertFalse(any(m["event"] == "error" for m in self.events))

    async def test_revision_replaces_a_completed_backchannel_with_a_stop(self):
        self.session.intents.delay = 0

        async def decide(state, questions):
            if state["utterance"] == "mm":
                return {"interruption": "backchannel", "intent": "ignore"}
            return {"interruption": "interrupt", "intent": "stop"}

        self.models.ask.side_effect = decide
        work = self.hold_move()
        self.session.heard("partial", "mm")
        await self.settle()
        self.session.heard("partial", "mm, stop")
        await self.settle()
        self.assertFalse(self.actions())
        self.session.heard("final", "mm, stop")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertFalse(self.session.active)
        self.assertFalse(self.actions())
        self.models.metric.assert_any_call("speech_prediction_discarded", 1)
        self.models.metric.assert_any_call("speech_prediction_ready", 1)

    async def test_no_early_resume_when_memory_changes_during_the_decision(self):
        self.session.intents.delay = 0
        gate = asyncio.Event()

        async def decide(state, questions):
            await gate.wait()
            return {"interruption": "backchannel", "intent": "ignore"}

        self.models.ask.side_effect = decide
        work = self.hold_move()
        self.session.heard("partial", "mm")
        await self.settle()
        self.session.heard("final", "mm")
        await self.settle()
        self.session.state.memory = "task changed"
        gate.set()
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertFalse(self.actions())
        self.models.metric.assert_any_call("speech_hold_stale", 1)

    async def test_changed_pixels_even_if_restored_revoke_held_move(self):
        self.models.ask.return_value = {"interruption": "background"}
        work = self.hold_move()
        self.send("frame", app="Test", window="A", seq=2, image="changed")
        self.send("frame", app="Test", window="A", seq=3, image="abc")
        self.session.heard("final", "side conversation")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertFalse(self.actions())
        self.models.metric.assert_any_call("speech_hold_stale", 1)

    async def test_interruption_uses_normal_stop_path(self):
        self.models.ask.side_effect = [{"interruption": "interrupt"}, {"intent": "stop"}]
        work = self.hold_move()
        self.session.heard("final", "stop listening")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertFalse(self.session.active)
        self.assertFalse(self.actions())

    async def test_task_context_changes_while_committing_a_prefetched_intent(self):
        started, release = asyncio.Event(), asyncio.Event()
        session = self.session
        item = session.tasks.begin("Check the report", session.frame)
        session.tasks.interrupt(session.state, session.epoch, session.frame, manual=False)

        async def decide(state, questions):
            if not state["interrupted_task"]["revision"]:
                started.set()
                await release.wait()
                return {"intent": "ignore"}
            return {"intent": "supplement_task"}

        self.models.ask.side_effect = decide
        session.intents.delay = 0
        session.intents.prepare("In euros")
        await asyncio.wait_for(started.wait(), 1)
        pending = asyncio.create_task(session.intents.resolve_turn("In euros", "speech"))
        await self.settle()
        item.amend("Check the budget", "")
        release.set()
        self.assertEqual((await pending)[0], "supplement_task")
        self.assertEqual(self.models.ask.await_count, 2)
        self.assertFalse(self.actions())

    async def test_preview_binds_the_predicted_pause_and_resolves_reference_only_at_commit(self):
        self.config.runtime.speech_interruption = "selective"
        self.config.runtime.interruption_prefetch = True
        self.session.intents.delay = 0
        planning = asyncio.Event()
        contexts = []

        async def reason(*args, **kwargs):
            if not planning.is_set():
                planning.set()
                await asyncio.Event().wait()
            return Plan(alternatives=[{"op": "done"}])

        async def decide(state, questions, *args):
            if "interruption" in questions:
                return {"interruption": "interrupt"}
            if "task_number" in questions:
                return {"task_number": "implicit"}
            if state.get("source") == "typed":
                return {"intent": "command"}
            contexts.append(state.get("interrupted_task"))
            return {"intent": "supplement_task" if contexts[-1] else "ignore"}

        self.models.reason.side_effect = reason
        self.models.ask.side_effect = decide
        self.send("say", text="Summarize the report")
        await asyncio.wait_for(planning.wait(), 1)
        self.session.heard("start", "")
        self.session.heard("partial", "Amounts are in euros")
        await self.settle()
        self.assertEqual(len(contexts), 1)
        self.assertEqual(contexts[0]["status"], "paused")
        self.assertFalse(any("task_number" in call.args[1] for call in self.models.ask.await_args_list))
        self.session.heard("final", "Amounts are in euros")
        await self.settle()
        self.assertEqual(len(contexts), 1)
        self.assertIn("task_number", self.models.ask.await_args.args[1])
        self.assertEqual(contexts[-1]["goal"], "Summarize the report")
        self.assertEqual(self.session.tasks.records[1].supplements, ["Amounts are in euros"])
        self.assertEqual(self.session.tasks.records[1].status, "finished")
        self.assertFalse(self.actions())

    async def test_changed_request_replaces_held_turn_once(self):
        self.models.ask.side_effect = [{"interruption": "interrupt"}, {"intent": "command"}]
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "key", "key": "right"}]}
        )
        work = self.hold_move()
        turn = self.session.turn
        self.session.heard("partial", "left")
        self.session.heard("final", "actually right")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertEqual([m["action"]["key"] for m in self.actions()], ["right"])
        self.assertEqual(self.session.turn, turn + 1)
        self.assertEqual(
            [m["text"] for m in self.events if m["event"] == "utterance"], ["actually right"]
        )

    async def test_background_preserves_committed_inflight_intent(self):
        self.config.runtime.speech_interruption = "selective"
        started, release = asyncio.Event(), asyncio.Event()

        async def decide(state, questions):
            if "interruption" in questions:
                return {"interruption": "background"}
            started.set()
            await release.wait()
            return {"intent": "command"}

        self.models.ask.side_effect = decide
        self.session.heard("start", "")
        self.session.heard("partial", "move left")
        async with asyncio.timeout(1):
            await started.wait()
        self.session.heard("final", "move left")
        await self.settle()
        self.session.heard("start", "")
        release.set()
        await self.settle()
        self.assertFalse(self.actions())
        self.session.heard("final", "other conversation")
        await self.settle()
        self.assertEqual(len(self.actions()), 1)
        self.assertEqual(self.models.ask.await_count, 2)

    async def test_invalid_vote_revokes_held_move(self):
        self.models.ask.return_value = {"interruption": "approve"}
        work = self.hold_move()
        self.session.heard("final", "uncertain")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertFalse(self.actions())
        self.assertTrue(any(m["event"] == "error" for m in self.events))
        self.models.reason.assert_not_called()

    async def test_hold_timeout_fences_late_transcript(self):
        with patch("doppio.services.session.SPEECH_HOLD_SECONDS", 0):
            work = self.hold_move()
        await self.settle()
        self.session.heard("final", "late instruction")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.models.ask.assert_not_called()
        self.assertFalse(self.actions())
        self.models.metric.assert_any_call("speech_hold_timeout", 1)

    async def test_selective_onset_revokes_unconfirmed_dispatch(self):
        self.config.runtime.speech_interruption = "selective"
        self.send("say", text="left")
        await self.settle()
        token = self.actions()[0]["id"]
        self.session.heard("start", "")
        self.assertFalse(self.session.pending)
        self.send("receipt", id=token, result="ok")
        self.session.heard("final", "")
        await self.settle()
        self.assertEqual(len(self.actions()), 1)
        self.assertTrue(self.session.spans[-1]["unconfirmed_operation"])

    async def test_hold_blocks_window_switch_and_rejects_changed_inventory(self):
        self.config.runtime.speech_interruption = "selective"
        self.models.ask.return_value = {"interruption": "background"}
        target, other = "a" * 16, "b" * 16
        windows = [
            dict(key=target, name="First", front=True),
            dict(key=other, name="Other", front=False),
        ]

        def frame(seq, entries):
            self.send(
                "frame", app="Test", window="A", seq=seq, image="abc", target=target, windows=entries
            )

        frame(2, windows)
        work = self.session.start("work", self.session.desktop.target_window(other, present=True))
        self.session.heard("start", "")
        await self.settle()
        self.assertFalse(any(m["event"] == "target_window" for m in self.events))
        frame(3, windows[:1])
        frame(4, windows)
        self.session.heard("final", "other conversation")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertFalse(any(m["event"] == "target_window" for m in self.events))

    async def test_takeover_during_prediction_cannot_restart_the_old_turn(self):
        self.session.intents.delay = 0
        started = asyncio.Event()

        async def late(state, questions):
            if "interruption" in questions:
                started.set()
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    return {"interruption": "backchannel"}
            return {"intent": "ignore"}

        self.models.ask.side_effect = late
        work = self.hold_move()
        self.session.heard("partial", "I see")
        await asyncio.wait_for(started.wait(), 1)
        self.session.heard("final", "I see")
        await self.settle()
        self.send("takeover", serial=1)
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertFalse(self.actions())
        self.assertFalse(self.session.pending)
        self.assertFalse(any(event["event"] == "utterance" for event in self.events))

    async def test_new_onset_revokes_hold_while_review_is_pending(self):
        started = asyncio.Event()

        async def review(state, questions):
            if "interruption" in questions:
                started.set()
                await asyncio.Future()
            return {"intent": "stop"}

        self.models.ask.side_effect = review
        work = self.hold_move()
        self.session.heard("final", "mm")
        await asyncio.wait_for(started.wait(), 1)
        self.session.heard("start", "")
        self.session.heard("final", "stop")
        await self.settle()
        self.assertFalse(self.actions())
        self.assertTrue(work.cancelled())
        self.assertFalse(self.session.active)
        self.assertEqual([m["text"] for m in self.events if m["event"] == "utterance"], ["stop"])

    async def test_empty_held_speech_cannot_resume(self):
        work = self.hold_move()
        self.session.heard("final", "  ")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.models.ask.assert_not_called()
        self.assertFalse(self.actions())

    async def test_cancel_during_interruption_vote_ignores_late_result(self):
        started = asyncio.Event()

        async def late(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return {"interruption": "interrupt"}

        self.models.ask.side_effect = late
        work = self.hold_move()
        self.session.heard("final", "a new task")
        async with asyncio.timeout(1):
            await started.wait()
        self.assertFalse(self.actions())
        self.send("cancel")
        await self.settle()
        self.assertTrue(work.cancelled())
        self.assertCountEqual(
            [next(iter(call.args[1])) for call in self.models.ask.await_args_list],
            ["interruption", "intent"],
        )
        self.assertFalse(any(m["event"] == "utterance" for m in self.events))

    async def test_background_resumes_speech_only_from_unsent_block(self):
        first, more = asyncio.Event(), asyncio.Event()

        async def stream(text):
            yield bytes(32)
            first.set()
            await more.wait()
            yield bytes(64)

        self.config.runtime.speech_interruption = "selective"
        self.session.speech = Mock(synthesize=Mock(side_effect=stream))
        self.models.ask.return_value = {"interruption": "background"}
        self.session.reply("Speaking", spoken=True)
        async with asyncio.timeout(1):
            await first.wait()
        self.session.heard("start", "")
        more.set()
        await self.settle()
        self.assertEqual(sum(m["event"] == "pcm" for m in self.events), 1)
        self.session.heard("final", "other conversation")
        await self.settle()
        audio = [m["event"] for m in self.events if m["event"].startswith("pcm")]
        self.assertEqual(audio, ["pcm", "pcm", "pcm_end"])
        self.session.speech.synthesize.assert_called_once()

    async def test_mute_holds_pcm_and_keeps_work(self):
        async def stream(text):
            yield bytes(64)

        self.session.speech = Mock(synthesize=stream)
        self.models.ask.return_value = {"interruption": "mute"}
        self.session.reply("Working", spoken=True)
        speaker = self.session.jobs["tts"]
        self.hold_move()
        await self.settle()
        self.assertFalse(speaker.done())
        self.assertFalse(self.actions())
        self.session.heard("final", "keep working silently")
        await self.settle()
        self.assertTrue(speaker.cancelled())
        self.assertEqual(len(self.actions()), 1)
        self.session.reply("Done", spoken=True)
        await self.settle()
        self.assertFalse(any(m["event"] == "pcm" for m in self.events))
        self.send("cancel")
        self.session.reply("Next turn", spoken=True)
        await self.settle()
        self.assertEqual(sum(m["event"] == "pcm" for m in self.events), 1)

    async def test_cancel_rejects_recognition_already_underway(self):
        self.session.heard("start", "")
        self.session.heard("partial", "approve")
        self.send("cancel")
        self.session.heard("final", "approve")
        await self.settle()
        self.models.reason.assert_not_called()
        self.assertFalse(self.actions())
        self.assertFalse(self.session.spans)

    async def test_new_speech_replaces_pending_input_and_preserves_context(self):
        self.models.ask.return_value = {"intent": "command"}
        self.session.heard("start", "")
        self.session.heard("final", "move left")
        await self.settle()
        first = self.actions()[0]
        self.session.heard("start", "")
        self.assertFalse(self.session.pending)
        self.send("receipt", id=first["id"], result="ok")
        self.session.heard("partial", "stop")
        self.session.heard("resume", "")
        self.session.heard("partial", "actually move right")
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "key", "key": "right"}]}
        )
        self.session.heard("final", "actually move right")
        await self.session.jobs["intent"]
        await self.settle()
        actions = self.actions()
        self.assertEqual([m["action"]["key"] for m in actions], ["left", "right"])
        self.assertGreater(actions[1]["turn"], first["turn"])
        self.assertFalse(self.session.history)
        commits = [m for m in self.events if m["event"] == "utterance"]
        self.assertEqual([m["text"] for m in commits], ["move left", "actually move right"])
        self.assertEqual([m["turn"] for m in commits], [m["turn"] for m in actions])
        snapshot = self.models.reason.await_args.args[0]
        old, new = snapshot["recent_user_spans"]
        self.assertEqual(new["text"], "actually move right")
        self.assertTrue(old["interrupted"] and old["unconfirmed_operation"])
        self.send("receipt", id=actions[1]["id"], result="ok")
        await self.settle()
        self.assertEqual([m["action"]["key"] for m in self.session.history], ["right"])
        self.send("cancel")
        self.assertFalse(self.session.spans)

    async def test_speech_during_tts_corrects_same_mark_without_restarting_work(self):
        routes = iter(["command", "blue"])

        def decide(state, questions):
            if "interruption" in questions:
                return {"interruption": "interrupt"}
            return {"intent": next(routes)}

        self.models.ask.side_effect = decide
        mark = {"text": "Oslo", "x": 0.6, "y": 0.3, "color": "red", "id": "city"}
        self.models.reason.return_value = Plan.model_validate(
            {"alternatives": [{"op": "overlay", "marks": [mark]}]}
        )
        self.session.heard("start", "")
        self.session.heard("final", "show Oslo in red")
        await self.settle()
        speaker = self.session.start("tts", asyncio.sleep(60))
        self.session.heard("start", "")
        self.session.heard("final", "make it blue instead")
        await self.settle()
        self.assertTrue(speaker.cancelled())
        old, new = [e["marks"][0] for e in self.events if e["event"] == "overlay"]
        self.assertEqual(new, dict(old, color="blue"))
        self.assertTrue(self.session.spans[0]["interrupted"])
        self.assertFalse(self.session.spans[0]["unconfirmed_operation"])
        self.assertEqual(self.models.reason.await_count, 1)
        self.assertTrue(self.session.active)

    async def test_provisional_cancelled_or_typed_input_is_never_a_voice_commit(self):
        self.session.heard("start", "")
        self.session.heard("partial", "stop")
        self.send("say", text="left")
        self.session.heard("final", "stop")
        self.session.heard("start", "")
        self.session.heard("final", " ")
        await self.settle()
        self.assertFalse(any(m["event"] == "utterance" for m in self.events))
