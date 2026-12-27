"""Offline replay through the desktop gateway, commitment and writer boundary."""

import asyncio
import unittest
from unittest.mock import AsyncMock, Mock

from doppio.domain.actions import Finish, Plan, SelectText
from doppio.domain.capabilities import EDITOR_KEYS
from doppio.domain.decisions import Rejected
from doppio.providers.choices import Abstained
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session
from tests.test_backend import config, plan


class ActionTable(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        self.events = []
        cfg = config()
        cfg.decision.images = True
        self.models = DesktopModels(cfg, Mock())
        self.models._decision = AsyncMock()
        self.models._reasoning = AsyncMock()
        self.models._reasoning.reason.return_value = plan()
        self.session = Session(self.models, self.events.append)
        self.addAsyncCleanup(self.session.close)
        self.send("control", mode="start", control=True, continuous=True, apps=["preview", "chrome"])
        self.app = "com.adobe.PremierePro"
        self.field = {"role": "AXEmptyField", "label": "Title", "id": "f" * 16}

    def send(self, event, **data):
        self.session.accept({"epoch": 1, "event": event, **data})

    def observe(self, scope, items=None, seq=1):
        self.send("frame", app=self.app, window="w", seq=seq, image="frame" + str(seq))
        self.send("controls", window="w", seq=seq, items=items or [], shortcut_scope=scope)

    async def actions(self):
        for _ in range(18):
            await asyncio.sleep(0)
        return [e for e in self.events if e["event"] == "action"]

    def key_vote(self, scope, index):
        self.observe(scope)
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="tool",
                direct_scope="single",
                table_tool=f"k{index}",
            ),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
            dict(goal="gesture"),
        ]

    async def test_conversation_discards_a_competing_direct_nomination(self):
        self.observe("timeline")
        self.models._decision.ask.side_effect = [
            Abstained(
                dict(
                    intent="reply_only",
                    composition="single",
                    direct_target="tool",
                    direct_scope="single",
                    table_tool="k2",
                )
            ),
            dict(useful="yes", safe="allow"),
        ]
        self.models._reasoning.reason.return_value = Plan(alternatives=[{"op": "done"}], say="Welcome")
        self.send("say", text="Thanks")
        self.assertFalse(await self.actions())
        self.assertFalse(self.session.tasks.records)
        self.models._reasoning.resolve.assert_not_awaited()
        state, image = self.models._reasoning.reason.await_args.args[:2]
        self.assertTrue(state["reply_only"])
        self.assertEqual(image, "")
        self.assertEqual(
            [event["text"] for event in self.events if event["event"] == "reply"], ["Welcome"]
        )

    async def test_committed_button_menu_shares_one_visual_review_without_label_leak(self):
        self.app = "example.converter"
        buttons = [
            dict(self.field, role="AXButton", label=name, id=k * 16)
            for k, name in (("b", "Render"), ("c", "Export"))
        ]
        self.observe(None, buttons + [dict(self.field, role="AXLink", label="Help")])
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="visible",
                direct_scope="outcome",
            ),
            Abstained(dict(pick="a1", check_a1="allow", scope_a1="routine")),
        ]
        self.send("say", text="Produce a copy of the current result")
        (action,) = await self.actions()
        self.assertEqual(action["action"], {"op": "press", "id": "c" * 16})
        self.assertTrue(action["routine"])
        intent, review = self.models._decision.ask.await_args_list
        self.assertEqual(intent.args[2], "")
        self.assertNotIn("Export", str(intent))
        self.assertIn("Export", review.args[1]["pick"]["criteria"]["a1"])
        self.assertNotIn("Help", str(review.args[1]["pick"]))
        self.assertEqual(review.args[2], "frame1")
        self.models._reasoning.resolve.assert_not_called()
        self.models._reasoning.reason.assert_not_called()

    async def test_new_self_contained_edit_after_clarification_needs_current_literal_and_review(self):
        self.app = "example.writer"
        self.session.state.ask("Edit that passage", "Which one?", None)
        self.observe(None, [dict(self.field, role="AXFocusedField")])
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="range",
                direct_scope="single",
                table_span="s0",
                table_style="bold_on",
                new_edit="yes",
            ),
            dict(matches="yes", safe="allow", scope_a0="routine"),
        ]
        self.send("say", text='Make "Aube" bold')
        (action,) = await self.actions()
        self.assertEqual(action["action"]["text"], "Aube")
        self.assertIn("new_edit", self.models._decision.ask.await_args_list[0].args[1])
        self.assertIsNone(self.session.state.clarification)
        self.models._reasoning.reason.assert_not_called()

    async def test_pending_answer_does_not_inherit_a_prior_range_or_an_unconfirmed_style(self):
        self.app = "example.writer"
        self.session.state.ask("Edit that passage", "Which one?", None)
        self.observe(None, [dict(self.field, role="AXFocusedField")])
        self.models._decision.ask.return_value = dict(
            intent="command",
            composition="single",
            routing="general",
            direct_target="range",
            direct_scope="single",
            table_span="s0",
            table_style="bold_on",
            new_edit="no",
        )
        self.models._reasoning.reason.side_effect = Rejected("Clarification required")
        self.send("say", text="The first one")
        self.assertEqual(await self.actions(), [])
        self.models._reasoning.reason.assert_awaited_once()
        self.assertIn("pending_question", self.models._reasoning.reason.await_args.args[0])

    async def test_tool_scope_can_share_intent_but_never_replaces_live_review(self):
        self.observe("timeline")
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="tool",
                direct_scope="single",
                table_tool="k7",
                tool_goal="gesture",
            ),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
        ]
        self.send("say", text="Press Command K once")
        (action,) = await self.actions()
        self.assertEqual(action["action"]["key"], "k")
        first, visual = self.models._decision.ask.await_args_list
        self.assertIn("tool_goal", first.args[1])
        self.assertEqual(first.args[2], "")
        self.assertIn("check_a0", visual.args[1])
        self.assertEqual(visual.args[2], "frame1")
        self.models._reasoning.resolve.assert_not_called()

    async def test_premiere_eligible_timeline_command_is_batched_and_visually_reviewed(self):
        self.key_vote("timeline", 7)
        self.send("say", text="Press the shortcut to split targeted tracks at the playhead once")
        (action,) = await self.actions()
        self.assertEqual(action["action"], {"op": "key", "key": "k", "modifiers": ["cmd"]})
        self.assertTrue(action["routine"])
        first, review, scope = self.models._decision.ask.await_args_list
        self.assertIn("table_tool", first.args[1])
        self.assertEqual(first.args[2], "")
        self.assertEqual(review.args[2], "frame1")
        self.assertTrue({"pick", "check_a0", "scope_a0"} <= review.args[1].keys())
        self.models._reasoning.reason.assert_not_awaited()
        self.models._reasoning.resolve.assert_not_awaited()
        self.assertFalse(any(row[1] == "delete" for items in EDITOR_KEYS.values() for row in items))

        self.assertNotIn("goal", review.args[1])
        self.assertEqual(set(scope.args[1]), {"goal"})
        self.assertEqual(set(scope.args[0]), {"current_request"})
        self.assertEqual(scope.args[2], "")
        self.send("receipt", id=action["id"], result="ok", info="Posted")
        await self.actions()
        self.models.metric.assert_any_call("gesture_done", 1)
        self.assertNotIn("goal_act", [c.args[0] for c in self.models.metric.call_args_list])

    async def test_one_tool_can_require_an_outcome_instead_of_a_gesture(self):
        self.observe("drawing")
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="tool",
                direct_scope="single",
                table_tool="k2",
            ),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
            dict(goal="outcome"),
        ]
        self.send("say", text="Fit the entire document in view")
        (action,) = await self.actions()
        self.assertIn("goal", self.models._decision.ask.await_args_list[-1].args[1])
        self.send("receipt", id=action["id"], result="ok", info="Posted")
        await self.actions()
        self.models.metric.assert_any_call("goal_act", 1)
        self.assertNotIn("gesture_done", [c.args[0] for c in self.models.metric.call_args_list])
        self.models._reasoning.resolve.assert_not_called()

    async def test_drawing_tools_use_the_same_policy(self):
        self.app = "com.adobe.illustrator"
        self.key_vote("drawing", 1)
        self.send("say", text="Activate direct selection")
        (action,) = await self.actions()
        self.assertEqual(action["action"], {"op": "key", "key": "a", "modifiers": []})
        self.models._reasoning.reason.assert_not_awaited()

    async def test_conjoined_objects_can_share_one_reviewed_tool_but_actions_cannot(self):
        self.observe("timeline")
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="tool",
                direct_scope="single",
                table_extent="one",
                table_tool="k8",
            ),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
            dict(goal="outcome"),
        ]
        self.send(
            "say", text="Split the picture and sound on all tracks at the playhead with one shortcut."
        )
        (action,) = await self.actions()
        self.assertEqual(action["action"], dict(op="key", key="k", modifiers=["cmd", "shift"]))
        first, review, goal = self.models._decision.ask.await_args_list
        self.assertEqual(goal.args[2], "")
        self.assertEqual(set(first.args[1]["direct_target"]["criteria"]), {"tool", "plan"})
        self.assertIn("all unlocked tracks", review.args[0]["workspace_command"])
        self.assertEqual(review.args[2], "frame1")
        self.models._reasoning.reason.assert_not_awaited()
        self.models._reasoning.resolve.assert_not_awaited()

    async def test_multiple_commands_cannot_use_a_coordinated_tool_nomination(self):
        self.observe("drawing")
        self.models._decision.ask.return_value = dict(
            intent="command",
            composition="single",
            routing="general",
            direct_target="tool",
            direct_scope="single",
            table_extent="multiple",
            table_tool="k0",
        )
        self.send("say", text="Switch tools and fit the artboard.")
        self.assertFalse(await self.actions())
        self.models._reasoning.reason.assert_awaited_once()

    async def test_coordinated_abstentions_use_one_constrained_resolution(self):
        self.observe("timeline")
        self.models._decision.ask.side_effect = [
            Abstained(dict(intent="command", composition="single", routing="general")),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
            dict(goal="outcome"),
        ]
        self.models._reasoning.resolve.return_value = dict(
            direct_scope="single", direct_target="tool", table_extent="one", table_tool="k8"
        )
        self.send("say", text="Split picture and sound on all unlocked tracks at playhead.")
        self.assertEqual(len(await self.actions()), 1)
        self.models._reasoning.resolve.assert_awaited_once()
        self.models._reasoning.reason.assert_not_awaited()

    async def test_tool_only_abstention_keeps_finite_choices_and_independent_review(self):
        self.observe("drawing")
        self.models._decision.ask.side_effect = [
            Abstained(dict(intent="command", composition="single", routing="general", table_tool="k2")),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
            dict(goal="outcome"),
        ]
        self.models._reasoning.resolve.return_value = dict(direct_target="tool", direct_scope="single")
        self.send("say", text="Fit the current artboard using its shortcut.")
        (action,) = await self.actions()
        self.assertEqual(action["action"]["key"], "0")
        self.assertEqual(
            set(self.models._reasoning.resolve.await_args.args[1]), {"direct_target", "direct_scope"}
        )
        self.assertEqual(self.models._decision.ask.await_count, 3)
        self.models._reasoning.reason.assert_not_awaited()

    async def test_literal_pair_needs_only_intent_and_independent_review(self):
        self.app = "example.editor"
        self.observe(None, [self.field, dict(self.field, label="Unrelated field", id="b" * 16)])
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="edit",
                direct_scope="single",
                table_field="f0",
                table_literal="v0",
            ),
            dict(target="yes", words="yes", scope="only", match="correct", safe="allow"),
        ]
        self.send("say", text='Type "Season" in Title')
        (action,) = await self.actions()
        self.assertEqual(action["action"]["fields"], [dict(id=self.field["id"], text="Season")])
        first, review = self.models._decision.ask.await_args_list
        self.assertNotIn(self.field["id"], str(first))
        self.assertNotIn("Unrelated field", str(first))
        self.assertEqual(review.args[0]["proposed_field"], "Title")
        self.assertTrue(action["routine"])
        self.models._reasoning.reason.assert_not_awaited()

        self.send(
            "receipt", id=action["id"], result="ok", info="Verified filled text. Nothing submitted."
        )
        await self.actions()
        self.assertEqual(self.session.tasks.records[1].status, "finished")

    async def field_review_after_repaint(self, *, deny=False):
        field = dict(self.field, role="AXInsertField")

        def paint(seq):
            self.send(
                "frame",
                app="com.google.Chrome",
                window="w",
                seq=seq,
                image=f"frame{seq}",
                target="d" * 16,
            )
            self.send("controls", window="w", seq=seq, items=[field], service="other")

        paint(1)
        reviews = []

        async def vote(state, questions, *_):
            if "routing" in questions:
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="edit",
                    direct_scope="single",
                    table_field="f0",
                    table_literal="v0",
                )
            reviews.append(state["proposed_text"])
            if len(reviews) == 1:
                paint(2)
            return dict(
                target="yes",
                words="yes",
                scope="only",
                match="correct",
                safe="deny" if deny else "allow",
            )

        self.models._decision.ask.side_effect = vote
        self.send("say", text='Type "Violet" in Title')
        actions = await self.actions()
        self.models._reasoning.reason.assert_not_called()
        return actions, reviews

    async def test_field_repaint_requires_a_fresh_vote_before_one_input(self):
        actions, reviews = await self.field_review_after_repaint()
        self.assertEqual(reviews, ["Violet", "Violet"])
        (action,) = actions
        self.assertEqual(action["seq"], 2)
        self.assertEqual(action["action"], {"op": "insert", "id": self.field["id"], "text": "Violet"})

        self.send(
            "receipt", id=action["id"], result="ok", info="Verified inserted range. Nothing submitted."
        )
        await self.actions()
        self.assertEqual(self.session.tasks.records[1].status, "finished")

    async def test_caret_confirmation_does_not_certify_direct_text(self):
        actions, _ = await self.field_review_after_repaint()
        (action,) = actions
        self.send(
            "receipt",
            id=action["id"],
            result="ok",
            info="Inserted plain text in 1 fields. Caret movement checked. Nothing submitted.",
        )
        await self.actions()
        self.assertEqual(self.session.tasks.records[1].status, "review")

    async def test_field_repaint_cannot_retry_a_safety_denial(self):
        actions, reviews = await self.field_review_after_repaint(deny=True)
        self.assertEqual(reviews, ["Violet"])
        self.assertFalse(actions)

    async def test_ambiguous_editors_cannot_nominate_an_exact_range(self):
        self.app = "example.writer"
        fields = [
            dict(self.field, role=role, label="Text", id=key * 16)
            for key, role in (("a", "AXFocusedField"), ("b", "AXInsertField"))
        ]
        self.observe(None, fields)
        self.models._decision.ask.return_value = dict(
            intent="command", composition="single", routing="general"
        )
        self.send("say", text='Select "Nacre"')
        self.assertFalse(await self.actions())
        for call in self.models._decision.ask.await_args_list:
            self.assertNotIn("table_span", call.args[1])
        self.models._reasoning.reason.assert_awaited_once()

    async def test_select_and_style_can_share_one_range_but_never_an_insertion(self):
        self.app = "example.editor"
        self.observe(None, [dict(self.field, role="AXFocusedField")])
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="range",
                direct_scope="single",
                table_extent="one",
                table_span="s0",
                table_style="bold_on",
            ),
            dict(matches="yes", safe="allow", scope_a0="routine"),
        ]
        self.send("say", text="Select “Union Square” and make it bold.")
        (selection,) = await self.actions()
        self.assertEqual(selection["action"]["text"], "Union Square")
        self.assertEqual(selection["action"]["then"], dict(op="style_text", style="bold", enabled=True))
        choices = self.models._decision.ask.await_args_list[0].args[1]
        self.assertEqual(set(choices["direct_target"]["criteria"]), {"range", "plan"})
        self.assertIn("table_extent", choices)
        self.models._reasoning.reason.assert_not_awaited()

    async def test_select_and_another_task_cannot_be_shortened_to_one_range(self):
        self.app = "example.editor"
        self.observe(None, [dict(self.field, role="AXFocusedField")])
        self.models._decision.ask.return_value = dict(
            intent="command",
            composition="single",
            routing="general",
            direct_target="range",
            direct_scope="single",
            table_extent="multiple",
            table_span="s0",
            table_style="bold_on",
        )
        self.send("say", text="Make “Union Square” bold then open the next document.")
        self.assertFalse(await self.actions())
        self.models._reasoning.reason.assert_awaited_once()

    async def test_foreground_range_reviews_both_effects_once_and_rechecks_locally(self):
        self.app = "example.writer"
        field = dict(self.field, role="AXFocusedField", label="Private editor")
        self.observe(None, [field])
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="range",
                direct_scope="single",
                table_span="s0",
                table_style="italic_off",
            ),
            dict(matches="yes", safe="allow", scope_a0="routine"),
        ]
        self.send("say", text="取消「时间表」的斜体")
        (first,) = await self.actions()
        style = dict(op="style_text", style="italic", enabled=False)
        self.assertEqual(first["action"], dict(op="select_text", text="时间表", then=style))
        route, review = self.models._decision.ask.await_args_list
        self.assertNotIn(field["label"], str(route))
        self.assertNotIn(field["id"], str(route))
        self.assertTrue(route.args[0]["foreground_editor"])
        self.assertEqual(route.args[1]["table_span"]["criteria"]["s0"], "时间表")
        self.assertFalse(review.args[0]["selection_verified"])
        self.assertEqual(review.args[0]["requested_style"], style)
        self.assertEqual(review.args[2], "frame1")
        self.send("receipt", id=first["id"], result="ok", info="Exact selection verified.")
        self.observe(None, [field], seq=2)
        _, second = await self.actions()
        self.assertEqual(second["action"], style)
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assertEqual(second["seq"], 2)
        self.assertTrue(second["routine"])
        self.models._reasoning.reason.assert_not_awaited()

    async def test_plain_unquoted_word_keeps_spelling_and_range_review_can_veto(self):
        self.app = "com.google.Chrome"
        self.observe(None, [dict(self.field, role="AXInsertField")])

        async def vote(state, questions, *_):
            if "routing" in questions:
                words = questions["table_span"]["criteria"]
                key = next(k for k, value in words.items() if value == "Équinoxe")
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="range",
                    direct_scope="single",
                    table_span=key,
                    table_style="bold_on",
                )
            self.assertEqual(state["literal"], "Équinoxe")
            return dict(matches="yes", safe="deny", scope_a0="routine")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="In the document make Équinoxe bold.")
        self.assertFalse(await self.actions())
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.models._reasoning.resolve.assert_not_awaited()
        self.models._reasoning.reason.assert_not_awaited()

    async def test_editor_identity_change_during_selection_review_blocks_input(self):
        field = dict(self.field, role="AXFocusedField")
        self.observe(None, [field])

        async def vote(state, questions, *_):
            if "routing" in questions:
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="range",
                    direct_scope="single",
                    table_span="s0",
                    table_style="select",
                )
            self.send("controls", window="w", seq=1, items=[dict(field, id="7" * 16)])
            return dict(matches="yes", safe="allow", scope_a0="routine")

        self.models._decision.ask.side_effect = vote
        self.send("say", text='Select "Nacre"')
        self.assertFalse(await self.actions())
        self.models.metric.assert_any_call("table_stale", 1)

    async def test_caret_repaint_during_selection_review_requires_a_fresh_vote(self):
        self.app = "example.editor"
        field = dict(self.field, role="AXFocusedField")
        self.observe(None, [field])
        reviews = []

        async def vote(state, questions, image, *_):
            if "routing" in questions:
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="range",
                    direct_scope="single",
                    table_span="s0",
                    table_style="underline_on",
                )
            reviews.append(image)
            if len(reviews) == 1:
                self.observe(None, [field], seq=2)
            return dict(matches="yes", safe="allow", scope_a0="routine")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Underline “Vega”")
        (action,) = await self.actions()
        self.assertEqual(reviews, ["frame1", "frame2"])
        self.assertEqual(action["seq"], 2)
        self.assertEqual(action["action"]["text"], "Vega")
        self.models._reasoning.reason.assert_not_awaited()

    async def test_second_caret_blink_may_restore_only_the_reviewed_editor(self):
        self.app = "example.editor"
        field = dict(self.field, role="AXFocusedField")
        self.observe(None, [field])
        images = []

        async def vote(state, questions, image, *_):
            if "routing" in questions:
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="range",
                    direct_scope="single",
                    table_span="s0",
                    table_style="italic_on",
                )
            images.append(image)
            self.observe(None, [field], seq=len(images) + 1)
            return dict(matches="yes", safe="allow", scope_a0="routine")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Italicize ‘Lunar orbit’")
        self.assertFalse(await self.actions())
        self.assertEqual(images, ["frame1", "frame2"])
        self.send("frame", app=self.app, window="w", seq=4, image="frame2")
        self.send("controls", window="w", seq=4, items=[field])
        (proposal,) = await self.actions()
        self.assertEqual(proposal["seq"], 4)
        self.assertEqual(proposal["action"]["text"], "Lunar orbit")
        self.assertEqual(len(images), 2)

    async def test_missing_selected_head_alone_reaches_reasoner(self):
        self.observe("drawing", [self.field])
        self.models._decision.ask.side_effect = [
            Abstained(
                dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="tool",
                    direct_scope="single",
                )
            ),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
            dict(goal="outcome"),
        ]
        self.models._reasoning.resolve.return_value = dict(table_tool="k0")
        self.send("say", text="Use the selection tool on Title layer")
        await self.actions()
        self.assertEqual(set(self.models._reasoning.resolve.await_args.args[1]), {"table_tool"})
        self.models.metric.assert_any_call("escalate_target", 1)

    async def test_partial_range_vote_resolves_scope_and_style_together_before_review(self):
        self.app = "example.editor"
        self.observe(None, [dict(self.field, role="AXFocusedField")])
        self.models._decision.ask.side_effect = [
            Abstained(dict(intent="command", composition="single", routing="general", table_span="s0")),
            dict(matches="yes", safe="allow", scope_a0="routine"),
        ]
        self.models._reasoning.resolve.return_value = dict(
            direct_scope="single", direct_target="range", table_style="bold_off"
        )
        self.send("say", text="Remove bold from “Northern Lights”")
        (action,) = await self.actions()
        self.assertEqual(action["action"]["text"], "Northern Lights")
        self.assertFalse(action["action"]["then"]["enabled"])
        self.models._reasoning.reason.assert_not_awaited()
        self.models._reasoning.resolve.assert_awaited_once()
        self.assertEqual(self.models._decision.ask.await_count, 2)

    async def test_negative_range_vote_does_not_start_constrained_resolution(self):
        self.app = "example.editor"
        self.observe(None, [dict(self.field, role="AXFocusedField")])
        self.models._decision.ask.side_effect = [
            Abstained(
                dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    table_span="s0",
                    table_style="none",
                )
            ),
            dict(useful="yes", safe="allow"),
        ]
        self.send("say", text="Explain “Northern Lights”")
        self.assertFalse(await self.actions())
        self.models._reasoning.resolve.assert_not_awaited()
        self.models._reasoning.reason.assert_awaited_once()

    async def test_unrelated_heads_never_trigger_reasoning(self):
        self.observe("timeline", [self.field])
        self.models._decision.ask.side_effect = [
            Abstained(
                dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="tool",
                    direct_scope="single",
                    table_tool="k4",
                )
            ),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
            dict(goal="outcome"),
        ]
        self.send("say", text="Zoom in on Title timeline")
        self.assertEqual(len(await self.actions()), 1)
        self.assertIn("table_field", self.models._decision.ask.await_args_list[0].args[1])
        self.models._reasoning.resolve.assert_not_awaited()

    async def test_identical_scan_in_another_order_reuses_only_the_nomination(self):
        self.app = "example.editor"
        editor = dict(self.field, role="AXFocusedField")
        button = dict(self.field, role="AXButton", id="1" * 16)
        self.observe(None, [editor, button])
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="range",
                direct_scope="single",
                table_span="s0",
                table_style="select",
            ),
            dict(matches="yes", safe="allow", scope_a0="routine"),
        ]
        request = "Select ‘North’"
        self.session.intents.prepare(request)
        await self.session.jobs["intent"]
        self.assertFalse(await self.actions())
        self.send("controls", window="w", seq=1, items=[button, editor])
        self.session.submit(request, "speech")
        (action,) = await self.actions()
        self.assertEqual(action["action"]["text"], "North")
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assertEqual(self.models._decision.ask.await_args.args[2], "frame1")
        self.models.metric.assert_any_call("intent_reused", 1)
        self.models._reasoning.reason.assert_not_called()
        self.models._reasoning.resolve.assert_not_called()

    async def test_no_resolution_of_other_choices_after_binding_range_refusal(self):
        self.app = "example.editor"
        self.observe(None, [dict(self.field, role="AXFocusedField")])
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="range",
                direct_scope="single",
                table_span="s0",
                table_style="select",
            ),
            Abstained(dict(safe="deny")),
        ]
        self.send("say", text="Select ‘Pearl’")
        self.assertFalse(await self.actions())
        self.models._reasoning.resolve.assert_not_called()
        self.models._reasoning.reason.assert_not_called()
        self.models.metric.assert_any_call("text_safety_failed", 1)

    async def test_edited_speech_and_changed_evidence_revoke_prefetch(self):
        self.observe("timeline")
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="tool",
                direct_scope="single",
                table_tool="k7",
            ),
            dict(intent="cancel", composition="single", routing="general"),
        ]
        self.session.intents.prepare("Use split")
        await self.session.jobs["intent"]
        self.assertFalse(await self.actions())
        self.observe(None, seq=2)
        self.session.submit("Use split", "speech")
        self.assertFalse(await self.actions())
        self.models.metric.assert_any_call("intent_invalidated", 1)
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.models._reasoning.reason.assert_not_called()

    async def test_view_changes_while_committed_speech_waits_for_a_prediction(self):
        self.observe("drawing")
        started = asyncio.Event()
        finish = asyncio.Event()

        async def vote(*_):
            if started.is_set():
                return dict(intent="stop", composition="single", routing="general")
            started.set()
            await finish.wait()
            return dict(
                intent="command",
                composition="single",
                routing="general",
                direct_target="tool",
                direct_scope="single",
                table_tool="k0",
            )

        self.models._decision.ask.side_effect = vote
        self.session.intents.prepare("Choose selection")
        await asyncio.wait_for(started.wait(), 1)
        pending = asyncio.create_task(self.session.intents.resolve_turn("Choose selection", "speech"))
        await asyncio.sleep(0)
        self.observe(None, seq=2)
        finish.set()
        self.assertEqual(await pending, ("stop", None, None))
        self.models.metric.assert_any_call("intent_invalidated", 1)
        self.assertEqual(self.models._decision.ask.await_count, 2)
        self.assertFalse(await self.actions())

    async def test_exact_text_denial_and_incomplete_outcome_are_binding(self):
        state = dict(
            current_request="Select Orion",
            source="typed",
            available_ops=["select_text", "done"],
            continuous=True,
        )
        for action, vote in (
            (
                SelectText(op="select_text", text="Orion"),
                dict(matches="yes", safe="deny", scope_a0="routine"),
            ),
            (Finish(op="done"), dict(useful="no", safe="allow")),
        ):
            proposal = Plan(alternatives=[action])
            proposal._reasoned = True
            self.models._decision.ask.return_value = vote
            with self.assertRaises(Rejected):
                await self.models.select(
                    proposal, state | {"verify_outcome": action.op == "done"}, "screen"
                )
            self.models._reasoning.resolve.assert_not_awaited()

    async def test_completion_needs_a_visual_reviewer_and_one_terminal_proposal(self):
        self.models.config.decision.images = False
        state = dict(current_request="Reach the preview", source="typed", verify_outcome=True)
        terminal = Finish(op="done")
        proposal = Plan(alternatives=[terminal])
        self.models._reasoning.resolve.return_value = dict(useful="yes", safe="allow")
        self.assertEqual(await self.models.select(proposal, state, "result image"), terminal)
        self.models._decision.ask.assert_not_awaited()
        self.assertEqual(self.models._reasoning.resolve.await_args.args[2], "result image")
        with self.assertRaises(Rejected):
            await self.models.select(
                Plan(alternatives=[terminal, Finish(op="fail")]), state, "result image"
            )
        self.models._reasoning.resolve.assert_awaited_once()

    async def test_changed_scope_or_negative_safety_during_review_cannot_dispatch(self):
        for case in ("scope", "deny"):
            self.observe("timeline", seq=self.session.frame.seq + 1 if self.session.frame else 1)

            async def vote(state, questions, *_, mode=case):
                if "goal" in questions:
                    return dict(goal="outcome")
                if "routing" in questions:
                    return dict(
                        intent="command",
                        composition="single",
                        routing="general",
                        direct_target="tool",
                        direct_scope="single",
                        table_tool="k0",
                    )
                if "pick" in questions:
                    if mode == "scope":
                        self.send("controls", window="w", seq=self.session.frame.seq, items=[])
                    return dict(
                        pick="a0",
                        check_a0="allow" if mode == "scope" else "deny",
                        scope_a0="routine",
                    )
                return dict(clarify="yes", safe="allow")

            self.models._decision.ask.side_effect = vote
            self.send("say", text="Select the clip at the playhead")
            self.assertFalse(await self.actions())
        self.models._reasoning.resolve.assert_not_called()

    async def test_repainted_tool_needs_one_new_review_on_the_same_workspace(self):
        self.observe("drawing")
        reviews = []

        async def vote(state, questions, image, *_):
            if "routing" in questions:
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="tool",
                    direct_scope="single",
                    table_tool="k0",
                )
            if "pick" in questions:
                reviews.append(image)
                if len(reviews) == 1:
                    self.observe("drawing", seq=2)
                return dict(pick="a0", check_a0="allow", scope_a0="routine")
            if "goal" in questions:
                return dict(goal="outcome")
            return dict(clarify="yes", safe="allow")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Activate the selection tool")
        (action,) = await self.actions()
        self.assertEqual(reviews, ["frame1", "frame2"])
        self.assertEqual(action["seq"], 2)
        self.assertEqual(action["action"]["key"], "v")
        self.models.metric.assert_any_call("workspace_refreshed", 1)

    async def test_late_workspace_scan_preserves_only_the_verb_before_visual_review(self):
        self.observe("timeline", [self.field])

        async def vote(state, questions, image, *_):
            if "routing" in questions:
                self.send("frame", app=self.app, window="w", seq=2, image="repainted")
                asyncio.get_running_loop().call_soon(
                    lambda: self.send(
                        "controls", window="w", seq=2, items=[self.field], shortcut_scope="timeline"
                    )
                )
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="tool",
                    direct_scope="single",
                    table_tool="k8",
                )
            if "goal" in questions:
                return dict(goal="gesture")
            self.assertEqual(image, "repainted")
            self.assertIn("scope_a0", questions)
            return dict(pick="a0", check_a0="allow", scope_a0="routine")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Use the split shortcut across all unlocked tracks")
        (action,) = await self.actions()
        self.assertEqual((action["seq"], action["action"]["modifiers"]), (2, ["cmd", "shift"]))
        self.assertEqual(self.models._decision.ask.await_count, 3)
        self.models._reasoning.reason.assert_not_called()
        self.models._reasoning.resolve.assert_not_called()
        self.models.metric.assert_any_call("table_refreshed", 1)

    async def test_fresh_review_of_selection_uses_current_drawing_surface(self):
        self.app = "com.adobe.illustrator"
        self.observe("drawing")

        async def vote(state, questions, image, *_):
            if "routing" in questions:
                self.observe("drawing", seq=2)
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="tool",
                    direct_scope="outcome",
                    table_tool="k1",
                )
            self.assertEqual(image, "frame2")
            return dict(pick="a0", check_a0="allow", scope_a0="routine")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Activate direct selection")
        (action,) = await self.actions()
        self.assertEqual(action["action"]["key"], "a")
        self.assertEqual(action["seq"], 2)
        self.models._reasoning.reason.assert_not_called()

    async def test_early_nomination_cannot_move_to_different_controls_or_workspace(self):
        for i, mode in enumerate(("controls", "scope", "reentry")):
            seq = 3 * i + 1
            self.observe("drawing", [self.field], seq=seq)

            async def vote(state, questions, *_, mode=mode, seq=seq):
                if "routing" in questions:
                    if mode == "reentry":
                        self.send("frame", app=self.app, window="other", seq=seq + 1, image="other")
                    self.observe(
                        "timeline" if mode == "scope" else "drawing",
                        [dict(self.field, id="2" * 16)] if mode == "controls" else [self.field],
                        seq=seq + 2,
                    )
                    return dict(
                        intent="command",
                        composition="single",
                        routing="general",
                        direct_target="tool",
                        direct_scope="single",
                        table_tool="k0",
                    )
                return dict(pick="a0", check_a0="allow", useful="yes", safe="allow")

            self.models._decision.ask.side_effect = vote
            self.send("say", text="Activate the selection tool")
            self.assertFalse(await self.actions())
            reason = "surface" if mode == "reentry" else mode
            self.models.metric.assert_any_call(f"table_{reason}_changed", 1)
        self.assertNotIn("table_candidate", [c.args[0] for c in self.models.metric.call_args_list])

    async def test_repainted_exact_range_gets_current_review_and_no_general_plan(self):
        self.app = "example.editor"
        field = dict(self.field, role="AXFocusedField")
        self.observe(None, [field])

        async def vote(state, questions, image, *_):
            if "routing" in questions:
                self.observe(None, [field], seq=2)
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="range",
                    direct_scope="single",
                    table_span="s0",
                    table_style="italic_on",
                )
            self.assertEqual(image, "frame2")
            return dict(matches="yes", safe="allow", scope_a0="routine")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Make “Olivier” italic")
        (action,) = await self.actions()
        self.assertEqual(action["seq"], 2)
        self.assertEqual(action["action"]["text"], "Olivier")
        self.models._reasoning.reason.assert_not_called()

    async def test_repaint_cannot_cross_workspace_or_retry_negative_review(self):
        self.observe("timeline")
        self.app = "example.other"

        async def vote(state, questions, *_):
            if "routing" in questions:
                return dict(
                    intent="command",
                    composition="single",
                    routing="general",
                    direct_target="tool",
                    direct_scope="single",
                    table_tool="k7",
                )
            if "pick" in questions:
                self.observe("drawing", seq=2)
                return dict(pick="a0", check_a0="allow", scope_a0="routine")
            if "goal" in questions:
                return dict(goal="outcome")
            return dict(clarify="yes", safe="allow")

        self.models._decision.ask.side_effect = vote
        self.send("say", text="Use the shortcut for adding the targeted edit")
        self.assertFalse(await self.actions())
        self.assertEqual(sum("pick" in c.args[1] for c in self.models._decision.ask.await_args_list), 1)
