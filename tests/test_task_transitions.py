"""No live services or host input. Exercise receipt, observation and task lifecycle together."""

import asyncio
import base64
import io
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from PIL import Image

from doppio.core.workflows.task_constraints import check_constraint, verify_transition
from doppio.domain.actions import Click, OutcomeOutline, Plan
from doppio.domain.decisions import InvalidPlan, Rejected
from doppio.runtime import Session
from tests.test_backend import config


def picture(color):
    buf = io.BytesIO()
    Image.new("RGB", (320, 180), color).save(buf, "JPEG")
    return base64.b64encode(buf.getvalue()).decode()


class TaskTransitions(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.policy = AsyncMock()
        self.policy.config = config()
        self.policy.metric = Mock()
        self.policy.outline.return_value = OutcomeOutline()
        self.policy.select.side_effect = lambda plan, *_: plan.alternatives[0]
        self.events = []
        self.s = Session(self.policy, self.events.append)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True)
        self.s.settings = replace(self.s.settings, pace=0)

    def send(self, event, **fields):
        self.s.accept(dict(event=event, epoch=1, **fields))

    def resumed(self):
        self.send("frame", seq=1, app="editor", window="A", image=picture("white"))
        task = self.s.tasks.begin("Change the foreground color", self.s.frame)
        task.amend("", "", constraint="Preserve background color")
        task.resumed = True
        return replace(self.s._work(), task=task, ui=Mock(turn=2))

    async def test_constraint_requires_current_positive_decision_before_dispatch(self):
        work = self.resumed()
        click = Click(op="click", x=0.3, y=0.5)
        self.policy.ask.return_value = {"constraint_check": "within"}
        await check_constraint(work, self.s.frame, click)
        state = self.policy.ask.await_args.args[0]
        self.assertIn("Preserve background color", state["current_request"])
        self.assertEqual(state["proposal"], click.model_dump())
        for vote in ("outside", "unknown", None):
            self.policy.ask.return_value = {"constraint_check": vote}
            with self.assertRaises(Rejected):
                await check_constraint(work, self.s.frame, click)
        self.assertFalse(work.task.proposals)

    async def test_constraint_vote_cannot_survive_a_new_goal(self):
        work = self.resumed()

        async def changed(*args):
            work.task.amend("Reformat", "")
            return {"constraint_check": "within"}

        self.policy.ask.side_effect = changed
        with self.assertRaises(Rejected):
            await check_constraint(work, self.s.frame, Click(op="click", x=0.3, y=0.5))

    async def test_constrained_terminal_requires_changed_view_and_both_checks(self):
        work = self.resumed()
        before = self.s.frame
        task = work.task
        task.propose(dict(op="click", x=0.3, y=0.5), False)
        task.acknowledge(True)
        self.send("frame", seq=2, app="editor", window="A", image=picture("blue"))
        after = self.s.frame
        self.assertFalse(await verify_transition(work, before, after))
        task.observed()
        self.assertFalse(await verify_transition(work, after, after))
        self.policy.ask.assert_not_awaited()
        for result, transition in (("visible", "valid"), ("unknown", "valid"), ("visible", "unknown")):
            self.policy.ask.return_value = dict(final_results=result, transition=transition)
            self.assertEqual(
                await verify_transition(work, before, after),
                result == "visible" and transition == "valid",
            )

        async def repaint(*args):
            self.send("frame", seq=3, app="editor", window="A", image=picture("red"))
            return dict(final_results="visible", transition="valid")

        self.policy.ask.side_effect = repaint
        self.assertFalse(await verify_transition(work, before, after))

    async def test_silent_stop_needs_visible_result_transition_and_no_reply_due(self):
        work = self.resumed()
        before = self.s.frame
        task = work.task
        task.propose(dict(op="click", x=0.3, y=0.5), False)
        task.acknowledge(True)
        self.send("frame", seq=2, app="editor", window="A", image=picture("blue"))
        task.observed()
        after = self.s.frame
        yes = dict(transition="valid", final_results="visible", stop="complete")
        for key in ("stop", "transition", "final_results"):
            self.policy.ask.return_value = yes | {key: "unknown"}
            self.assertFalse(await verify_transition(work, before, after, check_stop=True))
        self.policy.ask.return_value = yes
        self.assertTrue(await verify_transition(work, before, after, check_stop=True))
        task.progress[-1].protected = True
        self.assertFalse(await verify_transition(work, before, after, check_stop=True))

    async def test_new_local_result_requires_single_observed_input_and_unchanged_memory(self):
        self.send("frame", seq=1, app="editor", window="A", image=picture("white"))
        before = self.s.frame
        task = self.s.tasks.begin("Change contrast", before)
        work = replace(self.s._work(), task=task, ui=Mock(turn=1))
        task.propose(dict(op="click", x=0.2, y=0.3), False)
        task.acknowledge(True)
        self.send("frame", seq=2, app="editor", window="A", image=picture("blue"))
        after = self.s.frame
        self.assertFalse(await verify_transition(work, before, after, check_stop=True))
        task.observed()
        votes = dict(transition="valid", final_results="visible", stop="complete")
        self.policy.ask.return_value = votes
        self.assertTrue(await verify_transition(work, before, after, check_stop=True))

        async def supersede(*args):
            work.state.summarize(work.state.memory)
            return votes

        self.policy.ask.side_effect = supersede
        self.assertFalse(await verify_transition(work, before, after, check_stop=True))
        task.propose(dict(op="click", x=0.4, y=0.3), False)
        task.acknowledge(True)
        task.observed()
        self.policy.ask.reset_mock()
        self.assertFalse(await verify_transition(work, before, after, check_stop=True))
        self.policy.ask.assert_not_awaited()

    async def resume_with_click(self, allowed, final, *, command=None):
        self.send("frame", seq=1, app="editor", window="A", image=picture("blue"))
        item = self.s.tasks.create("Adjust contrast", self.s.frame)
        item.status = "paused"
        if not command:
            item.amend("", "", constraint="Do not change the background")
        plan = Plan(alternatives=[dict(op="click", x=0.4, y=0.6)], more=False)
        plan._goal = "gesture"
        self.policy.reason.return_value = plan

        async def decide(state, questions, *args):
            if "progress" in questions:
                return {"progress": "remaining"}
            if "constraint_check" in questions:
                return {"constraint_check": allowed}
            if "transition" in questions:
                return {"transition": final, "final_results": "visible"}
            return {"intent": "resume_task"}

        self.policy.ask.side_effect = decide

        def output(event):
            self.events.append(event)
            if event["event"] == "action":
                loop = asyncio.get_running_loop()
                loop.call_soon(lambda: self.send("receipt", id=event["id"], result="ok"))
                loop.call_soon(
                    lambda: self.send("frame", seq=3, app="editor", window="A", image=picture("red"))
                )

        self.s.output = output
        self.send("frame", seq=2, app="editor", window="A", image=picture("white"))
        self.send("say", text=command or "/resume 1")
        async with asyncio.timeout(4):
            await asyncio.gather(self.s.jobs["work"], return_exceptions=True)
            await asyncio.sleep(0)
        self.policy.reason.assert_awaited_once()
        return item

    async def test_detail_veto_blocks_the_first_action(self):
        item = await self.resume_with_click("outside", "valid", command="/detail Keep the background")
        self.assertEqual(item.changes, [("detail", "Keep the background")])
        self.assertIn("Keep the background", self.policy.ask.await_args.args[0]["current_request"])
        self.assertIn("constraint_check", self.policy.ask.await_args.args[1])
        self.assertEqual(item.proposals, 0)
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_revision_checks_transition_before_crediting_a_click(self):
        item = await self.resume_with_click(
            "within", "unknown", command="/revise Adjust contrast without changing the background"
        )
        self.assertEqual(item.changes[0][0], "revision")
        self.assertIn("transition", self.policy.ask.await_args.args[1])
        self.assertEqual(item.proposals, 1)
        self.assertIsNone(item.completion)
        self.assertEqual(item.status, "review")

    async def test_new_plan_restriction_vetoes_its_first_click(self):
        self.send("frame", seq=1, app="editor", window="A", image=picture("blue"))
        self.policy.reason.return_value = Plan(
            alternatives=[dict(op="click", x=0.4, y=0.6)],
            subgoals=["Adjust contrast"],
            constraints=["Keep the background"],
        )
        self.policy.ask.return_value = {"intent": "command", "constraint_check": "unknown"}
        self.send("say", text="Adjust contrast. Keep the background")
        with self.assertRaisesRegex(Rejected, "task restrictions"):
            await asyncio.wait_for(self.s.jobs["work"], 2)
        state, questions, _ = self.policy.ask.await_args.args
        self.assertIn("constraint_check", questions)
        self.assertEqual(state["constraints"], ("Keep the background",))
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    async def test_constraint_denial_never_dispatches_or_retries(self):
        item = await self.resume_with_click("outside", "valid")
        self.assertTrue(
            any("constraint_check" in call.args[1] for call in self.policy.ask.await_args_list)
        )
        self.assertFalse(any(e["event"] == "action" for e in self.events))
        self.assertNotEqual(item.status, "finished")

    async def test_resume_terminal_click_preserves_visual_proof(self):
        item = await self.resume_with_click("within", "valid")
        self.assertEqual(item.proposals, 1)
        self.assertEqual(item.completion, "visual")
        self.assertEqual(item.status, "finished")

    async def test_resume_terminal_click_never_falls_back_to_gesture(self):
        item = await self.resume_with_click("within", "unknown")
        self.assertEqual(item.proposals, 1)
        self.assertIsNone(item.completion)
        self.assertEqual(item.status, "review")

    async def correction_after_review(
        self, replacement, *, repaint=False, failure=InvalidPlan, panels=False
    ):
        self.send("frame", seq=1, app="editor", window="A", image=picture("white"))
        first = Plan(
            alternatives=[dict(op="click", x=0.25, y=0.4)],
            more=True,
            **{"phases" if panels else "subgoals": ["Show labels", "enable grid"]},
        )
        first._goal = "sequence"
        posted = []

        async def reason(state, *args, **kwargs):
            if not posted:
                return first
            if not state.get("correct_plan_format"):
                raise failure()
            if repaint:
                self.send("frame", seq=9, app="editor", window="A", image=picture("green"))
            if not replacement:
                raise InvalidPlan()
            return Plan(alternatives=[replacement])

        async def decide(state, prompts, *args):
            if "progress" in prompts:
                complete = len(posted) == 2
                return dict(
                    progress="done" if complete else "remaining",
                    **{
                        "p1" if panels else "g1": "visible",
                        "p2" if panels else "g2": "visible" if complete else "remaining",
                    },
                    continuity="same",
                )
            return {"intent": "command"}

        def output(event):
            self.events.append(event)
            if event["event"] == "action":
                posted.append(event["id"])
                seq = len(posted) + 1
                loop = asyncio.get_running_loop()
                loop.call_soon(lambda: self.send("receipt", id=event["id"], result="ok"))
                loop.call_soon(
                    lambda: self.send(
                        "frame",
                        seq=seq,
                        app="editor",
                        window="A",
                        image=picture("red" if seq == 2 else "blue"),
                    )
                )

        self.policy.ask.side_effect = decide
        self.policy.reason.side_effect = reason
        self.s.output = output
        self.send("say", text="Show labels and enable grid")
        async with asyncio.timeout(4):
            await asyncio.gather(self.s.jobs["work"], return_exceptions=True)
            await asyncio.sleep(0)
        return self.s.tasks.records[1], len(posted)

    async def test_new_step_can_correct_format_once_after_visual_review(self):
        task, count = await self.correction_after_review(dict(op="click", x=0.74, y=0.4))
        self.assertEqual((count, task.status), (2, "finished"))
        self.assertEqual(self.policy.reason.await_count, 3)
        first, later, corrected = [call.args[0] for call in self.policy.reason.await_args_list]
        self.assertNotIn("reviewed_remainder", first)
        self.assertEqual(later["reviewed_remainder"]["pending"], [{"index": 2, "result": "enable grid"}])
        self.assertEqual(corrected, later | {"correct_plan_format": True})
        self.assertEqual(self.policy.select.await_count, 2)

    async def test_phase_planner_omits_old_points_but_the_reviewer_keeps_the_original_record(self):
        task, count = await self.correction_after_review(dict(op="click", x=0.74, y=0.4), panels=True)
        self.assertEqual((count, task.status), (2, "finished"))
        for call in self.policy.reason.await_args_list[1:]:
            entry = call.args[0]["recent_operations"][-1]
            self.assertEqual(entry["action"], {"op": "click"})
            self.assertIn("receipt", entry)
        review = self.policy.select.await_args.args[1]
        self.assertNotIn("reviewed_remainder", review)
        self.assertEqual(review["recent_operations"][-1]["action"]["x"], 0.25)

    async def test_correction_cannot_upgrade_to_multiple_clicks(self):
        task, count = await self.correction_after_review(
            dict(op="click", x=0.74, y=0.4, button="double")
        )
        self.assertEqual(
            (count, self.policy.reason.await_count, self.policy.select.await_count), (1, 3, 1)
        )
        self.assertIsNone(task.completion)

    async def test_malformed_correction_is_terminal(self):
        task, count = await self.correction_after_review(None)
        self.assertEqual((count, self.policy.reason.await_count), (1, 3))
        self.assertIsNone(task.completion)

    async def test_correction_never_replays_the_previous_click(self):
        task, count = await self.correction_after_review(dict(op="click", x=0.25, y=0.4))
        self.assertEqual((count, self.policy.reason.await_count), (1, 3))
        self.assertIsNone(task.completion)

    async def test_repaint_invalidates_the_corrected_step_before_selection(self):
        task, count = await self.correction_after_review(dict(op="click", x=0.74, y=0.4), repaint=True)
        self.assertEqual(
            (count, self.policy.reason.await_count, self.policy.select.await_count), (1, 3, 1)
        )
        self.assertIsNone(task.completion)

    async def test_action_refusal_never_triggers_correction(self):
        task, count = await self.correction_after_review(None, failure=Rejected)
        self.assertEqual((count, self.policy.reason.await_count), (1, 2))
        self.assertIsNone(task.completion)
