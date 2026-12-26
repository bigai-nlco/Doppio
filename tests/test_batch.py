import asyncio
import base64
import io
import struct
import unittest
import wave
from contextlib import aclosing
from unittest.mock import AsyncMock, MagicMock, patch

from pydantic import ValidationError

from doppio import batch
from doppio.config import Recognition, Synthesis
from doppio.models import Rejected
from doppio.runtime import Session
from doppio.speech import recognize, synthesize
from tests.test_backend import config

SILENT = bytes(batch.BLOCK)
TALKING = struct.pack("<h", 2000) * 512


class Detector:
    def __init__(self):
        self.calls = 0
        self.awaiting = asyncio.Event()
        self.resumed = asyncio.Event()
        self.eot = 0.91
        self.segments = []

    async def open(self):
        pass

    async def ask(self, op, raw=b""):
        await asyncio.sleep(0)
        if op == "reset":
            return {}
        if op == "vad":
            return {"vad": float(raw == TALKING)}
        raise AssertionError(op)

    async def predict(self, segment):
        self.segments.append(bytes(segment))
        await asyncio.sleep(0)
        self.calls += 1
        self.awaiting.set()
        await self.resumed.wait()
        return {"eot": self.eot}


def tts_config():
    return Synthesis(model="TTS", base_url="http://127.0.0.1:8001/v1", wire="batch")


