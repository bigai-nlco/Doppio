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
            dict(routing="general", direct_target="tool", direct_scope="single", table_tool=f"k{index}"),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
        ]

    async def test_premiere_eligible_timeline_command_is_batched_and_visually_reviewed(self):
        self.key_vote("timeline", 7)
        self.send("say", text="Press the shortcut to split targeted tracks at the playhead once")
        (action,) = await self.actions()
        self.assertEqual(action["action"], {"op": "key", "key": "k", "modifiers": ["cmd"]})
        self.assertTrue(action["routine"])
        first, review = self.models._decision.ask.await_args_list
        self.assertIn("table_tool", first.args[1])
        self.assertEqual(first.args[2], "")
        self.assertEqual(review.args[2], "frame1")
        self.assertTrue({"pick", "check_a0", "scope_a0"} <= review.args[1].keys())
        self.models._reasoning.reason.assert_not_awaited()
        self.models._reasoning.resolve.assert_not_awaited()
        self.assertFalse(any(row[1] == "delete" for items in EDITOR_KEYS.values() for row in items))

    async def test_drawing_tools_use_the_same_policy(self):
        self.app = "com.adobe.illustrator"
        self.key_vote("drawing", 1)
        self.send("say", text="Activate direct selection")
        (action,) = await self.actions()
        self.assertEqual(action["action"], {"op": "key", "key": "a", "modifiers": []})
        self.models._reasoning.reason.assert_not_awaited()

    async def test_literal_pair_needs_only_intent_and_independent_review(self):
        self.app = "example.editor"
        self.observe(None, [self.field, dict(self.field, label="Unrelated field", id="b" * 16)])
        self.models._decision.ask.side_effect = [
            dict(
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

    async def test_missing_selected_head_alone_reaches_reasoner(self):
        self.observe("drawing", [self.field])
        self.models._decision.ask.side_effect = [
            Abstained(dict(routing="general", direct_target="tool", direct_scope="single")),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
        ]
        self.models._reasoning.resolve.return_value = dict(table_tool="k0")
        self.send("say", text="Use the selection tool on Title layer")
        await self.actions()
        self.assertEqual(set(self.models._reasoning.resolve.await_args.args[1]), {"table_tool"})
        self.models.metric.assert_any_call("escalate_target", 1)

    async def test_unrelated_heads_never_trigger_reasoning(self):
        self.observe("timeline", [self.field])
        self.models._decision.ask.side_effect = [
            Abstained(
                dict(routing="general", direct_target="tool", direct_scope="single", table_tool="k4")
            ),
            dict(pick="a0", check_a0="allow", scope_a0="routine"),
        ]
        self.send("say", text="Zoom in on Title timeline")
        self.assertEqual(len(await self.actions()), 1)
        self.assertIn("table_field", self.models._decision.ask.await_args_list[0].args[1])
        self.models._reasoning.resolve.assert_not_awaited()

    async def test_edited_speech_and_changed_evidence_revoke_prefetch(self):
        self.observe("timeline")
        self.models._decision.ask.side_effect = [
            dict(
                intent="command",
                routing="general",
                direct_target="tool",
                direct_scope="single",
                table_tool="k7",
            ),
            dict(intent="cancel", routing="general"),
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
                return dict(intent="stop", routing="general")
            started.set()
            await finish.wait()
            return dict(
                intent="command",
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
                if "routing" in questions:
                    return dict(
                        routing="general", direct_target="tool", direct_scope="single", table_tool="k0"
                    )
                if "pick" in questions:
                    if mode == "scope":
                        self.send("controls", window="w", seq=self.session.frame.seq, items=[])
                    return dict(
                        pick="a0", check_a0="allow" if mode == "scope" else "deny", scope_a0="routine"
                    )
                return dict(clarify="yes", safe="allow")

            self.models._decision.ask.side_effect = vote
            self.send("say", text="Select the clip at the playhead")
            self.assertFalse(await self.actions())
        self.models._reasoning.resolve.assert_not_called()
