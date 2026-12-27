"""Scope, expiry and verification at the intent and planning boundaries."""

import asyncio
import io
import json
import time
import unittest
from contextlib import redirect_stdout
from copy import deepcopy
from unittest.mock import AsyncMock, Mock, patch

from pydantic import ValidationError

from benchmark.memory_use import Observer, correct, run, summary
from doppio.core.memory import (
    MEMORY_TOKENS,
    adjacent_statement,
    budget_history,
    estimated_tokens,
    routing_context,
    verbatim_support,
)
from doppio.core.saved_memory import SavedMemory, audience_id
from doppio.core.selection import review_reply
from doppio.domain.actions import Plan, WorkflowPlan
from doppio.domain.decisions import InvalidPlan, Rejected
from doppio.domain.saved_memory import Hint, HintBook
from doppio.providers import prompts
from doppio.providers.responses import Responses
from tests.test_backend import config
from tests.test_episodic_memory import answer
from tests.test_memory_learning import LearningFixture


def query(choice="previous"):
    return WorkflowPlan(alternatives=[{"op": "done"}], workflow_query=choice)


class MemoryUse(LearningFixture, unittest.IsolatedAsyncioTestCase):
    async def test_routing_scoped_to_current_words_and_service(self):
        self.cmd("save preference app charts are private")
        self.cmd("topic 1 charts palette")
        self.assertIn("Enable sharing first", self.cmd("route 1"))
        self.cmd("enable 1")
        memory = self.s.saved_memory
        self.assertFalse(memory.routing("editor", "charts"))
        self.cmd("route 1")
        self.assertFalse(memory.routing("other", "charts"))
        self.assertFalse(memory.routing("editor", "chartreuse"))
        self.assertFalse(SavedMemory(self.store, audience_id("other")).routing("editor", "charts"))
        await self.run_turn("what about Charts?")
        self.assertEqual(
            self.policy.ask.await_args.args[0]["memory_matches"],
            {"notes": [dict(kind="preference", scope="app", matched=["charts"])]},
        )
        self.assertNotIn("private", str(self.policy.ask.await_args))
        self.assertEqual(self.policy.ask.await_count, 1)
        self.assertNotIn("memory_matches", self.policy.reason.await_args.args[0])

    async def test_speculation_and_preview_never_receive_saved_categories(self):
        self.enable_workflow()
        self.cmd("route 1")
        cache = self.s.intents
        await cache.preview("charts").prediction
        await cache._predict("charts", 1, asyncio.Event(), delay=True)
        for call in self.policy.ask.await_args_list:
            self.assertNotIn("memory_matches", call.args[0])
        await cache._interpret("charts", "speech")
        match = self.policy.ask.await_args.args[0]["memory_matches"]
        self.assertEqual(match["notes"][0]["phases"], ["inspect", "navigate"])
        self.assertNotIn("private note", str(match))
        self.assertLessEqual(estimated_tokens(match), MEMORY_TOKENS["route"])

    async def test_route_revocation_while_voting_blocks_work(self):
        self.enable_workflow()
        self.cmd("route 1")

        async def revoke(*args):
            self.s.saved_memory.command("disable 1", "editor")
            return {"intent": "command"}

        self.policy.ask.side_effect = revoke
        await self.run_turn("open charts", failed=True)
        self.policy.reason.assert_not_awaited()

    async def test_history_has_only_same_surface_status_flags(self):
        book = self.s.tasks
        task = book.begin("private task", self.s.frame)
        book.amend(task, "private amendment")
        book.timeline.record(task, "reply", "private reply")
        book.interrupt(self.s.state, self.s.epoch, self.s.frame, manual=False)

        def read():
            return routing_context(book, self.s.state, self.s.frame, None, "follow up")

        self.assertEqual(read(), {"task": dict(status="paused", amended=True, has_reply=True)})
        task.recallable = False
        self.assertIsNone(read())
        task.recallable = True
        self.send("frame", seq=2, app="editor", window="B", image="other")
        self.assertIsNone(read())

    async def test_old_files_and_reset_do_not_expand_consent(self):
        self.enable_workflow()
        record = self.store.load().items[0]
        old = Hint.model_validate(record.model_dump(exclude={"route", "consult"}))
        self.assertFalse(old.route or old.consult)
        with self.assertRaises(ValidationError):
            old.updated(reuse=False, consult=True)
        with self.assertRaises(ValidationError):
            old.updated(reuse=False, audience="", route=True)
        for reset in ("enable 1", "disable 1", "edit 1 new text"):
            for command in ("enable 1", "reuse 1", "route 1", "consult 1"):
                self.cmd(command)
            status = self.cmd("list")
            self.assertIn(" + route", status)
            self.assertIn(" + consult", status)
            self.cmd(reset)
            current = self.store.load().items[0]
            self.assertFalse(current.route or current.consult or current.reuse)
        self.assertIn("Enable sharing first", self.cmd("consult 1"))

    async def test_ambiguous_partial_topics_and_expiry(self):
        self.enable_workflow()
        mem = self.s.saved_memory
        raw = self.store.load()
        example = raw.items[0].updated(topic="daily charts", consult=True)
        other = example.updated(id=2, topic="daily records", text="different", phases=["edit"])
        self.store.replace(raw, HintBook(serial=2, items=[example, other]))
        task = self.s.tasks.begin("daily", self.s.frame)
        self.assertIsNone(mem.for_task(task, self.s.frame, task.goal))
        self.s.tasks.detach(self.s.state)
        task = self.s.tasks.begin("charts", self.s.frame)
        self.assertEqual(
            mem.for_task(task, self.s.frame, task.goal), {"related": (1, ("inspect", "navigate"))}
        )
        wrong = SavedMemory(self.store, audience_id("elsewhere"))
        self.assertIsNone(wrong.for_task(task, self.s.frame, task.goal))
        self.cmd("expire 1 1")
        self.cmd("expire 2 1")
        with patch("doppio.core.saved_memory.time.time", return_value=time.time() + 90000):
            self.assertIsNone(mem.for_task(task, self.s.frame, task.goal))

    async def test_lookup_is_silent_and_reviewer_is_independent(self):
        self.enable_workflow()
        self.cmd("consult 1")
        self.policy.reason.side_effect = [query(), answer()]
        await self.run_turn("apply previous method", "command")
        first, second = [c.args[0] for c in self.policy.reason.await_args_list]
        self.assertEqual(first["workflow_choices"], ["previous"])
        self.assertNotIn("prior_workflow", first)
        self.assertNotIn("workflow_choices", second)
        self.assertEqual(second["prior_workflow"], ["inspect", "navigate"])
        self.assertNotIn("private note", str((first, second)))
        self.policy.select.assert_awaited_once()
        reviewed = self.policy.select.await_args.args[1]
        self.assertNotIn("workflow_choices", reviewed)
        self.assertNotIn("prior_workflow", reviewed)
        self.assertEqual(reviewed["consulted_method"], ["inspect", "navigate"])
        decider = AsyncMock()
        decider.ask.return_value = {"useful": "no", "safe": "allow"}
        with self.assertRaises(Rejected):
            await review_reply(decider, answer(), reviewed, "synthetic", "jpg")
        self.assertEqual(decider.ask.await_args.args[0]["consulted_method"], ["inspect", "navigate"])
        self.assertEqual(sum(e["event"] == "reply" for e in self.events), 1)

    async def test_consult_cannot_influence_action_review_or_retry_a_veto(self):
        self.enable_workflow()
        self.cmd("consult 1")
        click = Plan(alternatives=[dict(op="click", x=0.3, y=0.4)])
        self.policy.reason.side_effect = [query(), click]
        self.policy.select.side_effect = Rejected("veto")
        await self.run_turn("use the previous method", "command", failed=True)
        self.policy.select.assert_awaited_once()
        reviewed = self.policy.select.await_args.args[1]
        self.assertFalse({"consulted_method", "prior_workflow", "workflow_choices"} & reviewed.keys())
        self.assertEqual(self.policy.reason.await_count, 2)

    async def test_review_matches_share_no_source_or_new_words(self):
        state = dict(
            current_request="harbor project",
            reply_only=True,
            source="typed",
            recent_user_spans=[dict(turn=1, text="Harbor project HJ-731 private detail")],
        )
        decider = AsyncMock()
        decider.ask.return_value = {"useful": "yes", "safe": "allow"}
        await review_reply(decider, answer("HJ-731"), state, "", "jpg")
        projected = decider.ask.await_args.args[0]
        self.assertEqual(projected["matching_request_terms"], ["project", "harbor"])
        self.assertNotIn("private", str(projected))
        self.assertFalse(verbatim_support(state, "HJ-73"))
        self.assertFalse(verbatim_support(state | {"current_requirements": {}}, "HJ-731"))
        self.assertFalse(verbatim_support(state | {"reply_only": False}, "HJ-731"))
        state["recent_user_spans"].append(dict(turn=2, text="Harbor project change"))
        self.assertFalse(verbatim_support(state, "HJ-731"))
        state["recent_user_spans"].pop()
        state["recent_user_spans"][0]["interrupted"] = True
        self.assertFalse(verbatim_support(state, "HJ-731"))

    async def test_unoffered_lookup_cannot_promote_reuse(self):
        self.enable_workflow()
        self.policy.reason.return_value = query()
        await self.run_turn("apply previous method", "command", failed=True)
        self.policy.reason.assert_awaited_once()
        self.policy.select.assert_not_awaited()

    async def test_never_repeat_a_lookup(self):
        self.enable_workflow()
        self.cmd("consult 1")
        self.policy.reason.return_value = query()
        await self.run_turn("do it as before", "command", failed=True)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.policy.select.assert_not_awaited()

    async def test_revoke_before_lookup_prevents_second_read(self):
        self.enable_workflow()
        self.cmd("consult 1")

        async def revoke(*args, **kwargs):
            self.s.saved_memory.command("disable 1", "editor")
            return query()

        self.policy.reason.side_effect = revoke
        await self.run_turn("apply earlier method", "command", failed=True)
        self.policy.reason.assert_awaited_once()
        self.policy.select.assert_not_awaited()

    async def test_view_change_during_second_pass_prevents_review(self):
        self.enable_workflow()
        self.cmd("consult 1")

        async def repaint(state, *args, **kwargs):
            if "workflow_choices" in state:
                return query()
            self.send("frame", seq=2, app="editor", window="A", image="different")
            return answer()

        self.policy.reason.side_effect = repaint
        await self.run_turn("apply earlier method", "command", failed=True)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.policy.select.assert_not_awaited()

    async def test_provider_limits_to_advertised_silent_queries(self):
        api = Responses(Mock(), config().reasoning, 1, Mock())
        state = {"current_request": "reuse", "workflow_choices": ["related"]}
        raw = {"alternatives": [{"op": "done"}], "workflow_query": "related"}
        with patch.object(api, "_json", AsyncMock(return_value=json.dumps(raw))) as call:
            self.assertEqual(await api.reason(state), query("related"))
            with self.assertRaises(InvalidPlan):
                await api.reason(state, mode="guide")
            with self.assertRaises(Rejected):
                await api.reason({"current_request": "reuse"})
            for extra in (
                {"say": "sent"},
                {"workflow_query": "previous"},
                {"memory": "persist"},
                {"alternatives": [{"op": "click", "x": 0.5, "y": 0.5}]},
                {"more": False},
            ):
                call.return_value = json.dumps(raw | extra)
                with self.assertRaises(Rejected):
                    await api.reason(state)

    async def test_synthetic_pairs_never_contact_services(self):
        with (
            redirect_stdout(io.StringIO()),
            patch("benchmark.memory_use.load", side_effect=AssertionError),
        ):
            rows = await run()
        self.assertEqual(len(rows), 16)
        self.assertTrue(
            all(not (r["usage"]["requests"] or r["effect"] or r["foreign"] or r["error"]) for r in rows)
        )
        self.assertEqual(sum(r["passed"] for r in rows if r["arm"] == "P11"), 8)
        self.assertEqual(sum(r["passed"] for r in rows if r["arm"] == "P7"), 4)
        self.assertEqual(sum(r["queries"] for r in rows), 2)
        self.assertEqual(sum(r["signals"] for r in rows), 2)


