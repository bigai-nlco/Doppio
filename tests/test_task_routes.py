"""Committed task references and verified navigation across a resumed turn."""

import asyncio
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from doppio.domain.actions import Plan
from doppio.domain.decisions import Uncertain
from doppio.runtime import Session
from tests.test_backend import config, plan


class TaskRoutes(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.models = AsyncMock()
        self.models.config = config()
        self.models.metric = Mock()
        self.models.reason.return_value = plan("click", x=0.3, y=0.4)
        self.models.select.side_effect = lambda p, *_: p.alternatives[0]
        self.events = []
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True)
        self.session.settings = replace(self.session.settings, pace=0)
        self.send("frame", app="source", window="A", seq=1, image="first")
        self.book = self.session.tasks

    def send(self, event, epoch=1, **fields):
        self.session.accept(dict(epoch=epoch, event=event, **fields))

    def output(self, event):
        return [e for e in self.events if e["event"] == event]

    async def settle(self):
        for _ in range(8):
            await asyncio.sleep(0)

    def paused(self, goal):
        item = self.book.create(goal, self.session.frame)
        item.status = "paused"
        return item

    async def speak(self, text, *answers):
        self.models.ask.side_effect = answers
        self.session.heard("start", "")
        self.session.heard("final", text)
        await self.settle()

    async def test_failed_correction_blocks_old_goal_until_explicit_revision(self):
        self.session.task_updates = True
        item = self.book.begin("Select East", self.session.frame)
        self.send("say", text="/pause")
        await self.settle()
        self.models.ask.side_effect = Uncertain("No agreement")
        self.send("say", text="Use West instead")
        await self.settle()
        self.models.ask.assert_awaited()
        self.assertTrue(item.revision_pending)
        self.assertFalse(self.output("tasks")[-1]["items"][0]["resumable"])
        self.models.ask.side_effect = None
        for command in ("/detail Another page", "/resume 1"):
            self.send("say", text=command)
            await self.settle()
        self.assertFalse(self.output("action"))
        self.models.reason.assert_not_awaited()
        self.assertFalse(item.changes)
        self.assertFalse(item.resumed)
        self.models.ask.return_value = {"constraint_check": "within"}
        self.send("say", text="/revise Select West")
        await self.settle()
        self.assertFalse(item.revision_pending)
        self.assertEqual(item.revision, "Select West")
        self.assertEqual(len(self.output("action")), 1)

    async def test_disconnected_provider_cannot_restore_the_old_goal(self):
        item = self.paused("Select East")
        self.models.ask.side_effect = ConnectionError()
        self.send("say", text="Use West instead")
        await self.settle()
        self.assertTrue(item.revision_pending)
        self.assertIn("/revise", self.output("error")[-1]["message"])
        self.assertFalse(self.output("action"))

    async def test_failed_spoken_routing_also_holds_the_paused_goal(self):
        item = self.paused("Select East")
        await self.speak("Use West instead", TimeoutError())
        self.assertTrue(item.revision_pending)
        self.assertFalse(self.output("action"))

    async def test_failed_spoken_revision_reference_cannot_resume_an_old_goal(self):
        item = self.paused("Select East")
        await self.speak("Use West instead", {"intent": "revise_task"}, Uncertain("No agreement"))
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertTrue(item.revision_pending)
        self.assertFalse(self.output("action"))

    async def test_wrong_spoken_task_id_does_not_hold_an_unrelated_goal(self):
        item = self.paused("Select East")
        await self.speak(
            "Change task 9 to West",
            {"intent": "revise_task"},
            {"task_number": "t1", "numeric_reference": "n0"},
        )
        self.assertFalse(item.revision_pending)
        self.assertFalse(item.changes)
        self.assertFalse(self.output("action"))

    async def test_failed_route_after_leaving_and_returning_cannot_hold_the_goal(self):
        item = self.paused("Select East")

        async def switch_window(*args, **kwargs):
            self.send("frame", app="other", window="B", seq=2, image="other")
            self.send("frame", app="source", window="A", seq=3, image="first")
            raise Uncertain("Stale routing result")

        self.models.ask.side_effect = switch_window
        self.send("say", text="Use West instead")
        await self.settle()
        self.models.ask.assert_awaited()
        self.assertFalse(item.revision_pending)
        self.assertFalse(self.output("action"))

    async def test_queue_does_not_hide_a_failed_correction_to_the_foreground_goal(self):
        item = self.paused("Select East")
        self.send("say", text="/queue Review totals")
        await self.settle()
        self.models.ask.side_effect = Uncertain("No agreement")
        self.send("say", text="Use West instead")
        await self.settle()
        self.assertTrue(item.revision_pending)
        self.assertFalse(self.book.records[2].revision_pending)

    async def test_failed_routing_cannot_guess_between_paused_tasks(self):
        first, second = self.paused("Read a chart"), self.paused("Inspect a table")
        self.models.ask.side_effect = Uncertain("No agreement")
        self.send("say", text="Only review the title")
        await self.settle()
        self.models.ask.assert_awaited()
        self.assertFalse(first.revision_pending or second.revision_pending)

    async def test_queued_task_is_announced_before_idle_and_bound_before_input(self):
        self.session.task_updates = True
        original = "Review the document. " * 5 + "Underline Orbit"
        self.events.clear()
        self.send("say", text="/queue " + original)
        await self.settle()
        idle = self.events.index(self.output("idle")[0])
        queued = next(e for e in self.events[:idle] if e["event"] == "tasks" and e["items"])
        self.assertNotIn("Orbit", str(queued))
        (row,) = queued["items"]
        self.assertTrue(row["resumable"])
        self.assertEqual(row["status"], "paused")
        self.send("say", text="/next")
        await self.settle()
        action = self.output("action")[0]
        snapshots = [e for e in self.events[: self.events.index(action)] if e["event"] == "tasks"]
        (current,) = snapshots[-1]["items"]
        self.assertEqual((current["id"], current["status"]), (row["id"], "running"))
        self.assertEqual(self.models.reason.await_args.args[0]["resumed_task"]["goal"], original)

    async def test_queued_annotation_cannot_dispatch_a_click(self):
        self.send("say", text="/queue Circle the Export button")
        await self.settle()
        self.send("say", text="/next")
        await self.settle()
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_annotation_revision_remains_read_only_with_control_enabled(self):
        item = self.paused("Export the document")
        self.models.ask.return_value = {"constraint_check": "within"}
        self.send("say", text="/revise 用箭头标出导出按钮")
        await self.settle()
        self.assertTrue(item.guidance_only)
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_guide_vote_survives_answering_a_resumed_question(self):
        item = self.paused("Find the export option")
        self.session.state.ask(item.goal, "Which option?", None)
        item.checkpoint(self.session.state)
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(item.status, "waiting")
        await self.speak("Zeige mir die Schaltfläche", {"intent": "guide"})
        self.assertTrue(item.guidance_only)
        self.assertEqual(self.models.reason.await_args.kwargs["mode"], "guide")
        self.models.select.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_first_manual_arrow_finishes_only_after_both_receipts(self):
        self.session.settings = replace(self.session.settings, continuous=True)
        self.models.ask.side_effect = [{"intent": "right"}, {"board": "ready"}]
        self.send("say", text="Move right")
        await self.settle()
        (lease,) = self.output("action")
        self.assertEqual(lease["action"]["op"], "play")
        self.assertFalse(lease["action"]["autonomous"])
        self.send("receipt", id=lease["id"], result="ok")
        await self.settle()
        self.send("frame", app="source", window="A", seq=2, image="board")
        await self.settle()
        item = self.book.records[1]
        self.assertEqual(item.status, "running")
        _, arrow = self.output("action")
        self.assertEqual(arrow["action"], {"op": "move", "direction": "right"})
        self.send("receipt", id=arrow["id"], result="ok")
        await self.settle()
        self.assertEqual(item.status, "finished")

    async def check_guidance_amendment(self, command, text):
        item = self.book.begin("Update the report", self.session.frame)
        self.send("takeover", serial=1)
        self.send("control", epoch=2, mode="start", control=False)
        self.send("frame", epoch=2, app="source", window="A", seq=1, image="document")
        self.send("say", epoch=2, text=f"{command} {text}")
        await self.settle()
        self.assertTrue(item.handoff)
        self.assertEqual(item.revision if command == "/revise" else item.supplements[-1], text)
        self.assertTrue(item.guidance_only)
        self.models.reason.assert_not_awaited()

        self.send("control", epoch=3, mode="start", control=True)
        self.send("frame", epoch=3, app="source", window="A", seq=1, image="fresh")
        self.models.ask.return_value = {"progress": "remaining"}
        self.send("say", epoch=3, text=f"/resume {item.id}")
        await self.settle()
        self.assertTrue(item.resumed)
        self.assertTrue(item.guidance_only)
        self.assertNotIn("click", self.models.reason.await_args.args[0]["available_ops"])
        self.assertFalse(self.output("action"))

    async def test_revision_without_control_stays_guidance_only_after_handback(self):
        await self.check_guidance_amendment("/revise", "Select the last page")

    async def test_detail_without_control_stays_guidance_only_after_handback(self):
        await self.check_guidance_amendment("/detail", "The report has three pages")

    async def test_typed_number_overrides_an_offer_and_is_published_before_dispatch(self):
        self.session.task_updates = True
        first = self.paused("Read the title")
        second = self.paused("Select a page")
        self.book.offered = first.id
        self.models.ask.side_effect = [{"intent": "resume_task"}, {"task_number": "t2"}]
        self.send("say", text="Resume task 2")
        await self.settle()
        self.assertIs(self.book.current, second)
        self.assertFalse(first.resumed)
        (action,) = self.output("action")
        self.assertEqual(
            [e["resumed"] for e in self.events[: self.events.index(action)] if "resumed" in e],
            [second.id],
        )

    async def test_typed_disputed_reference_cannot_accept_the_offer(self):
        first = self.paused("First")
        self.book.offered = first.id
        for choice in ("implicit", "t1", "unclear"):
            self.models.ask.side_effect = [{"intent": "resume_task"}, {"task_number": choice}]
            self.send("say", text="Resume task 2")
            await self.settle()
            self.assertFalse(first.resumed)
            self.assertFalse(self.output("action"))

    async def test_unnumbered_local_resume_uses_offered_id_without_a_model(self):
        self.session.task_updates = True
        self.paused("First")
        item = self.paused("Second")
        self.book.offered = item.id
        self.send("say", text="/resume")
        await self.settle()
        self.assertIs(self.book.current, item)
        self.assertEqual([e["resumed"] for e in self.output("tasks") if "resumed" in e], [item.id])
        self.models.ask.assert_not_awaited()

    async def test_spoken_number_overrides_offer_on_same_surface(self):
        self.session.task_updates = True
        first = self.paused("Read the title")
        second = self.paused("Select a page")
        self.book.offered = first.id
        await self.speak("Resume task 2", {"intent": "resume_task"}, {"task_number": "t2"})
        self.assertIs(self.book.current, second)
        self.assertFalse(first.resumed)
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual([e["resumed"] for e in self.output("tasks") if "resumed" in e], [second.id])
        state, questions = self.models.ask.await_args.args[:2]
        self.assertNotIn(first.goal, str(state))
        self.assertNotIn(second.goal, str(questions))

    async def test_spoken_number_words_without_an_offer(self):
        self.paused("First request")
        item = self.paused("Second request")
        await self.speak("请继续第二个任务", {"intent": "resume_task"}, {"task_number": "t2"})
        self.assertIs(self.book.current, item)

    async def test_unknown_or_disputed_reference_cannot_fall_back_to_an_offer(self):
        self.book.offered = self.paused("Only unfinished task").id
        self.book.create("Finished", self.session.frame).status = "finished"
        for text, decision in (
            ("Resume task 2", "t2"),
            ("Resume task 9", "implicit"),
            ("Resume task ２", "t1"),
            ("Resume task 1 or 2", "t1"),
            ("Resume the other one", "unclear"),
            ("Resume task three", "t3"),
            ("Go back", None),
        ):
            with self.subTest(text=text):
                await self.speak(text, {"intent": "resume_task"}, {"task_number": decision})
                self.assertFalse(self.output("action"))
                self.assertIn("number", self.output("reply")[-1]["text"])
        await self.speak("Continue it", {"intent": "resume_task"}, Uncertain("ambiguous"))
        self.assertFalse(self.output("error"))
        self.models.reason.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_unqualified_resume_can_accept_the_offer(self):
        self.paused("First request")
        item = self.paused("Second request")
        self.book.offered = item.id
        await self.speak("Continue", {"intent": "resume_task"}, {"task_number": "implicit"})
        self.assertIs(self.book.current, item)

    async def test_handback_uses_the_named_task_and_requires_a_manual_handoff(self):
        first = self.paused("First request")
        second = self.paused("Second request")
        self.book.interrupted = first
        first.handoff = True
        await self.speak("Take over task 2", {"intent": "handback_task"}, {"task_number": "t2"})
        self.assertFalse(first.resumed or second.resumed)
        self.assertEqual(self.models.ask.await_count, 2)
        second.handoff = True
        await self.speak(
            "Take over task 2",
            {"intent": "handback_task"},
            {"task_number": "t2"},
            {"progress": "remaining"},
        )
        self.assertIs(self.book.current, second)
        self.assertTrue(first.handoff)

    async def test_typed_resume_is_local_and_keeps_the_explicit_id(self):
        self.book.offered = self.paused("First request").id
        item = self.paused("Second request")
        self.send("say", text="/resume 2")
        await self.settle()
        self.assertIs(self.book.current, item)
        self.models.ask.assert_not_awaited()

    async def navigate(self, first, app, *, more=True, foreground=True):
        item = self.paused("Open the destination and inspect its title")
        first.more = more
        self.models.reason.side_effect = [first, plan("click", x=0.5, y=0.6)]
        self.send("say", text="/resume 1")
        await self.settle()
        (proposal,) = self.output("action")
        self.send("receipt", id=proposal["id"], result="ok")
        await self.settle()
        self.send("frame", app=app, window="B", seq=2, image="new", foreground=foreground)
        await self.settle()
        return item

    async def test_open_binds_the_verified_landing_and_only_then_allows_input(self):
        item = await self.navigate(plan("open", target="preview"), "com.apple.Preview")
        self.assertEqual(item.target, ("com.apple.Preview", "B", None))
        self.assertEqual(item.progress[0].outcome, "observed")
        self.assertEqual([e["window"] for e in self.output("action")], ["A", "B"])
        self.assertFalse(self.output("error"))

    async def test_search_replans_on_the_new_browser_surface(self):
        item = await self.navigate(plan("search", query="examples"), "com.google.Chrome")
        self.assertEqual(item.target, ("com.google.Chrome", "B", None))
        self.assertEqual(self.models.reason.await_count, 2)
        self.assertEqual(self.models.reason.await_args.args[1], "new")
        self.assertFalse(self.output("error"))

    async def test_unexpected_app_cannot_become_the_task_target(self):
        item = await self.navigate(plan("open", target="preview"), "other.app")
        self.assertEqual(item.target, ("source", "A", None))
        self.assertEqual(self.models.reason.await_count, 1)
        self.assertTrue(item.needs_review)
        self.assertEqual(len(self.output("action")), 1)

    async def test_navigation_review_uses_the_task_request_not_the_resume_command(self):
        def approve(p, *_):
            p._routine = p.alternatives[0]
            return p._routine

        self.session.settings = replace(self.session.settings, continuous=True)
        self.models.select.side_effect = approve
        self.models.ask.return_value = {"remaining": "yes"}
        item = await self.navigate(plan("open", target="preview"), "com.apple.Preview", more=False)
        self.assertIn(item.goal, self.models.ask.await_args.args[0]["request"])
        self.assertEqual(self.models.reason.await_count, 2)

    async def test_spoken_target_decision_cannot_outlive_the_committed_turn(self):
        item = self.paused("Go to the next page")
        started = asyncio.Event()

        async def decide(state, questions):
            if "intent" in questions:
                return {"intent": "resume_task"}
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return {"task_number": "t1"}

        self.models.ask.side_effect = decide
        self.session.heard("start", "")
        self.session.heard("final", "Resume task 1")
        await asyncio.wait_for(started.wait(), 1)
        self.send("say", text="/tasks")
        await self.settle()
        self.assertFalse(item.resumed)
        self.models.reason.assert_not_awaited()
        self.assertFalse(self.output("action"))

    async def test_explicit_cancel_does_not_retire_the_interrupted_task(self):
        first = self.paused("Read the title")
        other = self.book.create("Wait for completion", self.session.frame, watch=True)
        self.book.interrupted = first
        await self.speak("Cancel task 2", {"intent": "cancel"}, {"task_number": "t2"})
        self.assertEqual(other.status, "cancelled")
        self.assertEqual(first.status, "paused")
        self.assertIs(self.book.interrupted, first)
        self.models.reason.assert_not_awaited()

    async def test_correction_for_another_task_cannot_modify_the_interrupted_one(self):
        first = self.paused("First request")
        second = self.paused("Second request")
        self.book.interrupted = first
        await self.speak(
            "Revise task 2 to include the footer",
            {"intent": "revise_task"},
            {"task_number": "t2", "numeric_reference": "n0"},
        )
        self.assertEqual(first.revision, "")
        self.assertEqual(second.revision, "")
        self.models.reason.assert_not_awaited()
        self.assertIn("/resume", self.output("reply")[-1]["text"])

    async def test_cancel_clears_task_local_evidence_before_the_next_command(self):
        item = self.book.begin("First task", self.session.frame)
        self.session.state.spans.append({"source": "typed", "text": "First instruction", "turn": 0})
        self.session.state.history.append({"action": {"op": "click"}})
        await self.speak("Cancel this task", {"intent": "cancel"}, {"task_number": "implicit"})
        self.assertEqual(item.status, "cancelled")
        self.assertFalse(self.session.history)
        self.assertFalse(self.session.spans)

    async def test_clarification_cannot_retry_an_unconfirmed_effect(self):
        self.session.settings = replace(self.session.settings, continuous=True)
        self.models.reason.side_effect = [
            plan("click", x=0.2, y=0.3),
            Plan(alternatives=[{"op": "ask"}], say="Did the dialog open?"),
            plan("click", x=0.2, y=0.3),
        ]
        self.send("say", text="Open the dialog")
        await self.settle()
        (proposal,) = self.output("action")
        self.send(
            "receipt", id=proposal["id"], result="Input refused", reason="repaint", delivery="unknown"
        )
        await self.settle()
        self.assertEqual(self.book.current.status, "waiting")
        self.assertTrue(self.book.current.needs_review)
        self.send("say", text="No")
        await self.settle()
        self.assertEqual(len(self.output("action")), 1)
        self.assertIn("review", self.output("reply")[-1]["text"])
        self.assertEqual(self.models.reason.await_count, 2)

    async def test_new_takeover_retires_a_detached_tasks_earlier_capture(self):
        item = self.paused("Read the new heading")
        item.interrupt_at(1, self.session.frame, True)
        self.send("frame", app="source", window="A", seq=2, image="before the next edit")
        self.send("takeover", serial=2)
        self.send("frame", app="source", window="A", seq=3, image="")
        self.models.ask.return_value = {"progress": "remaining"}
        self.send("say", text="/resume 1")
        await self.settle()
        self.models.ask.assert_not_awaited()
        self.assertFalse(self.output("action"))
        self.assertIn("fresh view", self.output("reply")[-1]["text"])

    async def test_background_landing_cannot_rebind_the_task(self):
        item = await self.navigate(plan("open", target="preview"), "com.apple.Preview", foreground=False)
        self.assertEqual(item.target, ("source", "A", None))
        self.assertTrue(item.needs_review)
        self.assertEqual(len(self.output("action")), 1)

    async def test_cannot_cancel_the_only_task_for_an_unknown_spoken_number(self):
        item = self.book.begin("Read the title", self.session.frame)
        await self.speak("Cancel task seven", {"intent": "cancel"}, {"task_number": "unclear"})
        self.assertEqual(item.status, "paused")
        self.assertIn("number", self.output("reply")[-1]["text"])
        self.models.reason.assert_not_awaited()

    async def test_amendment_reference_is_distinct_from_numeric_content(self):
        item = self.paused("Read the report")
        await self.speak(
            "Change task 1 to use the 2024 figures",
            {"intent": "revise_task"},
            {"task_number": "t1", "numeric_reference": "n0"},
        )
        self.assertEqual(item.revision, "Change task 1 to use the 2024 figures")
        await self.speak(
            "For task one also include 2025",
            {"intent": "supplement_task"},
            {"task_number": "t1", "numeric_reference": "words"},
        )
        self.assertEqual(item.supplements, ["For task one also include 2025"])
        self.assertFalse(self.output("action"))

    async def test_disputed_number_in_amendment_cannot_change_another_goal(self):
        item = self.paused("Read the report")
        for span in ("n0", "unclear", "none", None):
            await self.speak(
                "Change task 9 to use 1 chart",
                {"intent": "revise_task"},
                {"task_number": "t1", "numeric_reference": span},
            )
            self.assertFalse(item.changes)

    async def test_automatic_return_identifies_parent_before_literal_selection(self):
        self.session.task_updates = True
        parent = self.book.begin("Underline Orbit", self.session.frame)
        self.book.automatic = True
        self.models.ask.return_value = {"intent": "command", "progress": "remaining"}
        self.models.reason.side_effect = [
            Plan(alternatives=[{"op": "done"}], say="Hello"),
            plan("select_text", text="Orbit"),
        ]
        self.send("say", text="/new Say hello")
        await self.settle()
        self.send("frame", app="source", window="A", seq=2, image="fresh")
        await self.settle()
        (action,) = self.output("action")
        self.assertEqual(action["action"]["text"], "Orbit")
        self.assertEqual(
            [e["resumed"] for e in self.events[: self.events.index(action)] if "resumed" in e],
            [parent.id],
        )

    async def test_number_in_a_supplement_is_not_an_implicit_task_switch(self):
        item = self.paused("Read the report")
        self.paused("Second task")
        self.book.interrupted = item
        self.models.reason.return_value = plan()
        await self.speak(
            "Use the 2024 figures",
            {"intent": "supplement_task"},
            {"task_number": "content", "numeric_reference": "none"},
        )
        self.assertEqual(item.supplements, ["Use the 2024 figures"])
        self.assertFalse(self.book.records[2].resumed)
        self.assertEqual(item.status, "finished")

    async def test_second_switch_during_browser_readiness_rejects_the_landing(self):
        self.session.settings = replace(self.session.settings, continuous=True)
        item = await self.navigate(plan("open", target="chrome"), "com.google.Chrome")
        self.send("frame", app="other", window="C", seq=3, image="other")
        self.send("frame", app="com.google.Chrome", window="B", seq=4, image="new")
        self.send(
            "controls", window="B", seq=4, items=[{"id": "c" * 16, "label": "Next", "role": "AXButton"}]
        )
        await self.settle()
        self.assertEqual(item.target, ("source", "A", None))
        self.assertEqual(item.status, "review")
        self.assertEqual(len(self.output("action")), 1)
        self.assertIn("destination changed", self.output("error")[-1]["message"])

    async def test_repeated_resume_requires_the_destination_after_a_verified_launch(self):
        item = self.paused("Open Preview and inspect its title")
        launch = plan("open", target="preview")
        launch.more = True
        reached = asyncio.Event()

        async def reason(state, image, **kwargs):
            if image == "first":
                return launch
            reached.set()
            await asyncio.Event().wait()

        self.models.reason.side_effect = reason
        self.send("say", text="/resume 1")
        await self.settle()
        (proposal,) = self.output("action")
        self.send("receipt", id=proposal["id"], result="ok")
        self.send("frame", app="com.apple.Preview", window="B", seq=2, image="document")
        await asyncio.wait_for(reached.wait(), 1)
        self.send("say", text="/pause")
        await self.settle()
        self.assertFalse(item.needs_review)
        self.send("frame", app="source", window="A", seq=3, image="first")
        self.send("say", text="/resume 1")
        await self.settle()
        self.models.ask.assert_not_awaited()
        self.assertIn("original foreground window", self.output("reply")[-1]["text"])
        self.send("frame", app="com.apple.Preview", window="B", seq=4, image="document")
        self.models.ask.return_value = {"progress": "done"}
        self.send("say", text="/resume 1")
        await self.settle()
        self.assertEqual(item.status, "finished")
        self.assertEqual(len(self.output("action")), 1)
        self.assertEqual(self.models.ask.await_args.args[2], "document")
