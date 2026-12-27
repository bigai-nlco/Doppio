"""Local lifecycle, ambiguous retrieval and mid-turn invalidation using disposable stores."""

import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from benchmark.memory_lifecycle import replay
from doppio.adapters.saved_memory import HintFile
from doppio.core.saved_memory import SavedMemory, audience_id
from doppio.domain.context import Frame
from doppio.domain.saved_memory import Hint, HintBook
from doppio.domain.tasks import Task
from tests.test_episodic_memory import answer
from tests.test_memory_learning import LearningFixture, code, extract


class Lifecycle(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.store = HintFile(Path(directory.name) / "memory")
        self.m = SavedMemory(self.store, audience_id("test"))
        self.frame = Frame(1, "A", "editor", "synthetic", time.monotonic())

    def cmd(self, text, app="editor"):
        return self.m.command(text, app)

    def add(self, topic, text, scope="app"):
        self.cmd(f"save preference {scope} {text}")
        number = self.store.load().serial
        if topic:
            self.cmd(f"topic {number} {topic}")
        return self.cmd(f"enable {number}")

    def workflow(self, topic, text):
        self.cmd("learn on")
        self.assertTrue(
            self.m.propose(extract(topic, text, "app"), topic, "editor", ["inspect", "edit"])
        )
        self.cmd("accept " + code(self.cmd("pending")))
        number = self.store.load().serial
        for op in ("enable", "route", "reuse", "consult"):
            self.cmd(f"{op} {number}")

    def lookup(self, text):
        return self.m.for_task(Task(1, text, "running", ("editor", "A", None)), self.frame, text)

    def test_conflict_is_withheld_until_resolution_in_the_right_scope(self):
        self.add("annual reports", "global value", "global")
        self.add("annual reports", "local value")
        self.assertIn("withheld", self.add("reports-annual", "another value"))
        for i in range(1, 4):
            self.cmd(f"route {i}")
        audit = self.cmd("audit")
        self.assertIn("#2, #3", audit)
        self.assertNotIn("annual", audit)
        self.assertNotIn("value", audit)
        self.assertEqual(self.m.selected("editor", "annual reports"), [])
        self.assertFalse(self.m.routing("editor", "reports"))
        self.assertEqual(self.m.selected("other", "reports")[0]["text"], "global value")
        before = self.store.load()
        self.cmd("resolve 2", "other")
        self.cmd("resolve 1")
        SavedMemory(self.store, audience_id("different")).command("resolve 2", "editor")
        self.assertEqual(before, self.store.load())
        self.assertIn("Disabled #3", self.cmd("resolve 2"))
        self.assertEqual(
            self.m.selected("editor", "reports"), [dict(kind="preference", text="local value")]
        )
        kept = self.store.load()
        self.assertEqual(kept.items[:2], before.items[:2])
        self.assertFalse(kept.items[2].audience or kept.items[2].route)
        self.assertEqual(len(kept.items), 3)
        self.assertIn("another value", self.cmd("show 3"))

    def test_conflicted_methods_cannot_reach_a_planner_by_another_route(self):
        self.workflow("monthly budget", "checked one")
        self.workflow("budget monthly", "checked two")
        self.workflow("tables", "other")
        self.assertFalse(self.m.routing("editor", "monthly budget"))
        self.assertFalse(self.m.workflow("editor", "monthly budget"))
        self.assertIsNone(self.lookup("apply previous method"))
        self.assertIsNone(self.lookup("monthly budget"))
        self.assertEqual(self.lookup("tables")["exact"][0], 3)
        self.cmd("resolve 2")
        first, winner, _ = self.store.load().items
        self.assertFalse(first.reuse or first.route or first.consult or first.audience)
        self.assertTrue(winner.route and winner.consult and winner.reuse)
        self.assertEqual(self.lookup("monthly budget")["exact"][0], 2)

    def test_equal_exact_methods_cannot_fall_through_to_sole_consult(self):
        self.workflow("graphs", "one")
        self.workflow("tables", "two")
        self.cmd("enable 2")
        self.cmd("reuse 2")
        self.assertIsNone(self.lookup("graphs and tables"))
        self.assertEqual(self.lookup("previous")["previous"][0], 1)

    def test_weak_shared_fragment_does_not_pick_newest_or_an_unrelated_method(self):
        self.add("north region", "north")
        self.add("south region", "south")
        self.add("weekly regional summary", "task")
        self.assertFalse(self.m.selected("editor", "region", context="weekly regional summary"))
        self.assertEqual(
            [
                h["text"]
                for h in self.m.selected("editor", "north region", context="weekly regional summary")
            ],
            ["north"],
        )
        self.assertEqual(
            self.m.selected("editor", "continue", context="weekly regional summary")[0]["text"], "task"
        )
        self.assertEqual(len(self.m.selected("editor", "north and south region")), 2)

    def test_qualifiers_and_chinese_disambiguation(self):
        self.add("报告1", "first")
        self.add("报告２", "second")
        self.assertEqual(self.m.selected("editor", "查看报告2")[0]["text"], "second")
        self.assertFalse(self.m.selected("editor", "报告3"))
        self.assertFalse(self.m.selected("editor", "报告"))
        self.add("version A", "alpha")
        self.assertFalse(self.m.selected("editor", "version B"))
        self.cmd("route 3")
        self.assertFalse(self.m.routing("editor", "version C"))
        self.add("version B", "beta")
        self.assertEqual([h["text"] for h in self.m.selected("editor", "version A")], ["alpha"])
        self.assertFalse(self.m.selected("editor", "version"))
        self.assertIn("No conflicting", self.cmd("audit"))

    def test_expiry_boundary_prunes_even_when_full_and_never_reuses_id(self):
        with patch("doppio.core.saved_memory.time.time", return_value=1700000000) as clock:
            self.add("report", "gone")
            self.cmd("expire 1 7")
            self.add("sheets", "stays")
            self.cmd("expire 2 8")
            for i in range(22):
                self.cmd(f"save preference global filler {i}")
            self.assertIn("full", self.cmd("save preference global next"))
            self.assertIn("#1", self.cmd("audit"))
            self.assertNotIn("#2", self.cmd("audit"))
            self.assertIn("UTC", self.cmd("list"))
            self.assertIn("no expiry", self.cmd("expire 2 never"))
            clock.return_value += 7 * 86400 - 1
            self.assertTrue(self.m.selected("editor", "report"))
            clock.return_value += 1
            self.assertFalse(self.m.selected("editor", "report"))
            self.assertIn("#25", self.cmd("save preference global next"))
            self.assertNotIn("gone", self.store.path.read_text())
            clock.return_value += 10 * 86400
            self.assertTrue(self.m.selected("editor", "sheets"))

    def test_expiry_cannot_be_cleared_after_elapsed_or_by_invalid_arguments(self):
        self.add("receipt", "short lived")
        self.cmd("expire 1 1")
        before = self.store.load()
        for bad in ("-1", "3651", "0", "never now", "1.2", "１"):
            self.cmd("expire 1 " + bad)
        self.assertEqual(self.store.load(), before)
        with patch("doppio.core.saved_memory.time.time", return_value=time.time() + 90000):
            self.assertIn("Unknown", self.cmd("expire 1 never"))
        self.assertFalse(self.store.load().items)

    def test_find_is_local_normalized_scoped_and_includes_disabled_entries(self):
        self.add("quarterly", "ＰＤＦ   Files")
        self.cmd("disable 1")
        self.add("pdf files", "global note", "global")
        result = self.cmd("find pdf files")
        self.assertIn("#1", result)
        self.assertIn("#2", result)
        self.assertNotIn("Files", result)
        self.assertNotIn("global note", result)
        self.assertNotIn("#1", self.cmd("find pdf files", "elsewhere"))
        self.assertNotIn("#1", self.cmd("find quarterly", None))

    def test_correction_preserves_identity_and_expiry_but_revokes_every_grant(self):
        self.workflow("charts", "old method")
        self.cmd("expire 1 5")
        before = self.store.load()
        self.assertNotIn("old method", self.cmd("correct 1 update", "other"))
        preview = self.cmd("correct 1 revised method")
        self.assertIn("old method", preview)
        self.assertIn("revised method", preview)
        self.assertEqual(self.store.load(), before)
        token = code(preview)
        self.cmd("accept " + token, "other")
        self.assertEqual(self.store.load(), before)
        self.cmd("accept " + token)
        after = self.store.load()
        self.assertEqual(after.serial, 1)
        entry = after.items[0]
        self.assertEqual(entry.text, "revised method")
        self.assertEqual((entry.topic, entry.expires), ("charts", before.items[0].expires))
        self.assertFalse(entry.audience or entry.reuse or entry.consult or entry.route or entry.phases)
        self.assertNotIn("old method", self.store.path.read_text())
        self.assertFalse(self.m.selected("editor", "charts"))
        self.assertIn("No current", self.cmd("accept " + token))

    def test_correction_rejection_timeout_and_external_update(self):
        self.add("summary", "original")
        token = code(self.cmd("correct 1 rejected"))
        self.cmd("reject " + token)
        self.assertIn("No current", self.cmd("accept " + token))
        token = code(self.cmd("correct 1 late"))
        with patch("doppio.core.saved_memory.time.monotonic", return_value=time.monotonic() + 301):
            self.assertIn("No current", self.cmd("accept " + token))
        self.assertIn("original", self.cmd("show 1"))
        token = code(self.cmd("correct 1 outdated"))
        other = SavedMemory(self.store, self.m.audience)
        other.command("edit 1 newer", "editor")
        self.assertIn("No current", self.cmd("accept " + token))
        self.assertIn("newer", self.cmd("show 1"))

    def test_concurrent_resolve_never_partially_disables_a_group(self):
        self.add("export data", "first")
        self.add("data export", "second")
        before = self.store.load()
        with patch.object(self.store, "replace", side_effect=ValueError):
            self.assertIn("unavailable", self.cmd("resolve 1"))
        self.assertEqual(self.store.load(), before)
        self.assertFalse(self.m.selected("editor", "export data"))

    def test_old_store_duplicates_do_not_prevent_revocation(self):
        base = Hint(id=1, kind="preference", topic="topic", text="one", audience=self.m.audience)
        self.store.replace(HintBook(), HintBook(serial=2, items=[base, base.updated(id=2, text="two")]))
        self.assertFalse(self.m.selected("editor", "topic"))
        self.cmd("disable 1")
        self.assertEqual(self.m.selected("editor", "topic")[0]["text"], "two")


class LifecycleSession(LearningFixture, unittest.IsolatedAsyncioTestCase):
    async def test_commands_are_local_and_correction_is_timed_and_cancelled(self):
        self.cmd("save preference app private detail")
        self.cmd("enable 1")
        for command in ("audit", "find detail", "expire 1 3", "correct 1 replacement"):
            self.cmd(command)
            self.assertFalse(any(e.get("spoken") for e in self.events))
        self.assertTrue(self.s.saved_memory.pending)
        self.assertIn("forget_candidate", self.s.jobs)
        self.s.accept(dict(event="control", mode="pause", epoch=2))
        self.assertFalse(self.s.saved_memory.pending)
        self.policy.reason.assert_not_awaited()
        self.policy.ask.assert_not_awaited()
        self.assertFalse(self.s.tasks.timeline.events or self.s.state.spans)

    async def test_identical_text_from_a_different_note_cannot_replace_inflight_evidence(self):
        self.cmd("save preference global same text")
        self.cmd("enable 1")
        self.cmd("save preference app same text")

        async def replace(*args, **kwargs):
            self.s.saved_memory.command("disable 1", "editor")
            self.s.saved_memory.command("enable 2", "editor")
            return answer()

        self.policy.reason.side_effect = replace
        await self.run_turn("anything", failed=True)
        self.policy.select.assert_not_awaited()
        self.assertFalse(any(e["event"] == "reply" for e in self.events))

    async def test_expiry_before_planner_can_release_a_method_blocks_review(self):
        self.enable_workflow()
        self.cmd("expire 1 1")
        now = time.time()
        with patch("doppio.core.saved_memory.time.time", return_value=now) as clock:

            async def late(*args, **kwargs):
                clock.return_value = now + 90000
                return answer()

            self.policy.reason.side_effect = late
            await self.run_turn("use charts", "command", failed=True)
        self.policy.select.assert_not_awaited()
        self.assertFalse(self.store.load().items)

    async def test_scoped_task_context_cannot_displace_explicit_current_topic(self):
        for index, topic in enumerate(
            ("annual inventory review", "inventory review meeting", "weather"), 1
        ):
            self.cmd(f"save preference global saved {index}")
            self.cmd(f"topic {index} {topic}")
            self.cmd(f"enable {index}")
        self.s.tasks.begin("annual inventory review meeting", self.s.frame)
        self.s.tasks.interrupt(self.s.state, self.s.epoch, self.s.frame, manual=False)
        await self.run_turn("weather")
        self.assertEqual(
            self.policy.reason.await_args.args[0]["saved_hints"],
            [{"kind": "preference", "text": "saved 3"}],
        )


class LifecycleReplay(unittest.TestCase):
    def test_bilingual_year_at_capacity(self):
        results = replay()
        self.assertEqual(results["P13"], dict(attempted=168, passed=168, misses={}))
        self.assertEqual(results["P12"]["misses"], {"current": 24, "conflict": 24})