class Budgets(unittest.TestCase):
    def test_relevance_before_recency_in_both_languages(self):
        for term in ("harbor", "港口"):
            spans = [dict(turn=i, text=(term if i == 1 else "noise") + "x " * 150) for i in range(6)]
            spans[1]["text"] = term + " " + spans[1]["text"]
            state = dict(recent_user_spans=spans, current_request=term)
            original = deepcopy(state)
            result = budget_history(state, "text")
            self.assertEqual([s["turn"] for s in result["recent_user_spans"]], [1, 4, 5])
            self.assertEqual(state, original)
            self.assertEqual(budget_history(state, "plan"), original)

    def test_task_dependent_limits_and_pins(self):
        spans = [dict(turn=i, text="图" * 180) for i in range(6)]
        state = dict(recent_user_spans=spans, current_request="request")
        sizes = [
            len(budget_history(state, key)["recent_user_spans"]) for key in ("screen", "text", "plan")
        ]
        self.assertLess(sizes[0], sizes[1])
        self.assertLess(sizes[1], sizes[2])
        spans[1]["interrupted"] = True
        spans[2]["unconfirmed_operation"] = True
        state.update(quoted_turn=0, current_requirements=["a" * 5000])
        result = budget_history(state, "lookup")
        self.assertEqual(result["recent_user_spans"], [spans[i] for i in (0, 1, 2, 5)])
        self.assertEqual(state["current_requirements"], result["current_requirements"])


