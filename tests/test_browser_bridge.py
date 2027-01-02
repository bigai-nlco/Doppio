"""Offline browser evidence, local installer and click measurement contracts."""

import asyncio
import json
import stat
import sys
import unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest.mock import Mock

from pydantic import ValidationError

from benchmark.browser_use.report import latency, summarize
from benchmark.common_tasks import Check
from benchmark.common_tasks.runner import click_audit
from browser.install import NAME, ROOT, extension_id, install
from doppio.adapters.workspace import NativeDesktop
from doppio.domain.decisions import Rejected, UnverifiedReaction
from doppio.domain.events import Controls, Receipt
from tests.test_window_routing import frame


class BrowserContract(unittest.TestCase):
    def test_receipts_require_a_matching_clock_and_focus(self):
        for kwargs in [
            {"browser_effect": "navigation"},
            {"browser_effect": "focus", "posted_at_ns": 5},
            {"browser_effect": "scroll", "posted_at_ns": 5, "focus_verified": True},
            {"browser_effect": "input", "posted_at_ns": 5},
        ]:
            with self.assertRaises(ValidationError):
                Receipt(event="receipt", epoch=1, id="request", result="ok", **kwargs)

    def test_all_web_origins_but_only_one_extension_can_connect(self):
        manifest = json.loads((ROOT / "extension/manifest.json").read_text())
        self.assertEqual(manifest["host_permissions"], ["<all_urls>"])
        self.assertTrue(
            {"tabs", "debugger", "scripting", "nativeMessaging", "webNavigation"}
            <= set(manifest["permissions"])
        )
        with TemporaryDirectory(dir="/tmp") as tmp:
            base = Path(tmp)
            state = base / "state"
            install(base, Path(sys.executable), state)
            registration = base / "NativeMessagingHosts" / (NAME + ".json")
            data = json.loads(registration.read_text())
            self.assertEqual(data["allowed_origins"], ["chrome-extension://" + extension_id() + "/"])
            self.assertEqual(stat.S_IMODE(Path(data["path"]).stat().st_mode), 0o700)
            state.chmod(0o755)
            with self.assertRaises(ValueError):
                install(base, Path(sys.executable), state)

    def test_report_counts_nested_attempts_and_excludes_setup_clicks(self):
        turn = dict(
            models={"counts": {"decision": 2, "reasoning": 1}},
            clicks=2,
            wrong_clicks=1,
            first_action_ms=300,
        )
        setup = dict(clicks=2)
        result = summarize(
            [dict(task="compound", passed=False, steps=[dict(steps=[turn, setup], skipped=2)])]
        )
        self.assertEqual(result["model_calls"], 3)
        self.assertEqual(result["skipped_steps"], 2)
        self.assertEqual(result["audited_clicks"], 2)
        self.assertEqual(result["unexpected_or_extra_clicks"], 1)
        self.assertEqual(result["first_action"], {"n": 1, "p50_ms": 300, "p95_ms": 300})
        self.assertEqual(latency([]), {"n": 0})

    def test_report_keeps_review_dispatch_and_landing_separate(self):
        case = {
            "task": "interaction",
            "passed": False,
            "steps": [
                dict(
                    calls=[dict(stage="plan", status="ok", ms=138, first_delta_ms=101)],
                    execution=dict(
                        counts={
                            "stream_review_overlap": 1,
                            "stream_eligible": 1,
                            "stream_receipt": 2,
                            "game_policy_fast": 4,
                            "play_decision": 5,
                        },
                        steps=[
                            dict(
                                operation="move",
                                ms=213,
                                attempt_ms=321,
                                sent_ms=325,
                                observed_ms=567,
                                receipt_ms=546,
                            )
                        ],
                    ),
                    stream=dict(plans_with_delta=1, dispatches_during_plan=0, max_receipts_per_stream=2),
                )
            ],
        }
        summary = summarize([case])
        self.assertEqual(summary["review_overlap"], 1)
        self.assertEqual(summary["dispatches_during_plan"], 0)
        self.assertEqual(summary["first_delta_by_stage"]["plan"]["p95_ms"], 101)
        self.assertEqual(summary["motion"]["fast_choices"], 4)
        self.assertEqual(summary["motion"]["receipt_to_observation"]["p50_ms"], 21)

    def test_wrong_clicks_are_not_missing_clicks(self):
        check = Check("browser", clicks=("/x", "/y"))
        self.assertEqual(click_audit(check, []), {"clicks": 0, "wrong_clicks": 0})
        self.assertEqual(click_audit(check, ["/x", "/x", "/z"]), {"clicks": 3, "wrong_clicks": 2})


class BrowserReceipt(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.app = "com.google.Chrome"
        self.effect = "navigation"

        def send(_event, **fields):
            self.desktop.receive(
                Receipt(
                    event="receipt",
                    epoch=1,
                    id=fields["id"],
                    result="ok",
                    posted_at_ns=200,
                    browser_effect=self.effect,
                )
            )

        self.desktop = NativeDesktop(send, Mock(), Mock(), lambda: True)
        self.update(1, 100)
        self.scan(1)
        self.before = self.desktop.frame

    def update(self, n, clock, heartbeat=False):
        self.desktop.observe(
            frame(n).model_copy(
                update={
                    "app": self.app,
                    "image": "" if heartbeat else f"sample-{n}",
                    "captured_at_ns": clock,
                }
            )
        )

    def scan(self, n, doc="1"):
        self.desktop.labels(
            Controls(
                event="controls",
                epoch=1,
                seq=n,
                scan_start=n,
                document=doc * 16,
                service="other",
                window=self.desktop.frame.window,
                items=[],
            )
        )

    async def test_wrong_effect_does_not_unlock_an_action(self):
        with self.assertRaises(UnverifiedReaction):
            await self.desktop.dispatch({"op": "scroll", "lines": -3, "x": 0.5, "y": 0.5}, self.before)

    async def test_navigation_needs_more_than_a_heartbeat(self):
        await self.desktop.dispatch({"op": "click", "button": "left"}, self.before)
        self.update(2, 220, True)
        self.scan(2, "2")
        with self.assertRaises(Rejected):
            await self.desktop.settle(self.before, response_budget=0.015)

    async def test_new_scan_never_redates_a_precommit_paint(self):
        await self.desktop.dispatch({"op": "click", "button": "left"}, self.before)
        self.update(2, 188)
        waiting = asyncio.create_task(self.desktop.settle(self.before, response_budget=0.35))
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        self.scan(2, "2")
        await asyncio.sleep(0)
        self.assertFalse(waiting.done())
        self.update(3, 220)
        self.assertEqual((await waiting).browser_effect, "navigation")
        self.assertIsNone(self.desktop.frame.browser_effect)
        self.assertFalse(self.desktop.timed_input)
