"""Exercise real WebSocket framing with an isolated, loopback-only peer."""

import asyncio
import base64
import unittest

from aiohttp import web
from aiohttp.test_utils import TestServer

from doppio.config import Recognition, Synthesis
from doppio.domain.decisions import Rejected
from doppio.providers.http import connection
from doppio.providers.sglang import socket
from doppio.speech import recognize, synthesize


class Streaming(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self):
        app = web.Application()
        app.router.add_get("/v1/realtime", self.asr)
        app.router.add_post("/v1/audio/speech", self.tts)
        self.server = await self.enterAsyncContext(TestServer(app))
        self.http = await self.enterAsyncContext(connection())
        self.url = str(self.server.make_url("/v1"))
        self.cfg = Recognition(model="asr", base_url=self.url.replace("http:", "ws:"), wire="sglang")
        self.waiting = asyncio.Event()
        self.closed = asyncio.Event()
        self.received = asyncio.Queue()
        self.chunks = asyncio.Queue()
        self.events = []
        self.metrics = {}
        self.ack = {"type": "session.updated", "session": {"turn_detection": {"type": "server_vad"}}}

    async def asr(self, req):
        self.query = dict(req.query)
        ws = web.WebSocketResponse()
        await ws.prepare(req)
        self.ws = ws
        self.update = await ws.receive_json()
        await ws.send_json(self.ack)
        async for msg in ws:
            self.received.put_nowait(msg.json())
        self.closed.set()
        return ws

    async def tts(self, req):
        self.body = await req.json()
        resp = web.StreamResponse(headers={"Content-Type": "audio/pcm"})
        await resp.prepare(req)
        await resp.write(b"abc")
        await resp.write(b"d")
        return resp

    def hear(self, event, value):
        self.events.append((event, value))
        if event in ("ready", "final", "partial"):
            self.waiting.set()

    async def signal(self):
        await asyncio.wait_for(self.waiting.wait(), 2)
        self.waiting.clear()

    async def start(self):
        task = asyncio.create_task(
            recognize(self.http, self.cfg, self.chunks, self.hear, metric=self.metrics.__setitem__)
        )

        async def stop():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(stop)
        await self.signal()
        return task

    async def segment(self, index, text, final):
        await self.ws.send_json(
            dict(type="transcription.segment", segment_id=index, text=text, is_final=final)
        )

    async def test_revised_hypotheses_and_consecutive_finals(self):
        self.cfg.language = "zh"
        task = await self.start()
        self.assertEqual(self.query, {"intent": "transcription"})
        self.assertEqual(self.update["type"], "session.update")
        session = self.update["session"]
        self.assertEqual(session["language"], "zh")
        self.assertEqual(session["decode_interval_ms"], 600)
        self.assertEqual(session["turn_detection"]["silence_duration_ms"], 300)
        for n in range(2):
            self.chunks.put_nowait(bytes(640))
            audio = await asyncio.wait_for(self.received.get(), 1)
            self.assertEqual(
                audio,
                dict(type="input_audio_buffer.append", audio=base64.b64encode(bytes(640)).decode()),
            )
            await self.ws.send_json({"type": "input_audio_buffer.speech_started"})
            for text in ["调", "调整"]:
                await self.segment(n, text, False)
                await self.signal()
                self.assertEqual(self.events[-1], ("partial", text))
            await self.ws.send_json({"type": "input_audio_buffer.speech_stopped"})
            await self.segment(n, " 调整位置 ", True)
            await self.signal()
            await self.segment(n, "duplicate", True)
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        await asyncio.wait_for(self.closed.wait(), 1)
        self.assertEqual([t for k, t in self.events if k == "final"], ["调整位置"] * 2)
        self.assertEqual([k for k, _ in self.events].count("start"), 2)
        self.assertEqual(set(self.metrics), {"asr_ready_ms", "asr_first_partial_ms", "asr_finalize_ms"})

    async def test_no_final_without_end_of_speech(self):
        task = await self.start()
        self.assertNotIn("language", self.update["session"])
        await self.ws.send_json({"type": "input_audio_buffer.speech_started"})
        await self.segment(0, "fragment", True)
        with self.assertRaises(ExceptionGroup) as group:
            await asyncio.wait_for(task, 2)
        self.assertIsInstance(group.exception.exceptions[0], Rejected)
        self.assertFalse(any(k == "final" for k, _ in self.events))

    async def test_malformed_or_unbound_segments_fail_closed(self):
        for bad in [
            dict(segment_id=1, text="a", is_final=False),
            dict(segment_id=0, text="a", is_final="true"),
            dict(segment_id=0, text=None, is_final=False),
            dict(segment_id=True, text="a", is_final=False),
        ]:
            task = await self.start()
            await self.ws.send_json({"type": "input_audio_buffer.speech_started"})
            await self.segment(0, "before", False)
            await self.signal()
            await self.ws.send_json(dict(type="transcription.segment", **bad))
            with self.assertRaises(ExceptionGroup):
                await asyncio.wait_for(task, 2)
        self.assertFalse(any(k == "final" for k, _ in self.events))

    async def test_configuration_error_never_exposes_remote_detail(self):
        for ack in [
            {"type": "error", "error": "private"},
            {"type": "session.updated", "session": {"turn_detection": None}},
            {"type": "session.updated", "session": {"turn_detection": {"type": "manual"}}},
        ]:
            self.ack = ack
            with self.assertRaises(Rejected) as failure:
                async with socket(self.http, self.cfg):
                    self.fail("Failed setup emitted ready")
            self.assertNotIn("private", str(failure.exception))

    async def test_streamed_pcm_uses_configured_voice(self):
        cfg = Synthesis(
            model="custom",
            wire="sglang",
            base_url=self.url,
            language="English",
        )
        pcm = b"".join([chunk async for chunk in synthesize(self.http, cfg, "test")])
        self.assertEqual(pcm, b"abcd")
        self.assertEqual(
            self.body,
            dict(
                model="custom",
                voice="default",
                language="English",
                stream=True,
                stream_format="audio",
                response_format="pcm",
                input="test",
            ),
        )

    async def test_phrase_stream_closes_on_interrupt(self):
        from unittest.mock import patch

        calls = []
        closed = asyncio.Event()

        async def stream(http, cfg, text):
            calls.append((text, cfg.voice))
            if len(calls) == 1:
                yield b"ab"
            else:
                try:
                    yield b"cd"
                    await asyncio.Event().wait()
                finally:
                    closed.set()

        cfg = Synthesis(model="m", wire="sglang", base_url=self.url)
        self.assertIsNone(cfg.mandarin_voice)
        with patch("doppio.providers.sglang.synthesize", stream):
            audio = synthesize(self.http, cfg, "One. Two. Three.")
            self.assertEqual(await anext(audio), b"ab")
            self.assertEqual(await anext(audio), b"cd")
            await asyncio.wait_for(audio.aclose(), 1)
        self.assertTrue(closed.is_set())
        self.assertEqual(calls, [("One.", "default"), ("Two.", "default")])

    def test_lan_is_opt_in_literal_and_keyless(self):
        for cls, scheme in [(Recognition, "ws"), (Synthesis, "http")]:
            base = dict(model="m", wire="sglang", base_url=scheme + "://10.0.0.3:8000/v1")
            with self.assertRaises(ValueError):
                cls(**base)
            self.assertEqual(cls(**base, allow_private_http=True).headers(), {})
            with self.assertRaises(ValueError):
                cls(**base, allow_private_http=True, api_key="secret").headers()
            for addr in ("example.org", "8.8.8.8", "169.254.169.254"):
                with self.assertRaises(ValueError):
                    cls(**(base | {"base_url": scheme + "://" + addr}), allow_private_http=True)
        with self.assertRaises(ValueError):
            Recognition(model="asr", wire="sglang", base_url="ws://localhost", decode_interval_ms=50)