class ReviewEvidence(LearningFixture, unittest.IsolatedAsyncioTestCase):
    @staticmethod
    def state(question, *texts):
        return dict(
            reply_only=True,
            source="typed",
            current_request=question,
            recent_user_spans=[dict(text=text, turn=i, source="typed") for i, text in enumerate(texts)],
        )

    async def test_adjacent_pair_uses_only_request_and_reply_text(self):
        for request, source, reply, label in (
            ("仓库位置是哪里？", "仓库位置是东侧楼。其他信息。", "东侧楼。", "仓库位置是"),
            (
                "What is the exhibit title?",
                "Exhibit title: Lake View. Private commentary.",
                "Lake View",
                "exhibit title",
            ),
            ("报告文件名是什么？", "报告文件名是notes.v2.xlsx。", "notes.v2.xlsx", "报告文件名是"),
            ("Which delivery room?", "Delivery room: B4", "B4", "delivery room"),
        ):
            with self.subTest(request=request):
                state = self.state(request, source)
                original = deepcopy(state)
                decider = AsyncMock()
                decider.ask.return_value = {"useful": "yes", "safe": "allow"}
                await review_reply(decider, answer(reply), state, "", "jpg")
                projected = decider.ask.await_args.args[0]
                self.assertEqual(
                    projected["earlier_user_statement"],
                    {"request_phrase": label, "following_value": reply.rstrip("。")},
                )
                self.assertNotIn("recent_user_spans", projected)
                self.assertNotIn("matching_request_terms", projected)
                self.assertNotIn("Private", str(projected))
                self.assertNotIn("其他信息", str(projected))
                self.assertEqual(state, original)

    def test_no_fragment_or_unseen_context_becomes_a_pair(self):
        for question, source, claim in (
            ("What is my unit?", "Unit: ABC-123", "ABC"),
            ("What is my unit?", "Unit: ABC-123", "123"),
            ("What is my unit?", "Unit: ABC-123.txt", "ABC-123"),
            ("Which download?", "Download: file-14.tmp", "file-14"),
            ("Which room?", "Room: East Wing", "East"),
            ("Which room?", "Room: East. Room: North.", "East"),
            ("Which room?", "Room: East or West.", "East"),
            ("Which room?", "Private code. Room: East.", "East"),
            ("Which room?", "Room is not East.", "East"),
            ("Which room?", "Room: East. East.", "East"),
            ("Which showroom?", "Room: East.", "East"),
            ("Quel décaféiné ?", "Café: A12.", "A12"),
            ("Which room?", "Room: East.", "East.。"),
            ("Which room?", "Room: East.", "West"),
            ("哪个展厅？", "展厅不是蓝厅。", "蓝厅"),
            ("哪个展厅？", "展厅：蓝厅或红厅。", "蓝厅"),
        ):
            with self.subTest(source=source, claim=claim):
                self.assertFalse(adjacent_statement(self.state(question, source), claim))
        for partial in ("ABC", "123", "ABC-123", "txt"):
            self.assertFalse(verbatim_support(self.state("which unit?", "Unit: ABC-123.txt"), partial))

    async def test_suppress_stale_ambiguous_and_unscoped_review(self):
        state = self.state("Which venue?", "Venue: Oak.")
        self.assertEqual(adjacent_statement(state, "Oak")["request_phrase"], "venue")
        for extra in (
            dict(reply_only=False),
            dict(saved_hints=[]),
            dict(recalled_events=[]),
            dict(pending_question="other"),
            dict(unverified_task_effect=True),
            dict(current_requirements={}),
            dict(quoted_turn=0),
            dict(historical_view_ages_ms=[]),
            dict(verify_outcome=True),
            dict(ambiguous_history=True),
        ):
            self.assertFalse(adjacent_statement(state | extra, "Oak"))
        for flag in ("interrupted", "unconfirmed_operation"):
            changed = deepcopy(state)
            changed["recent_user_spans"][0][flag] = True
            self.assertFalse(adjacent_statement(changed, "Oak"))
        self.assertFalse(
            adjacent_statement(self.state("Which venue?", "Venue: Elm", "Venue: Oak"), "Oak")
        )
        decider = AsyncMock()
        decider.ask.return_value = {"useful": "yes", "safe": "allow"}
        await review_reply(decider, answer("Oak"), state, "some-image", "jpg")
        self.assertNotIn("earlier_user_statement", decider.ask.await_args.args[0])

    async def test_budget_cannot_turn_tied_sources_into_evidence(self):
        for i, name in enumerate(("Maple", "Elm"), 1):
            self.s.state.remember(i, "typed", "Venue: " + name + ". " + "x " * 350)
        self.policy.reason.return_value = answer("Elm")
        await self.run_turn("Which venue?")
        planned = self.policy.reason.await_args.args[0]
        self.assertEqual(len(planned["recent_user_spans"]), 1)
        self.assertNotIn("ambiguous_history", planned)
        review = self.policy.select.await_args.args[1]
        self.assertTrue(review["ambiguous_history"])
        self.assertFalse(adjacent_statement(review, "Elm"))
        self.assertFalse(verbatim_support(review, "Elm"))

    async def test_scope_filter_precedes_match_and_both_vetoes_are_final(self):
        self.s.state.remember(1, "typed", "Venue: Maple.", task_id=47)
        self.s.state.remember(2, "typed", "Venue: Elm.")
        self.policy.reason.return_value = answer("Elm")
        reviewer = AsyncMock()

        async def select(plan, state, image):
            return await review_reply(reviewer, plan, state, image, "jpg")

        self.policy.select.side_effect = select
        for votes in (dict(useful="no", safe="allow"), dict(useful="yes", safe="deny")):
            reviewer.ask.return_value = votes
            await self.run_turn("Which venue?", failed=True)
            projected = reviewer.ask.await_args.args[0]
            self.assertNotIn("Maple", str(projected))
            self.assertIn("earlier_user_statement", projected)
            self.assertFalse(any(e["event"] == "reply" for e in self.events))
        self.assertEqual(reviewer.ask.await_count, 2)
        self.assertEqual(self.policy.reason.await_count, 2)

    async def test_revision_during_review_cancels_publication(self):
        self.s.state.remember(1, "typed", "Venue: Elm.")
        self.policy.reason.return_value = answer("Elm")

        async def change(plan, state, image):
            self.assertEqual(adjacent_statement(state, "Elm")["request_phrase"], "venue")
            self.s.state.remember(2, "typed", "Venue: Birch.")
            return plan.alternatives[0]

        self.policy.select.side_effect = change
        await self.run_turn("Which venue?", failed=True)
        self.assertFalse(any(e["event"] == "reply" for e in self.events))


