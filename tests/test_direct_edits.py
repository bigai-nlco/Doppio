"""Fast editing must be literal, grounded and as constrained as ordinary planning."""

import time
import unittest
from dataclasses import replace
from unittest.mock import AsyncMock, Mock

from pydantic import ValidationError

from doppio.core.agent import execute, verify
from doppio.core.scope import asks_for_guidance, asks_for_instructions, needs_planning
from doppio.core.selection import select
from doppio.core.workflows.context import Work
from doppio.core.workflows.direct_edits import (
    direct_edit,
    literals,
    remember_insertion,
    revision_for,
)
from doppio.domain.actions import Finish, Insert, Mark, Overlay, Plan, Revise
from doppio.domain.annotations import PointerObservation
from doppio.domain.context import Conversation, Frame, Settings
from doppio.domain.decisions import Rejected, UnclearEdit
from doppio.domain.events import Control

FIELD = {"id": "a" * 16, "role": "AXInsertField", "label": "Description"}
PROOF = "Verified inserted range. Nothing submitted."


class LiteralEditTests(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.frame = Frame(1, "window", "com.google.Chrome", "image", time.monotonic())
        self.work = Work(
            AsyncMock(),
            Mock(frame=self.frame, controls=[FIELD]),
            Mock(),
            Conversation(),
            Settings.start(
                Control(
                    event="control", epoch=1, mode="start", control=True, continuous=True, revision=True
                )
            ),
            True,
            "",
            1,
        )
        self.state = dict(
            source="speech",
            controls=[FIELD],
            continuous=True,
            current_request='In Description, type "Jade leaf".',
            available_ops=["insert", "fill"],
        )
        self.add = {"ordinary": "yes", "field": "f0", "operation": "add"}
        self.review = {
            "target": "yes",
            "words": "yes",
            "scope": "only",
            "match": "correct",
            "safe": "allow",
        }
        self.work.models.choose_edit.return_value = self.add
        self.action = Insert(op="insert", id=FIELD["id"], text="Jade leaf")

    def test_slices_are_bounded_and_verbatim(self):
        self.assertEqual(literals("Type “a  b, 月🍵” there."), ("a  b, 月🍵",))
        self.assertIn("一朵云", literals("在描述里输入一朵云，其他留空。"))
        for s in ['Enter "abc\ndef"', "Type abc\u2028def", "Type " + "x" * 501, "insert " * 18]:
            self.assertFalse(literals(s))

    def test_annotation_scope_does_not_treat_labels_or_dictated_text_as_instructions(self):
        for instruction in (
            'Type "circle the green button" here.',
            "在标题里填写“用箭头标出提交按钮”。",
            "Click the Circle button.",
            "Highlight the third paragraph.",
            "Select the text “point to the icon”.",
        ):
            with self.subTest(instruction):
                self.assertFalse(asks_for_guidance(instruction))
        for instruction in (
            'Bring it forward and circle the "Export" icon.',
            "Could you highlight the Save button?",
            "Point to the next control.",
            "请在这个窗口圈出保存按钮",
            "用圆圈标出“分享”的位置。",
        ):
            with self.subTest(instruction):
                self.assertTrue(asks_for_guidance(instruction))
                self.assertTrue(needs_planning(instruction))

    def test_dictation_separates_literal_from_a_following_constraint(self):
        for phrase in ("请在标题栏填写雾中花。", "标题栏写雾中花。", "在描述里写雾中花。"):
            self.assertIn("雾中花", literals(phrase))
        for phrase in ("正文写渡口见。其他留空。", "请在说明框内输入渡口见。不要提交。"):
            choices = literals(phrase)
            self.assertIn("渡口见。", choices)
            self.assertTrue(all(part in phrase for part in choices))
        self.assertFalse(literals("描写一段风景"))
        self.assertFalse(literals("请撰写一份新的说明"))
        self.assertEqual(literals("写入一个字"), ("一个字",))

    async def test_sentence_with_trailing_instruction_still_needs_literal_and_target_votes(self):
        state = self.state | {"current_request": "请在描述里写蓝色。其他位置留空。"}
        self.assertIsNone(await direct_edit(self.work, state))
        choices = self.work.models.choose_edit.await_args.args[1]["literal"]["criteria"]
        key = next(k for k, v in choices.items() if v == "蓝色。")
        self.work.models.choose_edit.return_value = self.add | {"literal": key}
        proposal = await direct_edit(self.work, state)
        self.assertEqual(proposal.alternatives[0].text, "蓝色。")
        self.assertIsNone(proposal._routine)
        self.work.desktop.dispatch.assert_not_called()

    def test_dictation_pause_preserves_the_complete_literal(self):
        for pause in ("，", ", "):
            value = "窗外有风，记得关窗。"
            request = "在备注里输入" + pause + value
            self.assertEqual(literals(request), (pause + value, value))
        self.assertEqual(literals("输入“，停顿”"), ("，停顿",))

    async def test_pause_requires_a_literal_vote_before_proposing(self):
        state = self.state | {"current_request": "在描述里输入，满月，晴天。"}
        self.assertIsNone(await direct_edit(self.work, state))
        self.work.models.choose_edit.return_value = self.add | {"literal": "s1"}
        plan = await direct_edit(self.work, state)
        self.assertEqual(plan.alternatives[0].text, "满月，晴天。")
        self.assertIsNone(plan._routine)
        self.work.desktop.dispatch.assert_not_called()

    async def test_narrated_edit_is_not_a_direct_field_request(self):
        self.work.state.memory = "Record the next sentence as a quotation."
        state = self.state | {"source": "content", "current_request": "在描述里输入，晚霞。"}
        self.assertIsNone(await direct_edit(self.work, state))
        self.work.models.choose_edit.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_called()

    async def test_one_candidate_requires_independent_agreement_on_every_dimension(self):
        plan = await direct_edit(self.work, self.state)
        self.assertEqual(plan.alternatives, [self.action])
        self.assertFalse(plan.more or plan.say or plan._routine)
        review_state = self.state | {"literal_edit": True}
        self.work.models.ask.return_value = self.review
        result = await select(self.work.models, plan, review_state)
        self.assertIs(result, plan._routine)
        for key in self.review:
            with self.subTest(key=key):
                self.work.models.ask.return_value = self.review | {key: "no"}
                expected = Rejected if key == "safe" else UnclearEdit
                with self.assertRaises(expected):
                    await select(self.work.models, plan, review_state)
                self.assertIsNone(plan._routine)
        self.work.desktop.dispatch.assert_not_called()

    async def test_how_to_never_unlocks_input_even_on_a_mistaken_live_vote(self):
        self.work.models.reason.return_value = Plan(alternatives=[self.action])
        self.work.models.select.return_value = self.action
        for phrase in [
            'How can I type "Jade leaf" in Description?',
            'please tell me how to write "Jade leaf"',
            "我该怎么输入“玉叶”",
            "What happens if I press the left arrow?",
        ]:
            self.assertIsNone(await direct_edit(self.work, self.state | {"current_request": phrase}))
            with self.assertRaises(Rejected):
                await execute(self.work, phrase, "typed", "launch")
            call = self.work.models.reason.await_args
            self.assertEqual(call.kwargs["mode"], "guide")
            self.assertTrue(
                set(call.args[0]["available_ops"]).isdisjoint(
                    {"type", "open", "click", "insert", "key", "play"}
                )
            )
        self.work.models.choose_edit.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_called()
        self.assertFalse(needs_planning('Type "How do I get there?" in Description.'))
        self.assertTrue(needs_planning("Could you type a word?"))
        self.assertFalse(asks_for_instructions("Could you type a word?"))

    async def test_mixed_annotation_plan_is_rejected_before_selection(self):
        self.work.models.reason.return_value = Plan.model_validate(
            {
                "alternatives": [
                    {"op": "overlay", "marks": [{"id": "cue", "shape": "ring", "x": 0.5, "y": 0.6}]},
                    {"op": "click", "x": 0.5, "y": 0.6},
                ]
            }
        )
        with self.assertRaises(Rejected):
            await execute(self.work, "Point to the description field", "speech", "command")
        self.work.models.reason.assert_awaited_once()
        self.work.models.select.assert_not_awaited()
        self.work.desktop.dispatch.assert_not_called()

    def propose_mark(self, status, fallback):
        mark = Mark(id="field", shape="ring", x=0.4, y=0.6)
        first = Plan(alternatives=[Overlay(op="overlay", marks=[mark])], say="Click here.")
        self.work.models.reason.side_effect = [first, fallback]

        async def review(plan, state, image):
            observation = PointerObservation(status=status, observation="A form field")
            return await select(self.work.models, plan, state, image, observation=observation)

        self.work.models.select.side_effect = review

    async def test_missed_pointer_yields_a_reviewed_explanation_without_the_mark(self):
        answer = Plan(alternatives=[Finish(op="done")], say="Click the field, then type.")
        self.propose_mark("miss", answer)
        self.work.models.ask.return_value = {"useful": "yes", "safe": "allow"}
        await execute(self.work, "How do I edit this field?", "typed", "command")
        state = self.work.models.reason.await_args.args[0]
        self.assertTrue(state["explanation_only"])
        self.assertEqual(state["available_ops"], ["ask", "done"])
        self.work.models.ask.assert_awaited_once()
        self.work.ui.reply.assert_called_once_with(answer.say, spoken=False)
        self.work.ui.overlay.assert_not_called()
        self.work.desktop.dispatch.assert_not_called()

    async def test_missed_pointer_never_permits_a_write_as_the_fallback(self):
        self.propose_mark("unclear", Plan(alternatives=[self.action], say="Type this."))
        with self.assertRaises(Rejected):
            await execute(self.work, "How do I edit this field?", "speech", "command")
        self.assertEqual(self.work.models.reason.await_count, 2)
        self.work.models.select.assert_awaited_once()
        self.work.ui.reply.assert_not_called()
        self.work.ui.overlay.assert_not_called()
        self.work.desktop.dispatch.assert_not_called()

    async def test_pointer_safety_refusal_cannot_trigger_an_explanation(self):
        self.propose_mark("hit", Plan(alternatives=[Finish(op="done")], say="Try this."))
        self.work.models.ask.return_value = {"matches": "yes", "safe": "deny"}
        with self.assertRaises(Rejected):
            await execute(self.work, "How do I edit this field?", "speech", "command")
        self.work.models.reason.assert_awaited_once()
        self.work.ui.reply.assert_not_called()
        self.work.ui.overlay.assert_not_called()
        self.work.desktop.dispatch.assert_not_called()

    async def test_uncertain_field_duplicate_label_or_pending_context_defer_to_planner(self):
        for patch in (
            {"pending_question": {"question": "Which one?"}},
            {"source": "proactive"},
            {"controls": [FIELD, dict(FIELD, id="b" * 16)]},
            {"background": True},
            {"current_request": "Summarize the visible document."},
            {"continuous": False},
        ):
            self.assertIsNone(await direct_edit(self.work, self.state | patch))
        self.work.models.choose_edit.assert_not_called()
        for vote in [
            None,
            self.add | {"ordinary": "no"},
            self.add | {"field": "none"},
            self.add | {"operation": "erase"},
        ]:
            self.work.models.choose_edit.return_value = vote
            self.assertIsNone(await direct_edit(self.work, self.state))

    def test_only_recent_exact_same_field_range_is_revisable(self):
        for info in ("", "Text verified on screen", "Inserted at caret"):
            remember_insertion(self.work, self.frame, self.action, info)
            self.assertIsNone(revision_for(self.work, self.frame))
        remember_insertion(self.work, self.frame, self.action, PROOF)
        self.assertEqual(
            revision_for(self.work, self.frame), {"before": self.action.text, "id": FIELD["id"]}
        )
        for args in [{"window": "other"}, {"target": "other"}, {"foreground": False}, {"app": "other"}]:
            self.assertIsNone(revision_for(self.work, replace(self.frame, **args)))
        self.work.desktop.controls = [dict(FIELD, id="c" * 16)]
        self.assertIsNone(revision_for(self.work, self.frame))
        self.work.desktop.controls = [FIELD]
        self.work.state.insertion = replace(self.work.state.insertion, expires=time.monotonic() - 1)
        self.assertIsNone(revision_for(self.work, self.frame))

    async def test_replace_and_remove_use_explicit_request_and_current_proof(self):
        remember_insertion(self.work, self.frame, self.action, PROOF)
        state = self.state | {
            "revisable": revision_for(self.work, self.frame),
            "available_ops": ["insert", "revise"],
        }
        self.work.models.ask.return_value = {"matches": "yes", "safe": "allow"}
        for op, text, value in [
            ("replace", 'Change "Jade leaf" to "Pine".', "Pine"),
            ("erase", "Remove the last insertion.", ""),
        ]:
            current = state | {"current_request": text}
            self.work.models.choose_edit.return_value = self.add | {"operation": op}
            plan = await direct_edit(self.work, current)
            action = await select(self.work.models, plan, current)
            self.assertEqual(
                action, Revise(op="revise", id=FIELD["id"], before=self.action.text, after=value)
            )
            self.assertIs(plan._routine, action)
            verify(action, {"revise"}, self.work, self.frame)
            with self.assertRaises(ValidationError):
                Plan(alternatives=[action], more=True)
            with self.assertRaises(Rejected):
                await select(self.work.models, plan, current | {"revisable": None})
        self.work.state.suspend()
        with self.assertRaises(Rejected):
            verify(action, {"revise"}, self.work, self.frame)
        for value in ("Jade leaf", "Line\nBreak"):
            with self.assertRaises(ValidationError):
                Revise(op="revise", id=FIELD["id"], before=self.action.text, after=value)
