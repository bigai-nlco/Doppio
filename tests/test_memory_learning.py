"""No network, personal memory files, native desktop or real input."""

import asyncio
import json
import re
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from doppio.adapters.saved_memory import HintFile
from doppio.core.saved_memory import SavedMemory, audience_id, verified_phases
from doppio.domain.actions import Plan
from doppio.domain.decisions import InvalidPlan, Rejected
from doppio.domain.tasks import Task
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session
from tests.test_backend import config
from tests.test_episodic_memory import answer, recall


def extract(topic, text, scope="global"):
    return json.dumps(dict(topic=topic, text=text, scope=scope))


def code(preview):
    return re.search(r"/memory accept ([a-f0-9]+)", preview)[1]


class MemoryRules(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = HintFile(Path(directory.name) / "notes")
        self.m = SavedMemory(self.store, audience_id("one"))
        self.cmd("learn on")

    def cmd(self, command):
        return self.m.command(command, "editor")

    def suggest(self, text="我喜欢蓝色图表"):
        return self.m.propose(extract("图表", text), text, "editor", [])

    def accept(self):
        return self.cmd("accept " + code(self.cmd("pending")))

    def test_draft_is_local_unshared_preview_and_confirmation_are_mandatory(self):
        self.assertTrue(self.suggest())
        self.cmd("accept invalid")
        self.assertFalse(self.store.path.exists())
        preview = self.cmd("pending")
        self.assertIn("蓝色", preview)
        self.cmd("reject " + code(preview))
        self.cmd("accept " + code(preview))
        self.assertFalse(self.store.path.exists())
        self.suggest()
        self.cmd("accept " + code(preview))
        self.assertFalse(self.store.path.exists())
        self.accept()
        self.assertFalse(self.m.selected("editor"))
        self.assertEqual(self.store.load().serial, 1)

    def test_no_model_authority_and_no_unattributed_preference(self):
        self.assertFalse(self.m.propose(extract("chart", "always send"), "chart", "editor", []))
        self.assertFalse(self.m.propose(extract("chart", "edit"), "chart", "editor", ["edit"]))
        self.assertFalse(self.m.propose(extract("topic", "chart"), "chart", None, []))
        raw = json.loads(extract("chart", "chart"))
        for field in ("reuse", "audience", "phases", "id", "approval"):
            with self.assertRaises(ValueError):
                self.m.propose(json.dumps(raw | {field: True}), "chart", "editor", [])
        self.assertFalse(self.store.path.exists())

    def test_stale_confirmation_expires_or_loses_to_a_concurrent_edit(self):
        self.suggest()
        token = code(self.cmd("pending"))
        with patch("doppio.core.saved_memory.time.monotonic", return_value=time.monotonic() + 301):
            self.cmd("accept " + token)
        self.assertFalse(self.store.path.exists())
        self.suggest()
        token = code(self.cmd("pending"))
        SavedMemory(self.store, self.m.audience).command("save preference global outside", None)
        self.cmd("accept " + token)
        self.assertEqual([h.text for h in self.store.load().items], ["outside"])

    def test_duplicate_and_confirmed_same_topic_replacement(self):
        self.suggest()
        self.accept()
        self.cmd("enable 1")
        self.assertFalse(self.suggest())
        self.assertTrue(self.suggest("我喜欢绿色图表"))
        self.assertIn("Replace #1", self.cmd("pending"))
        self.assertIn("蓝色", self.m.selected(None, "图表")[0]["text"])
        self.accept()
        self.assertEqual(self.store.load().serial, 1)
        self.assertFalse(self.m.selected(None))
        self.assertIn("绿色", self.cmd("show 1"))
        self.cmd("save preference global ＰＤＦ   Files")
        self.assertIn("Already", self.cmd("save preference global pdf files"))
        self.assertEqual(self.store.load().serial, 2)

    def test_topic_filter_app_ranking_budget_and_expiry(self):
        self.suggest()
        self.accept()
        self.cmd("save preference app 图表用绿色")
        self.cmd("topic 2 图表")
        self.cmd("save experience app review footer")
        self.cmd("save preference global short")
        for i in range(1, 5):
            self.cmd(f"enable {i}")
        self.assertEqual(self.m.selected("editor", "查看图表")[0]["text"], "图表用绿色")
        self.assertLessEqual(len(self.m.selected("editor", "查看图表")), 2)
        self.assertNotIn("蓝色", str(self.m.selected("editor", "查看图表")))
        self.assertIn("蓝色", str(self.m.selected("other", "查看图表")))
        self.assertEqual(
            [x["text"] for x in self.m.selected("editor", "Footer")], ["review footer", "short"]
        )
        self.assertEqual([x["text"] for x in self.m.selected("other", "Footer")], ["short"])
        self.cmd("expire 3 1")
        with patch("doppio.core.saved_memory.time.time", return_value=time.time() + 90000):
            self.assertEqual(len(self.m.selected("editor", "Footer")), 1)
        self.assertNotIn("footer", self.store.path.read_text())

    def test_reuse_needs_verified_categories_fresh_consent_and_unambiguous_match(self):
        self.cmd("save experience app raw text")
        self.cmd("enable 1")
        self.cmd("reuse 1")
        self.assertIsNone(self.m.workflow("editor", "raw text"))
        for i, topic in enumerate(("charts", "reports"), 2):
            self.m.propose(
                extract(topic, topic + " note", "app"), topic, "editor", ["inspect", "select"]
            )
            self.accept()
            self.cmd("enable " + str(i))
            self.assertFalse(self.m.workflow("editor", topic))
            self.cmd("reuse " + str(i))
            self.assertEqual(self.m.workflow("editor", topic), (i, ("inspect", "select")))
        self.assertFalse(self.m.workflow("editor", "reports charts"))
        self.assertFalse(self.m.workflow("other", "charts"))
        self.assertFalse(SavedMemory(self.store, audience_id("new")).workflow("editor", "charts"))
        self.cmd("edit 2 new")
        self.cmd("enable 2")
        self.cmd("reuse 2")
        self.assertIsNone(self.m.workflow("editor", "charts new"))

    def test_only_complete_verified_journals_with_no_external_effect_are_eligible(self):
        t = Task(1, "goal", "finished", ("editor", "A", None))
        t.propose({"op": "click"}, False)
        t.acknowledge(True)
        t.proof = "visual"
        self.assertFalse(verified_phases(t))
        t.observed()
        self.assertEqual(verified_phases(t), ["navigate"])
        for key, value in (
            ("external", True),
            ("handoff", True),
            ("resumed", True),
            ("status", "review"),
            ("incomplete", True),
            ("proof", "gesture"),
            ("proposals", 2),
            ("recallable", False),
        ):
            with self.subTest(key=key), patch.object(t, key, value):
                self.assertFalse(verified_phases(t))
        t.propose({"op": "send"}, True)
        t.acknowledge(True)
        t.observed()
        t.proof = "visual"
        self.assertFalse(verified_phases(t))


class LearningFixture:
    async def asyncSetUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.store = HintFile(Path(folder.name) / "notes")
        self.policy = DesktopModels(config(), Mock())
        self.policy._reasoning = AsyncMock()
        self.policy.ask = AsyncMock(return_value={"intent": "reply_only"})
        self.policy.reason = AsyncMock(return_value=answer("private reply"))
        self.policy.select = AsyncMock(side_effect=lambda plan, *_: plan.alternatives[0])
        self.events = []
        self.s = Session(self.policy, self.events.append, hint_store=self.store)
        self.addAsyncCleanup(self.s.close)
        self.send("control", mode="start", control=True)
        self.send("frame", seq=1, app="editor", window="A", image="synthetic")

    def send(self, event, **fields):
        self.s.accept(dict(event=event, epoch=1, **fields))

    def cmd(self, argument):
        self.events.clear()
        self.send("say", text="/memory " + argument)
        return next(e["text"] for e in self.events if e["event"] == "reply")

    async def run_turn(self, text, route="reply_only", *, failed=False):
        self.events.clear()
        self.policy.ask.return_value = {"intent": route}
        self.send("say", text=text)
        async with asyncio.timeout(3):
            await asyncio.gather(self.s.jobs["work"], return_exceptions=True)
            await asyncio.sleep(0)
        self.assertEqual(any(e["event"] == "error" for e in self.events), failed)
        self.assertFalse(any(e["event"] == "action" for e in self.events))

    def enable_workflow(self):
        self.cmd("learn on")
        self.s.saved_memory.propose(
            extract("charts", "private note", "app"), "charts", "editor", ["inspect", "navigate"]
        )
        self.cmd("accept " + code(self.cmd("pending")))
        self.cmd("enable 1")
        self.cmd("reuse 1")
        self.cmd("learn off")


class LearningSession(LearningFixture, unittest.IsolatedAsyncioTestCase):
    async def test_lookup_invalid_terminal_format_has_one_reviewed_replacement(self):
        self.s.tasks.timeline.record(None, "request", "sample")
        self.policy.reason.side_effect = [recall(), InvalidPlan(), answer()]
        await self.run_turn("history")
        self.assertTrue(self.policy.reason.await_args.args[0]["correct_reply_format"])
        self.policy.select.assert_awaited_once()
        self.policy.reason.side_effect = [recall(), InvalidPlan(), InvalidPlan()]
        await self.run_turn("history", failed=True)
        self.policy.select.assert_awaited_once()
        self.assertEqual(self.policy.reason.await_count, 6)

    async def test_review_veto_is_never_retried(self):
        self.s.tasks.timeline.record(None, "request", "sample")
        self.policy.reason.side_effect = [recall(), answer()]
        self.policy.select.side_effect = Rejected("veto")
        await self.run_turn("history", failed=True)
        self.assertEqual(self.policy.reason.await_count, 2)
        self.policy.select.assert_awaited_once()

    async def test_typed_preference_only_no_reply_no_pixels_no_automatic_save(self):
        provider = self.policy._reasoning.extract_memory
        provider.return_value = extract("charts", "I prefer blue charts")
        await self.run_turn("no learning")
        provider.assert_not_awaited()
        self.cmd("learn on")
        await self.run_turn("I prefer blue charts")
        provider.assert_awaited_once_with(
            dict(kind="preference", text="I prefer blue charts", phases=[])
        )
        self.assertFalse(self.store.path.exists())
        self.cmd("accept " + code(self.cmd("pending")))
        self.assertFalse(self.s.saved_memory.selected("editor"))
        self.cmd("enable 1")
        await self.run_turn("unrelated")
        self.assertNotIn("saved_hints", self.policy.reason.await_args.args[0])
        await self.run_turn("charts")
        self.assertIn("saved_hints", self.policy.reason.await_args.args[0])
        self.s.accept(dict(event="control", mode="pause", epoch=2))
        self.assertFalse(self.s.saved_memory.learning or self.s.saved_memory.pending)

    async def test_learning_is_optional_and_late_result_after_disable_is_ignored(self):
        self.cmd("learn on")
        started = asyncio.Event()

        async def late(*args):
            started.set()
            try:
                await asyncio.Event().wait()
            except asyncio.CancelledError:
                return extract("charts", "charts")

        self.policy._reasoning.extract_memory.side_effect = late
        await self.run_turn("charts")
        await asyncio.wait_for(started.wait(), 1)
        self.cmd("learn off")
        await asyncio.sleep(0)
        self.assertFalse(self.s.saved_memory.pending or self.store.path.exists())

    async def test_pending_poll_does_not_cancel_extraction(self):
        started = asyncio.Event()
        release = asyncio.Event()

        async def wait_for_result(*args):
            started.set()
            await release.wait()
            return extract("charts", "blue charts")

        self.cmd("learn on")
        self.policy._reasoning.extract_memory.side_effect = wait_for_result
        await self.run_turn("blue charts")
        await asyncio.wait_for(started.wait(), 1)
        self.assertIn("Still checking", self.cmd("pending"))
        release.set()
        await self.s.jobs["learn"]
        self.assertIn("blue charts", self.cmd("pending"))

    async def test_untrusted_extraction_error_does_not_disclose_or_mutate(self):
        self.cmd("learn on")
        self.policy._reasoning.extract_memory.side_effect = ValueError("sensitive payload")
        await self.run_turn("blue charts")
        self.assertNotIn("sensitive payload", str(self.events))
        self.assertFalse(self.s.saved_memory.pending or self.store.path.exists())
        self.policy._reasoning.extract_memory.reset_mock()
        await self.run_turn("screen question", "screen_reply")
        self.policy._reasoning.extract_memory.assert_not_awaited()

    async def test_disabled_store_and_wrong_app_never_seed_planner(self):
        self.enable_workflow()
        self.send("frame", seq=2, app="other", window="B", image="other")
        await self.run_turn("open charts", "command")
        self.assertNotIn("prior_workflow", self.policy.reason.await_args.args[0])
        self.send("frame", seq=3, app="editor", window="A", image="original")
        self.cmd("disable 1")
        await self.run_turn("inspect charts", "command")
        self.assertNotIn("prior_workflow", self.policy.reason.await_args.args[0])

    async def test_only_planner_sees_categories_and_review_still_required(self):
        self.enable_workflow()
        await self.run_turn("open charts", "command")
        planned = self.policy.reason.await_args.args[0]
        reviewed = self.policy.select.await_args.args[1]
        self.assertEqual(planned["prior_workflow"], ["inspect", "navigate"])
        self.assertNotIn("private note", str(planned))
        self.assertNotIn("prior_workflow", reviewed)
        self.assertNotIn("prior_workflow", str(self.policy.ask.await_args))
        self.policy.select.side_effect = Rejected("veto")
        await self.run_turn("inspect charts", "command", failed=True)
        self.assertEqual(self.policy.select.await_count, 2)

    async def test_planning_rechecks_revoke_and_repaint_before_release(self):
        self.enable_workflow()

        async def disable(*args):
            self.s.saved_memory.command("disable 1", "editor")
            return args[0].alternatives[0]

        self.policy.select.side_effect = disable
        await self.run_turn("open charts", "command", failed=True)
        self.assertFalse(any(e["event"] == "reply" for e in self.events))
        self.cmd("enable 1")
        self.cmd("reuse 1")

        async def change(*args, **kwargs):
            self.send("frame", seq=2, app="editor", window="A", image="repaint")
            return answer()

        self.policy.reason.side_effect = change
        self.policy.select.reset_mock()
        await self.run_turn("open charts", "command", failed=True)
        self.policy.select.assert_not_awaited()

    async def test_verified_session_completion_proposes_only_abstract_phases(self):
        self.cmd("learn on")
        self.policy.ask.return_value = {"intent": "command"}
        self.policy._reasoning.extract_memory.return_value = extract("charts", "Check charts", "app")
        self.policy.reason.side_effect = [
            Plan(alternatives=[dict(op="click", x=0.3, y=0.4)], more=True),
            answer(),
        ]
        self.events.clear()
        posted = asyncio.Event()

        def output(event):
            self.events.append(event)
            if event["event"] == "action":
                posted.set()

        self.s.output = output
        self.send("say", text="open charts")
        async with asyncio.timeout(3):
            job = self.s.jobs["work"]
            await posted.wait()
            action = next(e for e in self.events if e["event"] == "action")
            self.send("receipt", id=action["id"], result="ok")
            self.send("frame", seq=2, app="editor", window="A", image="changed")
            await job
            await asyncio.sleep(0)
        self.assertEqual(self.s.tasks.records[1].status, "finished")
        self.policy._reasoning.extract_memory.assert_awaited_once_with(
            {"kind": "experience", "text": "open charts", "phases": ["navigate"]}
        )
        self.assertFalse(self.store.path.exists())
        self.cmd("accept " + code(self.cmd("pending")))
        self.assertEqual(self.store.load().items[0].phases, ["navigate"])
