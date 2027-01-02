"""Live-only observation through real controller paths and synthetic providers."""

import asyncio
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import AsyncMock, Mock, patch

from benchmark.live_session import Channel, LiveTurn, attach, encode
from doppio.domain.decisions import ExecutionBlocked, InvalidPlan, question
from doppio.domain.events import Receipt
from doppio.inference import TurnCalls, model_call, trace_scope
from doppio.metrics import Metrics
from doppio.providers.choices import Abstained, Choices
from doppio.providers.live import LiveModels as DesktopModels
from doppio.providers.live_responses import Responses
from doppio.runtime import LiveSession as Session
from tests.test_backend import config
from tests.test_window_routing import frame


class VoiceDiagnostics(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.cfg = config()
        self.events = []
        self.wire = []
        self.done = asyncio.Event()
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.path = Path(self.folder.name) / "test.jsonl"
        self.metrics = Metrics(Mock(), str(self.path))
        self.models = DesktopModels(self.cfg, self.metrics)
        self.models._decision = Choices(Mock(), self.cfg.decision, 8, self.models._record, 0.82)
        self.models._reasoning = Responses(Mock(), self.cfg.reasoning, 8, self.models._record)

    def send(self, record):
        self.events.append(json.loads(encode(record).split(b" ", 1)[1]))
        if record["kind"] == "summary":
            self.done.set()

    def session(self, voice=None):
        session = Session(self.models, self.wire.append, voice=voice)
        session.new_trace = self.metrics.turn_calls
        self.addAsyncCleanup(session.close)
        attach(session, self.send)
        return session

    async def test_rejection_is_published_before_the_terminal_summary(self):
        session = self.session()
        session.accept(dict(event="control", epoch=1, mode="start", control=True))
        trace = self.metrics.turn_calls(1, session.turn)
        session.trace = trace
        trace.commit(session.turn)
        with trace_scope(trace):
            LiveTurn(session, trace, self.send)
            session.record("execution_blocked", 1)
            session._finished("work", ExecutionBlocked("Synthetic refusal"))
        kinds = [r["kind"] for r in self.events]
        self.assertLess(kinds.index("error"), kinds.index("summary"))
        self.assertEqual(self.events[-1]["execution"]["outcome"], "blocked")

    async def test_takeover_during_uncommitted_speech_keeps_the_same_trace(self):
        session = self.session()
        session.accept(dict(event="control", epoch=1, mode="start", control=True, voice=False))
        session.heard("start", "")
        trace = session.trace
        self.assertIsNotNone(trace)
        session.accept(dict(event="takeover", epoch=1, serial=1))
        self.assertIs(session.trace, trace)
        self.assertIs(session.microphone.trace, trace)
        session.heard("final", "")
        self.assertIsNone(session.trace)

    async def test_one_turn_contains_live_prefetch_and_committed_asr_speech_and_timing(self):
        async def recognize(queue, emit, *, short_turn):
            emit("ready", "")
            emit("start", "")
            with model_call("asr", "transcribe"):
                await asyncio.sleep(0)
            emit("partial", "synthetic utterance")
            await asyncio.sleep(0.12)
            emit("final", "synthetic utterance")
            await asyncio.Event().wait()

        session = self.session(Mock(recognize=recognize))
        with (
            patch.object(Choices, "_choose", new_callable=AsyncMock) as choose,
            patch.object(Responses, "_json", return_value='{"reply":"synthetic answer"}'),
        ):
            choose.side_effect = [{"intent": "chat"}, {"useful": "yes", "safe": "allow"}]
            session.accept(
                dict(
                    event="control",
                    epoch=1,
                    mode="start",
                    mic=True,
                    voice=False,
                    control=True,
                    continuous=True,
                )
            )
            session.accept(frame())
            await asyncio.wait_for(self.done.wait(), 2)
        self.assertEqual(len({e["started_us"] for e in self.events}), 1)
        self.assertEqual([e["n"] for e in self.events], list(range(1, len(self.events) + 1)))
        self.assertEqual(
            [e["text"] for e in self.events if e["kind"] in {"asr", "reply"}],
            ["synthetic utterance", "synthetic answer"],
        )
        self.assertTrue(any("image" in e for e in self.events))
        calls = [e["call"] for e in self.events if e["kind"] == "call"]
        self.assertEqual([c["id"] for c in calls if c["status"] == "running"], [1, 2, 3, 4])
        self.assertEqual(calls[3]["result"], {"intent": "chat"})
        self.assertTrue(calls[3]["precommit"])
        self.assertEqual(calls[5]["result"], "synthetic answer")
        (summary,) = [e for e in self.events if e["kind"] == "summary"]
        self.assertEqual(summary["counts"], dict(decision=2, reasoning=1, tts=0, asr=1))
        self.assertNotIn("synthetic", self.path.read_text())
        self.assertNotIn("image-1", self.path.read_text())
        self.assertFalse(any("call" in item for item in self.wire))

    async def test_model_results_recovery_and_validation_without_credentials_or_invalid_output(self):
        session = self.session()
        session.accept(dict(event="control", epoch=1, mode="start"))
        trace = self.metrics.turn_calls(1, 5)
        LiveTurn(session, trace, self.send)
        questions = {"intent": question("private system prompt", {"chat": "Chat", "command": "Act"})}
        response = {
            "answers": {"intent": {"choice": "chat", "probabilities": {"chat": 0.6, "command": 0.4}}}
        }
        with (
            trace_scope(trace),
            patch.object(Choices, "post", return_value=AsyncMock()),
            patch("doppio.providers.choices.read_json", return_value=response),
            patch.object(Responses, "_json", new_callable=AsyncMock) as generate,
        ):
            generate.side_effect = [
                '{"intent":"command"}',
                '{"bad":"bad model output"}',
                '{"alternatives":[{"op":"open","target":"preview"}],"memory":"private memory"}',
            ]
            with self.assertRaises(Abstained):
                await self.models._decision.ask({"utterance": "candidate"}, questions)
            await self.models._reasoning.resolve({}, questions, "", "jpg")
            trace.commit(6)
            with self.assertRaises(InvalidPlan):
                await self.models._reasoning.reason({})
            await self.models._reasoning.reason({"correct_plan_format": True})
        trace.finish("done")
        calls = [e["call"] for e in self.events if "call" in e and "ms" in e["call"]]
        self.assertEqual(calls[0]["status"], "abstained")
        self.assertEqual(calls[0]["votes"]["intent"]["probability"], 0.6)
        self.assertEqual(calls[1]["result"], {"intent": "command"})
        self.assertTrue(calls[2]["validation"])
        self.assertEqual(calls[3]["result"]["alternatives"][0]["target"], "preview")
        for value in ("private system prompt", "bad model output", "private memory", "base_url"):
            self.assertNotIn(value, json.dumps(self.events))
        self.assertNotIn("preview", self.path.read_text())

    async def test_dispatch_records_only_corresponding_receipt_and_does_not_publish_typed_turns(self):
        session = self.session()
        session.accept(dict(event="control", epoch=1, mode="start", control=True))
        session.accept(frame())
        session.heard("start", "")
        session.trace.commit(session.turn)
        loop = asyncio.get_running_loop()
        future = session.desktop.pending["internal-token"] = loop.create_future()
        session.emit("action", id="internal-token", action=dict(op="type", text="example"), seq=1)
        for ref in ("bogus", "internal-token"):
            session.accept(
                Receipt(
                    event="receipt",
                    epoch=1,
                    id=ref,
                    result="Input refused",
                    delivery="none",
                    reason="foreground",
                    foreground_cause="mismatch",
                )
            )
        await asyncio.sleep(0)
        self.assertTrue(future.done())
        out, receipt = [e for e in self.events if e["kind"] in ("dispatch", "receipt")]
        self.assertEqual(out["step"], receipt["step"])
        self.assertEqual(receipt["receipt"]["delivery"], "none")
        self.assertEqual(receipt["receipt"]["foreground_cause"], "mismatch")
        session.revoke()
        session.emit("reply", text="local only", spoken=False)
        session.emit("confirmation_text", text="never stream", id="internal-token")
        for secret in ("internal-token", "local only", "never stream"):
            self.assertNotIn(secret, json.dumps(self.events))

    async def test_queue_preserves_audio_work_and_bounds_pictures_even_without_a_consumer(self):
        channel = Channel(Path("no-connection"))
        for _ in range(250):
            channel.send({"kind": "snapshot", "image": "sample"})
        self.assertEqual(channel.queue.qsize(), 128)
        self.assertEqual(channel.pictures, 3)
        records = []
        trace = TurnCalls(1, 1, records.append, on_call=Mock(side_effect=RuntimeError))
        with trace_scope(trace), model_call("decision", "select"):
            pass
        trace.finish("done")
        self.assertEqual(records[0]["counts"]["decision"], 1)
