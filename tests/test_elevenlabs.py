import asyncio
import base64
import struct
import unittest
import uuid
from unittest.mock import AsyncMock, MagicMock

from pydantic import ValidationError

from doppio.config import Config, Recognition, Synthesis
from doppio.domain.decisions import Rejected
from doppio.services.session import describe
from doppio.speech import recognize, synthesize
from tests.test_backend import config


class ElevenLabs(unittest.IsolatedAsyncioTestCase):
    def setUp(self):
        self.key = uuid.uuid4().hex
        self.asr = Recognition(
            wire="elevenlabs",
            model="scribe_v2_realtime",
            base_url="wss://speech.example/v1",
            api_key=self.key,
            language="zh",
        )
        self.tts = Synthesis(
            wire="elevenlabs",
            model="eleven_multilingual_v2",
            base_url="https://speech.example",
            api_key=self.key,
            voice="voice_ID",
            reference_wav="never-open.wav",
        )
        self.http = MagicMock()

    def test_independent_apis_and_voice_validation(self):
        original = config()
        cfg = original.model_dump()
        for role, endpoint in (("asr", self.asr), ("tts", self.tts)):
            mixed = Config.model_validate(cfg | {role: endpoint})
            self.assertEqual(getattr(mixed, role).headers(), {"xi-api-key": self.key})
            other = "tts" if role == "asr" else "asr"
            self.assertEqual(getattr(mixed, other).wire, getattr(original, other).wire)
            wrong = self.asr.base_url if role == "tts" else self.tts.base_url
            with self.assertRaises(ValidationError):
                Config.model_validate(cfg | {role: endpoint.model_dump() | {"base_url": wrong}})
        for voice in (None, "", "../other", "id?key", "a/voice", "two words"):
            with self.assertRaises(ValidationError):
                Synthesis(
                    wire="elevenlabs",
                    base_url=self.tts.base_url,
                    model=self.tts.model,
                    **({"voice": voice} if voice is not None else {}),
                )
        with self.assertRaises(ValueError):
            Recognition(wire="elevenlabs", model="scribe", base_url=self.asr.base_url).headers()

    def socket(self):
        ws = AsyncMock()
        self.http.ws_connect.return_value.__aenter__.return_value = ws
        replies = asyncio.Queue()
        ws.receive_json.side_effect = replies.get
        replies.put_nowait({"message_type": "session_started"})
        return ws, replies

    async def test_recognition_onset_partial_and_one_final_per_utterance(self):
        ws, replies = self.socket()
        audio = asyncio.Queue()
        events = asyncio.Queue()
        speech = struct.pack("<h", 2000) * 320
        quiet = bytes(640)
        task = asyncio.create_task(
            recognize(self.http, self.asr, audio, lambda *event: events.put_nowait(event))
        )
        try:
            async with asyncio.timeout(2):
                self.assertEqual(await events.get(), ("ready", ""))
                await audio.put(quiet)
                await asyncio.sleep(0)
                self.http.ws_connect.assert_not_called()
                for i in range(2):
                    if i:
                        ws, replies = self.socket()
                    await audio.put(speech * 5)
                    self.assertEqual(await events.get(), ("start", ""))
                    replies.put_nowait({"message_type": "partial_transcript", "text": "你"})
                    self.assertEqual(await events.get(), ("partial", "你"))
                    await audio.put(quiet * 15)
                    await asyncio.sleep(0)
                    for _ in range(2):
                        replies.put_nowait({"message_type": "committed_transcript", "text": " 你好 "})
                    self.assertEqual(await events.get(), ("final", "你好"))
                    packets = [call.args[0] for call in ws.send_json.await_args_list]
                    self.assertEqual([packet["commit"] for packet in packets], [False, True])
                    for packet in packets:
                        self.assertEqual(packet["message_type"], "input_audio_chunk")
                        self.assertEqual(packet["sample_rate"], 16000)
                    self.assertEqual(
                        b"".join(base64.b64decode(p["audio_base_64"]) for p in packets),
                        (quiet if i == 0 else b"") + speech * 5 + quiet * 15,
                    )
                args, kwargs = self.http.ws_connect.call_args
                self.assertEqual(args, ("wss://speech.example/v1/speech-to-text/realtime",))
                self.assertEqual(kwargs["headers"], {"xi-api-key": self.key})
                self.assertEqual(
                    kwargs["params"],
                    {
                        "model_id": self.asr.model,
                        "commit_strategy": "manual",
                        "audio_format": "pcm_16000",
                        "language_code": "zh",
                    },
                )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)
        self.assertTrue(task.cancelled())

    async def test_cancel_during_transcription_closes_stream_without_final(self):
        ws, replies = self.socket()
        audio = asyncio.Queue()
        events = []
        sent = asyncio.Event()
        ws.send_json.side_effect = lambda _: sent.set()
        task = asyncio.create_task(
            recognize(
                self.http,
                self.asr.model_copy(update={"language": "auto"}),
                audio,
                lambda *event: events.append(event),
            )
        )
        await audio.put(struct.pack("<h", 2000) * 1600)
        await asyncio.wait_for(sent.wait(), 1)
        self.assertNotIn("language_code", self.http.ws_connect.call_args.kwargs["params"])
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.http.ws_connect.return_value.__aexit__.assert_awaited_once()
        replies.put_nowait({"message_type": "committed_transcript", "text": "late"})
        await asyncio.sleep(0)
        self.assertEqual(events, [("ready", ""), ("start", "")])

    async def test_premature_or_malformed_transcript_cannot_submit(self):
        for packet in (
            {"message_type": "committed_transcript", "text": "early"},
            {"message_type": "partial_transcript", "text": "x" * 5001},
            {"message_type": "committed_transcript", "text": 7},
            {"message_type": "auth_error", "error": self.key},
        ):
            _, replies = self.socket()
            replies.put_nowait(packet)
            audio = asyncio.Queue()
            await audio.put(struct.pack("<h", 2000) * 1600)
            events = []
            with self.assertRaises(ExceptionGroup) as caught:
                async with asyncio.timeout(1):
                    await recognize(
                        self.http, self.asr, audio, lambda *event, log=events: log.append(event)
                    )
            self.assertNotIn(self.key, describe(caught.exception))
            self.assertEqual(events, [("ready", ""), ("start", "")])

    async def test_synthesis_streams_one_voice_across_languages_and_closes_early(self):
        async def chunks(size):
            self.assertEqual(size, 3840)
            yield b"a"
            yield b"bcd"
            await asyncio.Future()

        response = AsyncMock(status=200, content_type="audio/pcm")
        response.content.iter_chunked = chunks
        self.http.post.return_value.__aenter__.return_value = response
        stream = synthesize(self.http, self.tts, "你好")
        try:
            self.assertEqual(await anext(stream), b"abcd")
        finally:
            await stream.aclose()
        self.http.post.return_value.__aexit__.assert_awaited_once()
        self.http.post.assert_called_once_with(
            "https://speech.example/v1/text-to-speech/voice_ID/stream",
            headers={"xi-api-key": self.key},
            json={"model_id": "eleven_multilingual_v2", "text": "你好"},
            params={"output_format": "pcm_24000"},
            allow_redirects=False,
        )

    async def test_reject_failed_wrong_or_truncated_audio(self):
        async def chunks(_):
            yield b"a"

        for status, content_type in ((403, "audio/pcm"), (200, "audio/mpeg"), (200, "audio/pcm")):
            response = AsyncMock(status=status, content_type=content_type)
            response.content.iter_chunked = chunks
            self.http.post.return_value.__aenter__.return_value = response
            with self.assertRaises(Rejected):
                await anext(synthesize(self.http, self.tts, "test"))
