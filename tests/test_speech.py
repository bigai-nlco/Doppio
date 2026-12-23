import asyncio
import base64
import struct
import unittest
from unittest.mock import AsyncMock

from doppio.config import Recognition, Synthesis
from doppio.speech import asr_session, recognize, synthesize


class Socket:
    def __init__(self):
        self.sent = []
        self.received = asyncio.Queue()
        self.received.put_nowait({"type": "session.created"})

    async def __aenter__(self):
        return self

    async def __aexit__(self, *args):
        pass

    def ws_connect(self, *args, **kwargs):
        return self

    async def receive_json(self):
        return await self.received.get()

    async def send_json(self, event):
        self.sent.append(event)
        if "session" in event:
            self.received.put_nowait({"type": "session.updated"})
        if event.get("final"):
            self.received.put_nowait({"type": "transcription.delta", "delta": "h"})
            self.received.put_nowait({"type": "transcription.done", "text": "hello", "item_id": "123"})
        if event["type"] == "input_text_buffer.commit":
            self.received.put_nowait(
                {"type": "response.audio.delta", "delta": base64.b64encode(b"ab").decode()}
            )
            self.received.put_nowait({"type": "response.audio.done"})


class TestSpeech(unittest.IsolatedAsyncioTestCase):
    async def test_dashscope_language_and_local_batch_settings(self):
        base = "ws://127.0.0.1/api-ws/v1"
        asr = Recognition(model="asr", base_url=base, wire="dashscope", language="zh", silence_ms=128)
        session = asr_session(asr)
        self.assertEqual(session["input_audio_transcription"], {"language": "zh"})
        self.assertEqual(session["turn_detection"]["silence_duration_ms"], 200)
        self.assertEqual(asr.silence_ms, 128)
        self.assertEqual(
            asr_session(asr.model_copy(update={"language": "auto"}))["input_audio_transcription"], {}
        )
        tts = Synthesis(
            model="tts",
            base_url=base,
            wire="dashscope",
            language="Chinese",
            voice="Primary",
            mandarin_voice="Secondary",
            reference_wav="unused.wav",
            mandarin_reference={"reference_wav": "unused.wav", "reference_text": "private"},
        )
        http = Socket()
        self.assertEqual([c async for c in synthesize(http, tts, "你好")], [b"ab"])
        self.assertEqual(
            http.sent[0]["session"],
            {
                "voice": "Secondary",
                "language_type": "Chinese",
                "mode": "commit",
                "response_format": "pcm",
                "sample_rate": 24000,
            },
        )

    async def test_qwen_vllm_cycle(self):
        http = Socket()
        cfg = Recognition(base_url="ws://127.0.0.1:8001/v1", model="Qwen/Qwen3-ASR-1.7B")
        events = []
        audio = asyncio.Queue()
        final = asyncio.Event()

        def heard(event, text):
            events.append((event, text))
            if event == "final":
                final.set()

        task = asyncio.create_task(recognize(http, cfg, audio, heard))
        await audio.put(struct.pack("<h", 2000) * 320)
        for _ in range(15):
            await audio.put(bytes(640))
        async with asyncio.timeout(1):
            await final.wait()
        self.assertEqual(events, [("ready", ""), ("start", ""), ("partial", "h"), ("final", "hello")])
        self.assertFalse(http.sent[1]["final"])
        self.assertTrue(http.sent[-1]["final"])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)

    async def test_dashscope_one_final_per_id(self):
        http = Socket()
        cfg = Recognition(base_url="ws://127.0.0.1", model="asr", wire="dashscope")
        events = []
        task = asyncio.create_task(
            recognize(http, cfg, asyncio.Queue(), lambda *args: events.append(args))
        )
        await asyncio.sleep(0)
        http.received.put_nowait(
            {"type": "conversation.item.input_audio_transcription.text", "text": "a", "stash": "b"}
        )
        for _ in range(2):
            http.received.put_nowait(
                {
                    "type": "conversation.item.input_audio_transcription.completed",
                    "transcript": "abc",
                    "item_id": "x",
                }
            )
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        self.assertEqual(events, [("ready", ""), ("partial", "ab"), ("final", "abc")])
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)
        tts = Synthesis(base_url="ws://127.0.0.1", model="tts", wire="dashscope")
        chunks = [c async for c in synthesize(Socket(), tts, "Hi")]
        self.assertEqual(chunks, [b"ab"])

    async def test_pcm_alignment(self):
        async def chunks(_):
            yield b"a"
            yield b"bcde"
            yield b"f"

        cfg = Synthesis(base_url="http://127.0.0.1:8091/v1", model="tts")
        response = AsyncMock(status=200, content_type="audio/pcm")
        response.content.iter_chunked = chunks
        http = unittest.mock.MagicMock()
        http.post.return_value.__aenter__.return_value = response
        blocks = [c async for c in synthesize(http, cfg, "test")]
        self.assertEqual(blocks, [b"abcd", b"ef"])