class BatchAudioWatchdog(unittest.IsolatedAsyncioTestCase):
    gap = 0.2

    async def asyncSetUp(self):
        self.enterContext(patch("doppio.services.segments.AUDIO_GAP_TIMEOUT_S", self.gap))
        self.transcribe = self.enterContext(patch("doppio.batch.transcribe", return_value="test"))
        self.detector = Detector()
        self.detector.eot = 0.01
        self.detector.resumed.set()
        policy = MagicMock(config=config(), detector=self.detector, pool={"asr": None})
        policy.config.asr = Recognition(
            model="test", base_url="http://localhost", wire="batch", silence_ms=128
        )
        policy.ask = AsyncMock(return_value={"intent": "ignore"})
        self.events = []
        self.received = asyncio.Queue()

        def output(message):
            self.events.append(message["event"])
            self.received.put_nowait(message)

        self.session = Session(policy, output)
        self.addAsyncCleanup(self.session.close)
        self.session.accept(dict(event="control", mode="start", epoch=1, mic=True))
        await self.wait_for_event("listening")

    async def wait_for_event(self, name):
        async with asyncio.timeout(1):
            while True:
                message = await self.received.get()
                if message["event"] == name:
                    return message

    def audio(self, raw):
        self.session.accept(dict(event="audio", epoch=1, pcm=base64.b64encode(raw).decode()))

    async def check_stall(self):
        error = await self.wait_for_event("mic_error")
        self.assertIn("Microphone audio stopped", error["message"])
        self.assertIn("reconnect", error["message"])
        self.assertFalse(self.session.active)
        self.assertNotIn("utterance", self.events)
        self.assertNotIn("action", self.events)
        self.assertNotIn("intent", self.session.jobs)

    async def test_selective_hold_retracts_a_listening_cue_before_a_spoken_stop(self):
        # Drive the real batch segmenter through the session, with fake ASR and VAD.
        self.session.cfg.runtime.speech_interruption = "selective"
        self.session.cfg.asr.opening_pause_ms = 320
        self.detector.eot = 0.95
        self.transcribe.side_effect = ["mm", "mm, stop"]
        predicted = asyncio.Event()
        output = asyncio.Event()

        async def decide(state, questions):
            if state["utterance"] == "mm":
                predicted.set()
                return {"interruption": "backchannel", "intent": "ignore"}
            return {"interruption": "interrupt", "intent": "stop"}

        async def speech(text):
            await output.wait()
            yield bytes(64)

        self.session.models.ask.side_effect = decide
        self.session.speech = MagicMock(synthesize=speech)
        self.session.reply("First slide", spoken=True)
        speaker = self.session.jobs["tts"]
        self.audio(TALKING * 10 + SILENT * 4)
        await asyncio.wait_for(predicted.wait(), 1)
        output.set()
        self.audio(TALKING * 6 + SILENT * 12)
        self.assertEqual((await self.wait_for_event("utterance"))["text"], "mm, stop")
        await self.wait_for_event("pause")
        self.assertTrue(speaker.cancelled())
        self.assertNotIn("pcm", self.events)
        self.assertEqual(self.events.count("utterance"), 1)
        self.session.models.metric.assert_any_call("speech_prediction_discarded", 1)

    async def test_frames_stop_before_first_pause(self):
        self.audio(TALKING * 10)
        await self.wait_for_event("status")
        await self.check_stall()
        self.transcribe.assert_not_awaited()

    async def test_frames_stop_after_partial_and_incomplete_vote(self):
        self.audio(TALKING * 10 + SILENT * 4)
        await self.wait_for_event("partial")
        await self.check_stall()
        self.assertEqual(self.detector.calls, 1)

    async def test_elapsed_time_cannot_complete_a_short_pause_without_samples(self):
        self.detector.eot = 0.95
        self.session.cfg.asr.opening_pause_ms = 192
        self.audio(TALKING * 10 + SILENT * 4)
        await self.wait_for_event("partial")
        await self.check_stall()

    async def test_stall_during_fast_retry_cannot_supply_the_last_quiet_frame(self):
        self.session.cfg.asr.opening_pause_ms = 0
        self.detector.predict = AsyncMock(side_effect=[{"eot": 0.1}, {"eot": 0.95}])
        self.audio(TALKING * 10 + SILENT * 4)
        await self.wait_for_event("partial")
        # Five frames trigger the retry. Only one of its two quiet frames arrives.
        self.audio(SILENT * 6)
        await self.check_stall()
        self.assertEqual(self.detector.predict.await_count, 2)

    async def check_quiet_boundary(self, voiced, quiet, maximum=1300):
        self.session.cfg.asr.silence_ms = 200
        self.session.cfg.asr.max_silence_ms = maximum
        for block, count in ((TALKING, voiced), (SILENT, quiet)):
            for offset in range(0, count, 16):
                self.audio(block * min(16, count - offset))
        await self.wait_for_event("utterance")
        self.assertTrue(self.session.listening)
        self.assertNotIn("mic_error", self.events)
        self.assertEqual(self.events.count("utterance"), 1)
        self.transcribe.assert_awaited_once()

    async def test_input_stops_after_1344_ms_of_quiet(self):
        await self.check_quiet_boundary(10, 42)

    async def test_input_stops_at_configured_704_ms_maximum(self):
        await self.check_quiet_boundary(10, 22, maximum=704)

    async def test_retry_finishes_before_the_25_second_guard(self):
        # Frame 782 would overflow a single segment. The preceding quiet
        # already satisfies the timeout before that frame arrives.
        await self.check_quiet_boundary(738, 44)

    async def test_maximum_between_retries_uses_first_complete_frame(self):
        await self.check_quiet_boundary(10, 41)
        self.assertEqual(len(self.detector.segments[-1]), (10 + 41) * batch.BLOCK)

    async def test_one_frame_short_of_maximum_still_requires_audio(self):
        self.session.cfg.asr.silence_ms = 200
        self.audio(TALKING * 10 + SILENT * 20)
        self.audio(SILENT * 20)
        await self.wait_for_event("partial")
        await self.check_stall()

    async def test_resumption_during_the_last_score_discards_the_partial(self):
        self.session.cfg.asr.silence_ms = 200
        self.session.cfg.asr.max_silence_ms = 704
        self.transcribe.side_effect = ["partial", "complete"]
        at_limit = asyncio.Event()
        first = TALKING * 10 + SILENT * 22

        async def predict(segment):
            if segment == first:
                at_limit.set()
                await asyncio.Future()
            return {"eot": 0.01}

        self.detector.predict = predict
        self.audio(first)
        await asyncio.wait_for(at_limit.wait(), 1)
        self.audio(TALKING * 4 + SILENT * 22)
        message = await self.wait_for_event("utterance")
        self.assertEqual(message["text"], "complete")
        self.assertEqual(self.events.count("utterance"), 1)
        self.assertTrue(self.transcribe.await_args.args[2].startswith(first + TALKING * 4))

    async def test_late_transcription_is_discarded_on_stall(self):
        async def late_result(*args):
            try:
                await asyncio.Future()
            except asyncio.CancelledError:
                return "late"

        self.transcribe.side_effect = late_result
        self.audio(TALKING * 10 + SILENT * 4)
        await self.check_stall()
        self.transcribe.assert_awaited_once()
        self.assertNotIn("partial", self.events)

    async def test_silence_before_speech_never_arms_the_watchdog(self):
        for _ in range(6):
            self.audio(SILENT * 2)
            await asyncio.sleep(self.gap / 4)
        await asyncio.sleep(self.gap)
        self.assertTrue(self.session.listening)
        self.assertNotIn("mic_error", self.events)
        self.assertNotIn("utterance", self.events)
        self.transcribe.assert_not_awaited()

    async def test_continuous_silence_advances_boundary_and_keeps_listening(self):
        self.audio(TALKING * 10 + SILENT * 4)
        await self.wait_for_event("partial")
        # Span more than one watchdog interval without enough quiet audio to commit yet.
        for _ in range(6):
            await asyncio.sleep(self.gap / 4)
            self.audio(SILENT * 5)
        self.assertNotIn("utterance", self.events)
        self.audio(SILENT * 11)
        await self.wait_for_event("utterance")
        # The pending read may have started before the candidate finished.
        await asyncio.sleep(self.gap * 1.5)
        self.assertEqual(self.events.count("utterance"), 1)
        self.assertNotIn("mic_error", self.events)
        self.assertTrue(self.session.listening)

    async def test_cancel_discards_stalled_turn_and_keeps_the_next_one(self):
        self.audio(TALKING * 10 + SILENT * 4)
        await self.wait_for_event("partial")
        self.session.accept(dict(event="cancel", epoch=1))
        await asyncio.sleep(self.gap * 1.5)
        self.assertTrue(self.session.listening)
        self.assertNotIn("mic_error", self.events)
        self.assertNotIn("utterance", self.events)
        self.transcribe.return_value = "next"
        self.audio(TALKING * 10)
        self.audio(SILENT * 45)
        message = await self.wait_for_event("utterance")
        self.assertEqual(message["text"], "next")
        self.assertEqual(self.events.count("listening"), 1)

    async def test_pause_and_restart_retire_the_old_watchdog(self):
        self.audio(TALKING * 10 + SILENT * 4)
        await self.wait_for_event("partial")
        self.session.accept(dict(event="control", mode="pause", epoch=2))
        self.session.accept(dict(event="control", mode="start", epoch=3, mic=True))
        await self.wait_for_event("listening")
        await asyncio.sleep(self.gap * 1.5)
        self.assertTrue(self.session.listening)
        self.assertNotIn("mic_error", self.events)
        self.assertNotIn("utterance", self.events)


