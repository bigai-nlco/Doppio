"""Turn accounting through real adapters with synthetic transport, no live requests."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from benchmark.voice_monitor import read_metrics, summarize
from doppio import batch
from doppio.adapters.workspace import NativeDesktop
from doppio.domain.decisions import InputRefused, UnchangedView
from doppio.domain.events import Receipt
from doppio.inference import TurnCalls, model_call, trace_scope
from doppio.metrics import Metrics
from doppio.providers.choices import Choices
from doppio.providers.live import LiveModels as DesktopModels
from doppio.providers.live_responses import Responses
from doppio.runtime import LiveSession as Session
from tests.test_backend import config
from tests.test_window_routing import frame


class TurnAccounting(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "test.jsonl"
        self.metrics = Metrics(Mock(), str(self.path))

    def rows(self):
        return [json.loads(s) for s in self.path.read_text().splitlines()]

    def test_distinguish_effect_from_delivery_and_response(self):
        for signals, expected in [
            (["planner_failed", "reply"], "failed"),
            (["question", "reply"], "question"),
            (["receipt_focus_verified", "effect_unknown", "question"], "unknown"),
            (["observed_change"], "unverified"),
            (["window_search_verified"], "window_search_verified"),
            (["folder_open_verified"], "folder_open_verified"),
            (["window_search_verified", "execution_blocked"], "blocked"),
        ]:
            trace = self.metrics.turn_calls(1, 1)
            trace.commit(1)
            with trace_scope(trace):
                if signals[0] not in ("planner_failed", "question"):
                    for key in ("dispatch_attempt", "proposal_click", "dispatch_sent", "receipt_ok"):
                        self.metrics(key)
                for key in signals:
                    self.metrics(key)
                trace.finish("done")
            self.assertEqual(self.rows()[-1]["execution"]["outcome"], expected)

    def test_later_refusal_does_not_inherit_a_verified_prefix(self):
        trace = self.metrics.turn_calls(1, 1)
        trace.commit(1)
        with trace_scope(trace):
            for key in (
                "dispatch_attempt",
                "proposal_search",
                "dispatch_sent",
                "receipt_ok",
                "window_search_verified",
                "dispatch_attempt",
                "proposal_press",
                "dispatch_sent",
                "receipt_refused",
                "input_obscured",
                "delivery_none",
            ):
                self.metrics(key)
            trace.finish("error")
        result = self.rows()[-1]["execution"]
        self.assertEqual(result["outcome"], "refused")
        self.assertEqual(result["steps"][0]["evidence"], "window_search_verified")
        self.assertEqual(result["steps"][1]["delivery"], "none")
        self.assertEqual(result["steps"][1]["reason"], "obscured")

    def test_summary_keeps_zero_changes_and_excludes_free_text(self):
        common = dict(epoch=2, turn=4)
        records = [
            common | dict(metric=k, value=v)
            for k, v in [
                ("settle_frames", 2),
                ("settle_frames", 3),
                ("settle_changes", 0),
                ("controls_count", 25),
                ("controls_empty_fields", 0),
                ("search_scoped", 1),
                ("window_search_stop_address", 1),
                ("window_private", 10),
            ]
        ]
        records.append(
            common
            | dict(
                metric="turn_models",
                value=3,
                committed=True,
                execution={
                    "sent": 1,
                    "timestamped": 1,
                    "unverified_effects": 1,
                    "blocked": "private",
                    "events": ["private"],
                },
            )
        )
        (row,) = summarize(records)
        self.assertEqual((row["settle_frames"], row["settle_changes"]), (5, 0))
        self.assertEqual((row["controls_count"], row["controls_empty_fields"]), (25, 0))
        self.assertEqual((row["execution_sent"], row["execution_unverified_effects"]), (1, 1))
        self.assertEqual(row["window_search_stop_address"], 1)
        self.assertNotIn("private", str(row))

    async def test_posted_click_and_heartbeats_do_not_establish_a_result(self):
        trace = self.metrics.turn_calls(1, 1)
        trace.commit(1)
        with trace_scope(trace):
            desktop = NativeDesktop(Mock(), self.metrics, Mock(), lambda: True)
            original = frame().model_copy(update=dict(app="com.google.Chrome", captured_at_ns=10))
            desktop.observe(original)
            before = desktop.frame
            task = asyncio.create_task(
                desktop.dispatch(dict(op="click", button="left", x=0.1, y=0.2), before, routine=True)
            )
            await asyncio.sleep(0)
            token = desktop.emit.call_args.kwargs["id"]
            desktop.receive(
                Receipt(
                    event="receipt", epoch=1, id=token, result="ok", posted_at_ns=20, info="dispatched"
                )
            )
            await task
            for seq in [2, 3]:
                desktop.observe(original.model_copy(update=dict(seq=seq, image="", captured_at_ns=None)))
            with self.assertRaises(UnchangedView):
                await desktop.settle(before, response_budget=0.01)
        trace.finish("error")
        summary = self.rows()[-1]["execution"]
        values = {e["event"]: e["value"] for e in summary["events"]}
        self.assertEqual(
            (summary["sent"], summary["timestamped"], summary["settle_timeouts"]), (1, 1, 1)
        )
        self.assertEqual(
            (values["settle_frames"], values["settle_images"], values["settle_changes"]), (2, 0, 0)
        )
        self.assertIn("click_pointer", values)
        self.assertNotIn("focus_verified", values)
        self.assertNotIn("observed_change", values)

    async def test_execution_records_delivery_and_field_proof_without_user_values(self):
        responses = iter(
            [
                dict(
                    result="Input refused",
                    reason="foreground",
                    delivery="none",
                    foreground_cause="mismatch",
                ),
                dict(result="ok", info="Verified filled text. Nothing submitted."),
            ]
        )

        def emit(event, **kw):
            desktop.receive(Receipt(event="receipt", epoch=1, id=kw["id"], **next(responses)))

        desktop = NativeDesktop(emit, self.metrics, Mock(), lambda: True)
        desktop.observe(frame())
        private = "synthetic private content"
        for turn in (1, 2):
            trace = self.metrics.turn_calls(1, turn)
            trace.commit(turn)
            with trace_scope(trace), patch("doppio.adapters.workspace._TYPING_SETTLE_SECONDS", 0):
                if turn == 1:
                    with self.assertRaises(InputRefused):
                        await desktop.dispatch(
                            {"op": "open", "target": "preview"}, desktop.frame, routine=True
                        )
                else:
                    await desktop.dispatch(
                        {"op": "fill", "fields": [{"id": "f" * 16, "text": private}]},
                        desktop.frame,
                        routine=True,
                    )
                self.metrics(private, 1)
            trace.finish("error" if turn == 1 else "done")
        first, second = [row["execution"] for row in self.rows() if row["metric"] == "turn_models"]
        self.assertEqual(
            (first["sent"], first["refused"], first["accepted"], first["unanswered"]), (1, 1, 0, 0)
        )
        self.assertEqual(
            (second["sent"], second["accepted"], second["fields_verified"], second["timestamped"]),
            (1, 1, 1, 0),
        )
        self.assertTrue(
            {"proposal_open", "foreground_mismatch", "delivery_none"}
            <= {e["event"] for e in first["events"]}
        )
        self.assertNotIn(private, self.path.read_text())
        self.assertNotIn("f" * 16, self.path.read_text())

    async def test_interruption_preserves_unanswered_and_bounded_events(self):
        trace = self.metrics.turn_calls(1, 1)
        trace.commit(1)
        with trace_scope(trace):
            self.metrics("dispatch_sent", 1)
            for i in range(220):
                self.metrics("controls_count", i)
        trace.finish("cancelled")
        summary = self.rows()[-1]["execution"]
        self.assertEqual(summary["unanswered"], 1)
        self.assertEqual(summary["accepted"], 0)
        self.assertEqual(len(summary["events"]) + summary["omitted"], 221)
        self.assertGreater(summary["omitted"], 0)

    async def test_asr_prefetch_reply_review_and_synthesis_share_the_committed_turn(self):
        cfg = config()
        asr = cfg.asr.model_copy(update={"wire": "batch", "transport": "system"})
        tts = cfg.tts.model_copy(update={"wire": "batch", "transport": "system"})
        models = DesktopModels(cfg.model_copy(update={"asr": asr, "tts": tts}), Mock())
        models._decision = Choices(Mock(), cfg.decision, 8, Mock(), 0.82)
        models._reasoning = Responses(Mock(), cfg.reasoning, 8, Mock())
        outputs = []

        async def recognize(queue, emit, *, short_turn):
            emit("ready", "")
            emit("start", "")
            text = await batch.transcribe(None, asr, b"00")
            emit("partial", text)
            await asyncio.sleep(0.01)
            emit("final", text)
            await asyncio.Event().wait()

        async def synthesize(text):
            yield await batch.clip(None, tts, text, None)

        voice = Mock(recognize=recognize, synthesize=synthesize)
        session = Session(models, outputs.append, voice=voice)
        finished = asyncio.Event()

        def write(record):
            self.metrics._append(record)
            finished.set()

        session.new_trace = lambda epoch, turn: TurnCalls(epoch, turn, write)
        self.addAsyncCleanup(session.close)
        with (
            patch("doppio.batch.local_audio.post", new_callable=AsyncMock) as post,
            patch("doppio.batch.decode_wav", return_value=b"00"),
            patch.object(Choices, "_choose", new_callable=AsyncMock) as choose,
            patch.object(Responses, "_json", new_callable=AsyncMock) as generate,
        ):
            post.side_effect = [b'{"text":"synthetic private utterance"}', b"wave"]
            choose.side_effect = [{"intent": "chat"}, {"useful": "yes", "safe": "allow"}]
            generate.return_value = '{"reply":"synthetic private answer"}'
            session.accept(
                dict(event="control", epoch=1, mode="start", mic=True, voice=True, continuous=True)
            )
            await asyncio.wait_for(finished.wait(), 2)
            (row,) = self.rows()
            self.assertEqual(row["status"], "done", [(e["event"], e.get("message")) for e in outputs])
            self.assertEqual(row["turn"], next(e["turn"] for e in outputs if e["event"] == "utterance"))
            self.assertEqual(row["counts"], {"asr": 1, "tts": 1, "decision": 2, "reasoning": 1})
            self.assertEqual(row["value"], 5)
            (report,) = summarize(read_metrics(self.path))
            self.assertEqual(report["decision_calls"], 2)
            self.assertEqual(report["reasoning_total_ms"], row["total_ms"]["reasoning"])
            self.assertEqual([c["precommit"] for c in row["calls"]], [True, True, False, False, False])
            self.assertEqual(
                [c["stage"] for c in row["calls"]],
                ["transcribe", "classify", "chat", "review", "phrase"],
            )
            self.assertNotIn("synthetic", self.path.read_text())
            self.assertEqual(self.path.stat().st_mode & 0o777, 0o600)
            self.assertTrue(all(c["ms"] >= 0 for c in row["calls"]))

    async def test_cancelled_attempt_stays_with_old_turn(self):
        pending = self.metrics.turn_calls(4, 5)

        async def old():
            with model_call("decision", "classify"):
                await asyncio.Event().wait()

        with trace_scope(pending):
            task = asyncio.create_task(old())
        await asyncio.sleep(0)
        pending.commit(6)
        pending.finish("cancelled")
        self.assertFalse(self.path.exists())
        new = self.metrics.turn_calls(4, 8)
        new.commit(8)
        with trace_scope(new):
            with self.assertRaises(TimeoutError), model_call("reasoning", "inspect"):
                raise TimeoutError("synthetic")
            with model_call("bad", "synthetic"):
                pass
        new.finish("error")
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        later, earlier = self.rows()
        self.assertEqual((earlier["turn"], later["turn"]), (6, 8))
        self.assertEqual(earlier["calls"][0]["status"], "cancelled")
        self.assertEqual(later["calls"][0]["status"], "timeout")
        self.assertEqual(later["value"], 1)
        self.assertNotIn("synthetic", self.path.read_text())

    async def test_failed_plan_and_correction_count_separately(self):
        from doppio.domain.decisions import InvalidPlan

        provider = Responses(Mock(), config().reasoning, 8, Mock())
        trace = self.metrics.turn_calls(1, 1)
        trace.commit(1)
        with (
            trace_scope(trace),
            patch.object(Responses, "_json", new_callable=AsyncMock, return_value="{}"),
        ):
            for repair in (False, True):
                with self.assertRaises(InvalidPlan):
                    await provider.reason({"correct_plan_format": repair})
        trace.finish("error")
        (row,) = self.rows()
        self.assertEqual(row["counts"]["reasoning"], 2)
        self.assertEqual([c["stage"] for c in row["calls"]], ["plan", "correction"])
        self.assertTrue(all(c["status"] == "rejected" for c in row["calls"]))