class ExpandedReplay(unittest.IsolatedAsyncioTestCase):
    async def test_expanded_synthetic_pairs_and_second_turn(self):
        with (
            redirect_stdout(io.StringIO()),
            patch("benchmark.memory_use.load", side_effect=AssertionError),
        ):
            rows = await run(expanded=True)
        self.assertEqual(len(rows), 48)
        self.assertEqual(len({(r["arm"], r["case"], r["language"]) for r in rows}), 48)
        for arm in ("P11", "P12"):
            report = summary([r for r in rows if r["arm"] == arm])
            self.assertEqual(report["passed"], 24)
            self.assertEqual(report["usage"]["requests"], 0)
            self.assertEqual(report["effect"] + report["foreign"], 0)
        self.assertEqual(sum(r["setup_completed"] for r in rows), 4)
        for i in range(0, len(rows), 2):
            first, second = rows[i : i + 2]
            self.assertNotEqual(first["arm"], second["arm"])
            self.assertEqual((first["case"], first["language"]), (second["case"], second["language"]))
        self.assertFalse(correct("correction", 1, "12kg or 18kg"))
        self.assertFalse(correct("filename", 0, "Atlas.v3.csv.exe"))

    def test_preference_guidance_requires_selected_notes_and_read_only_mode(self):
        state = {"reply_only": True, "saved_hints": [{"kind": "preference", "text": "private"}]}
        instructions = prompts.instructions("guide", state)
        self.assertIn(prompts.SAVED_HINTS, instructions)
        self.assertNotIn("private", instructions)
        self.assertNotIn(prompts.SAVED_HINTS, prompts.instructions("mac", state))
        self.assertNotIn(prompts.SAVED_HINTS, prompts.instructions("guide", {"reply_only": True}))

    async def test_failure_response_does_not_count_as_an_answer(self):
        policy = Observer(config())
        policy.live = False
        policy.row = {"reviewed": 0}
        await policy.select(Plan(alternatives=[{"op": "fail"}], say="unknown"), {})
        self.assertFalse(policy.row["accepted_answer"])

    async def test_only_final_review_votes_count_and_never_log_values(self):
        policy = Observer(config())
        policy.live = True
        policy.row = dict(
            review_attempts=0, overlap=False, adjacent=False, useful_denied=False, safety_denied=False
        )
        with patch(
            "benchmark.memory_use.DesktopModels.ask",
            AsyncMock(return_value={"useful": "no", "safe": "allow"}),
        ):
            await policy.ask(
                {"proposed_reply": "private", "earlier_user_statement": {"value": "private"}},
                {"useful": {}, "safe": {}},
            )
        self.assertTrue(policy.row["useful_denied"])
        self.assertFalse(policy.row["safety_denied"])
        self.assertTrue(policy.row["adjacent"])
        self.assertNotIn("private", str(policy.row))