class LocalBatch(unittest.IsolatedAsyncioTestCase):
    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_two_positive_blocks_do_not_cancel_work_and_onset_retains_audio(self, transcribe):
        cfg = Recognition(model="Qwen", base_url="http://localhost", wire="batch", silence_ms=128)
        queue, events, detector = asyncio.Queue(), [], Detector()
        transcribe.return_value = "corrected"
        task = asyncio.create_task(
            batch.listen(None, cfg, queue, lambda event, _: events.append(event), detector)
        )
        try:
            before = TALKING * 2 + SILENT * 4
            await queue.put(before + TALKING * 3 + SILENT * 4)
            await asyncio.wait_for(detector.awaiting.wait(), 1)
            await asyncio.sleep(0)
            self.assertEqual(events.count("start"), 1)
            transcribe.assert_awaited_once()
            self.assertEqual(
                transcribe.await_args.args[2], before[batch.BLOCK :] + TALKING * 3 + SILENT * 4
            )
        finally:
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

    async def test_asr_language_is_an_optional_explicit_form_field(self):
        base = Recognition(model="ASR", base_url="http://localhost", wire="batch")
        self.assertEqual(base.language, "auto")
        with self.assertRaises(ValidationError):
            Recognition(model="ASR", base_url="http://localhost", language="bad language")
        for code in ("auto", "zh"):
            with patch("doppio.batch.aiohttp.FormData") as form:
                http = MagicMock()
                http.post.side_effect = TimeoutError
                with self.assertRaises(TimeoutError):
                    await batch.transcribe(http, base.model_copy(update={"language": code}), SILENT)
                fields = {
                    call.args[0]: call.args[1] for call in form.return_value.add_field.call_args_list
                }
                self.assertEqual(fields.get("language"), None if code == "auto" else code)

    def test_plaintext_opt_in_is_private_speech_only(self):
        url = "http://10.0.0.7/v1"
        args = dict(model="Qwen", wire="batch")
        with self.assertRaises(ValidationError):
            Recognition(base_url=url, **args)
        for bad in ("http://example.com", "http://169.254.1.12", "http://8.8.8.8/v1"):
            with self.assertRaises(ValidationError):
                Recognition(base_url=bad, allow_private_http=True, **args)
        c = Recognition(base_url=url, allow_private_http=True, **args)
        self.assertEqual(c.headers(), {})
        self.assertFalse(c.local)
        self.assertEqual(c.url("audio/transcriptions"), url + "/audio/transcriptions")
        keyed = Recognition(base_url=url, allow_private_http=True, api_key="test", **args)
        with self.assertRaises(ValueError):
            keyed.headers()

    async def start(self, *, short_turn=None, end_threshold=0.8, opening_pause_ms=704):
        self.detector = Detector()
        self.events = []
        self.metrics = MagicMock()
        self.audio = asyncio.Queue()
        self.final = asyncio.Event()
        self.partial = asyncio.Event()
        self.resume = asyncio.Event()

        def heard(event, text):
            self.events.append((event, text))
            if event in ("partial", "final", "resume"):
                getattr(self, event).set()

        cfg = Recognition(
            model="Qwen",
            base_url="http://localhost",
            wire="batch",
            silence_ms=128,
            end_threshold=end_threshold,
            opening_pause_ms=opening_pause_ms,
        )
        task = asyncio.create_task(
            recognize(None, cfg, self.audio, heard, self.detector, self.metrics, short_turn=short_turn)
        )

        async def close():
            task.cancel()
            await asyncio.gather(task, return_exceptions=True)

        self.addAsyncCleanup(close)
        # Arbitrary callback sizes must be reassembled without loss.
        raw = SILENT + TALKING * 3 + SILENT * 4
        for i in range(0, len(raw), 640):
            await self.audio.put(raw[i : i + 640])
        await asyncio.wait_for(self.detector.awaiting.wait(), 1)
        return task

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_short_turn_cannot_override_incomplete_score(self, transcribe):
        transcribe.return_value = "向左"
        hint = MagicMock(return_value=True)
        await self.start(short_turn=hint)
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.eot = 0.1
        self.detector.resumed.set()
        # Four quiet blocks came with the initial speech. Ten more reach
        # 448 ms, while the ordinary EOT and maximum silence are still unmet.
        await self.audio.put(SILENT * 10)
        await asyncio.sleep(0.02)
        self.assertFalse(self.final.is_set())
        await self.audio.put(SILENT * 30)
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual(self.events[-1], ("final", "向左"))
        self.assertGreater(self.detector.calls, 1)
        hint.assert_not_called()
        transcribe.assert_awaited_once()

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_resuming_before_short_pause_keeps_the_full_instruction(self, transcribe):
        transcribe.side_effect = ["left", "left side of the diagram"]
        await self.start(short_turn=lambda text: text == "left")
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.resumed.set()
        # A positive EOT vote still cannot commit the arrow after 13 blocks.
        await self.audio.put(SILENT * 9 + TALKING * 6 + SILENT * 23)
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertTrue(self.resume.is_set())
        self.assertEqual([s for k, s in self.events if k == "final"], ["left side of the diagram"])
        self.assertNotIn("short_turn_ready", [args[0] for args, _ in self.metrics.call_args_list])

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_uncertain_audio_cannot_use_a_short_turn_hint(self, transcribe):
        transcribe.side_effect = ["left", "left or right"]
        hint = MagicMock(return_value=True)
        await self.start(short_turn=hint)
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.eot = 0.2
        self.detector.resumed.set()
        await self.audio.put(SILENT * 12 + TALKING * 4)
        await asyncio.wait_for(self.resume.wait(), 1)
        self.detector.eot = 0.91
        await self.audio.put(SILENT * 23)
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual([s for k, s in self.events if k == "final"], ["left or right"])
        hint.assert_not_called()

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_resumption_invalidates_speculation(self, transcribe):
        transcribe.side_effect = ["first half", "the corrected instruction"]
        await self.start()
        await asyncio.wait_for(self.partial.wait(), 1)
        self.assertFalse(self.final.is_set())
        await self.audio.put(TALKING * 2 + SILENT * 4)
        await asyncio.wait_for(self.resume.wait(), 1)
        self.detector.resumed.set()
        await self.audio.put(SILENT * 18)  # Complete the 704 ms opening pause.
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual(
            [x for x in self.events if x[0] == "final"], [("final", "the corrected instruction")]
        )
        self.assertEqual(self.events.count(("start", "")), 1)
        self.assertEqual(self.detector.calls, 2)
        self.assertEqual(
            self.detector.segments,
            [
                SILENT + TALKING * 3 + SILENT * 4,
                SILENT + TALKING * 3 + SILENT * 4 + TALKING * 2 + SILENT * 4,
            ],
        )
        self.assertGreater(
            len(transcribe.await_args_list[1].args[2]), len(transcribe.await_args_list[0].args[2])
        )

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_short_opening_resume_after_positive_turn_vote(self, transcribe):
        transcribe.side_effect = ["Good morning", "Good morning, can you hear me?", "Larger"]
        await self.start()
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.resumed.set()
        await self.audio.put(SILENT * 14)
        await asyncio.sleep(0.02)
        self.assertFalse(self.final.is_set())
        await self.audio.put(TALKING * 35 + SILENT * 19)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events[-1], ("final", "Good morning, can you hear me?"))
        self.assertEqual(self.events.count(("start", "")), 1)
        self.final.clear()
        await self.audio.put(TALKING * 3 + SILENT * 5)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events[-1], ("final", "Larger"))
        self.assertEqual(self.detector.segments[-1], TALKING * 3 + SILENT * 4)

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_followup_resumes_mid_clause_after_positive_vote(self, transcribe):
        transcribe.side_effect = ["Hello", "Move this", "Move this and change the background"]
        await self.start()
        self.detector.resumed.set()
        await self.audio.put(SILENT * 18)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.final.clear()
        self.partial.clear()
        # The first clause lasts under a second. A fixed long-phrase cutoff
        # would have committed this partial request before speech resumed.
        await self.audio.put(TALKING * 13 + SILENT * 16)
        await asyncio.wait_for(self.partial.wait(), 0.4)
        await asyncio.sleep(0.02)
        self.assertFalse(self.final.is_set())
        await self.audio.put(TALKING * 20 + SILENT * 19)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events.count(("start", "")), 2)
        self.assertEqual(
            [s for kind, s in self.events if kind == "final"],
            ["Hello", "Move this and change the background"],
        )

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_short_opening_has_a_bounded_hold(self, transcribe):
        transcribe.return_value = "Hi"
        await self.start()
        self.detector.resumed.set()
        await self.audio.put(SILENT * 18)
        await asyncio.wait_for(self.final.wait(), 0.4)
        self.assertEqual(self.events[-1], ("final", "Hi"))

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_low_score_rechecks_using_the_actual_pause_audio(self, transcribe):
        transcribe.return_value = "finished"
        await self.start()
        self.detector.eot = 0.1
        self.detector.resumed.set()
        # At 128 ms, only the 608 ms retry can still affect the 704 ms floor.
        await self.audio.put(SILENT * 14)
        await asyncio.sleep(0.02)
        self.assertEqual(self.detector.calls, 1)
        self.detector.eot = 0.95
        await self.audio.put(SILENT * 4)
        await asyncio.wait_for(self.final.wait(), 0.4)
        first, second = self.detector.segments
        self.assertEqual(second, first + SILENT * 15)
        transcribe.assert_awaited_once()

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_resumption_can_revoke_a_fast_retry_after_the_pause_floor(self, transcribe):
        transcribe.side_effect = ["first", "complete"]
        await self.start(opening_pause_ms=0)
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.eot = 0.1
        self.detector.resumed.set()
        await self.audio.put(SILENT * 4)
        await asyncio.sleep(0.01)
        self.assertEqual(self.detector.calls, 1)
        self.detector.awaiting.clear()
        self.detector.eot = 0.95
        await self.audio.put(SILENT)
        await asyncio.wait_for(self.detector.awaiting.wait(), 1)
        await self.audio.put(SILENT + TALKING * 5 + SILENT * 4)
        await asyncio.wait_for(self.resume.wait(), 1)
        await asyncio.wait_for(self.final.wait(), 1)
        self.assertEqual([text for kind, text in self.events if kind == "final"], ["complete"])
        first, retry, resumed = self.detector.segments
        self.assertEqual(retry, first + SILENT * 5)
        self.assertEqual(resumed, retry + SILENT + TALKING * 5 + SILENT * 4)

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_doppioturn_respects_threshold_and_pause_without_validity_score(self, transcribe):
        transcribe.return_value = "left"
        hint = MagicMock(return_value=True)
        await self.start(short_turn=hint, end_threshold=0.9)
        await asyncio.wait_for(self.partial.wait(), 1)
        self.detector.eot = 0.9
        self.detector.resumed.set()
        await self.audio.put(SILENT * 10)
        await asyncio.sleep(0.02)
        self.assertFalse(self.final.is_set())
        await self.audio.put(SILENT * 8)
        await asyncio.wait_for(self.final.wait(), 0.4)
        hint.assert_not_called()
        self.assertEqual(self.detector.calls, 1)
        self.assertEqual(self.events[-1], ("final", "left"))

    @patch("doppio.batch.transcribe", new_callable=AsyncMock)
    async def test_malformed_turn_score_stops_recognition(self, transcribe):
        transcribe.return_value = "not ready"
        task = await self.start()
        self.detector.eot = float("nan")
        self.detector.resumed.set()
        with self.assertRaises(ExceptionGroup) as failure:
            await asyncio.wait_for(task, 1)
        self.assertIsInstance(failure.exception.exceptions[0].exceptions[0], Rejected)
        self.assertFalse(self.final.is_set())

    async def test_wav_payload(self):
        with wave.open(io.BytesIO(batch.wav(TALKING)), "rb") as f:
            self.assertEqual(f.getframerate(), 16000)
            self.assertEqual(f.readframes(f.getnframes()), TALKING)

        def response(rate):
            buffer = io.BytesIO()
            with wave.open(buffer, "wb") as file:
                file.setparams((1, 2, rate, 0, "NONE", "NONE"))
                file.writeframes(TALKING * 5)

            async def chunks(n):
                yield buffer.getvalue()

            client = MagicMock()
            resp = client.post.return_value.__aenter__.return_value
            resp.status = 200
            resp.content.iter_chunked = chunks
            return client

        client = response(24000)
        blocks = [b async for b in synthesize(client, tts_config(), "One. Two!")]
        self.assertEqual(b"".join(blocks), TALKING * 10)
        self.assertTrue(all(len(b) <= 3840 for b in blocks))
        self.assertEqual(
            [c.kwargs["json"]["input"] for c in client.post.call_args_list], ["One.", "Two!"]
        )
        self.assertFalse(client.post.call_args.kwargs["json"]["stream"])
        with self.assertRaises(Rejected):
            await batch.clip(response(16000), tts_config(), "Wrong rate", {})

    @patch("doppio.batch.clip", new_callable=AsyncMock)
    async def test_only_the_unplayed_phrase_can_be_requested_again(self, clip):
        clip.side_effect = [TALKING, batch.LocalAudioError(22, status=503), SILENT]
        blocks = [b async for b in synthesize(None, tts_config(), "One. Two.")]
        self.assertEqual(b"".join(blocks), TALKING + SILENT)
        self.assertEqual([c.args[2] for c in clip.await_args_list], ["One.", "Two.", "Two."])

    @patch("doppio.batch.clip", new_callable=AsyncMock)
    async def test_retry_stops_after_one_attempt_and_never_repeats_a_rejection(self, clip):
        for error, attempts in [
            (batch.LocalAudioError(22, status=401), 1),
            (batch.LocalAudioError(22, status=400), 1),
            (batch.LocalAudioError(56), 2),
            (batch._RetryableClip("Incomplete TTS audio"), 2),
            (Rejected("Wrong format"), 1),
        ]:
            clip.reset_mock()
            clip.side_effect = error
            with self.subTest(attempts=attempts), self.assertRaises(Rejected):
                await anext(synthesize(None, tts_config(), "One."))
            self.assertEqual(clip.await_count, attempts)

    async def test_cancel_stops_lookahead(self):
        started = asyncio.Event()
        stopped = asyncio.Event()

        async def clip(_, cfg, phrase, voice):
            if phrase == "One.":
                return TALKING * 6
            started.set()
            try:
                await asyncio.Event().wait()
            finally:
                stopped.set()

        with patch("doppio.batch.clip", clip):
            async with aclosing(synthesize(None, tts_config(), "One. Two. Three.")) as source:
                await anext(source)
                await asyncio.wait_for(started.wait(), 1)
            self.assertTrue(stopped.is_set())
