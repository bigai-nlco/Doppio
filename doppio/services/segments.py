"""Read microphone frames while non-streaming ASR and acoustic turn scoring run concurrently."""

import asyncio
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable

from ..config import Recognition
from ..core.ports import Metric, ShortTurn, Transcript, TurnDetector
from ..domain.decisions import AudioStalled, Rejected

BLOCK = 1024  # 512 mono samples at 16 kHz
MAX_UTTERANCE = 32_000 * 25
SHORT_TURN_MS = 448
AUDIO_GAP_TIMEOUT_S = 2.0


def probability(value):
    if type(value) not in (int, float) or not math.isfinite(value) or not 0 <= value <= 1:
        raise Rejected("Invalid detector probability")
    return value


async def listen(
    cfg: Recognition,
    queue: asyncio.Queue[bytes],
    emit: Transcript,
    detector: TurnDetector,
    transcribe: Callable[[bytes], Awaitable[str]],
    metric: Metric,
    *,
    short_turn: ShortTurn | None = None,
) -> None:
    """Read every 32 ms frame while ASR and turn prediction run concurrently."""
    await detector.open()
    await detector.ask("reset")
    emit("ready", "")
    pre = deque(maxlen=8)
    tail = bytearray()
    segment = bytearray()
    silence = voiced = 0
    pre_roll = 0
    revision = 0
    advanced = asyncio.Event()
    last_voice = time.monotonic()
    candidate = None
    opening = True

    def ready_early(text: str, invalid: float) -> bool:
        # A terse input such as an arrow can look like an unfinished sentence.
        # Keep the ordinary pause for open-ended commands and uncertain audio.
        return (
            short_turn is not None
            and silence * 32 >= SHORT_TURN_MS
            and (len(segment) // BLOCK - silence - pre_roll) * 32 <= 1100
            and invalid < 0.2
            and bool(text)
            and short_turn(text)
        )

    async def hold_pause(minimum_ms: int, text: str, invalid: float):
        # Only received quiet samples can satisfy the pause. The input loop
        # cancels this candidate on resumed speech or a gap in delivery.
        floor = min(minimum_ms, cfg.max_silence_ms)
        while silence * 32 < floor and not ready_early(text, invalid):
            advanced.clear()
            await advanced.wait()

    async def provisional(ticket):
        started = time.monotonic()
        text = await transcribe(bytes(segment))
        metric("asr_http_ms", (time.monotonic() - started) * 1000)
        if revision == ticket and text:
            emit("partial", text)
        return text

    async def decide(ticket, boundary):
        nonlocal voiced, silence, candidate, opening
        # ASR can start as soon as we have a plausible boundary. A transcript is
        # speculative until the current silence is confirmed by VoxTurn.
        async with asyncio.TaskGroup() as jobs:
            transcript = jobs.create_task(provisional(ticket))
            last = -1
            invalid = 1.0
            while True:
                if revision != ticket:
                    return
                if transcript.done() and ready_early(transcript.result(), invalid):
                    break
                if silence < last + 5 and last >= 0:
                    advanced.clear()
                    await advanced.wait()
                    continue
                last = silence
                started = time.monotonic()
                vote = await detector.ask("vox", bytes(segment[-8 * 32000 :]))
                if ticket != revision:
                    return
                metric("turn_inference_ms", (time.monotonic() - started) * 1000)
                invalid = probability(vote["invalid"])
                end = probability(vote["eot"])
                if invalid >= 0.7 or end >= cfg.end_threshold or silence * 32 >= cfg.max_silence_ms:
                    break
            if invalid >= 0.7:
                metric("speech_invalid", 1)
                transcript.cancel()
                text = ""
            else:
                text = await transcript
        if text and ticket == revision:
            # Count from the first positive frame, excluding trailing quiet
            # and variable pre-roll. A short cancellation or correction can
            # be just the first clause of the user's replacement instruction.
            frames = len(segment) // BLOCK - silence
            if opening and frames * 32 <= 1400:
                await hold_pause(cfg.opening_pause_ms, text, invalid)
            else:
                duration_ms = (frames - pre_roll) * 32
                await hold_pause(min(cfg.clause_pause_ms, duration_ms * 3 // 2), text, invalid)
        if ticket == revision:
            if text and ready_early(text, invalid):
                metric("short_turn_ready", 1)
            candidate = None
            metric("speech_voiced_ms", max(0, len(segment) // BLOCK - pre_roll - silence) * 32)
            if text:
                opening = False
            segment.clear()
            voiced = silence = 0
            metric("turn_commit_ms", (time.monotonic() - boundary) * 1000)
            emit("final", text)

    async with asyncio.TaskGroup() as jobs:
        while True:
            # Bound only the wait for the next PCM block during an utterance.
            # Silent samples count as progress, independent of the VAD score.
            try:
                async with asyncio.timeout(AUDIO_GAP_TIMEOUT_S if segment else None):
                    while len(tail) < BLOCK:
                        tail.extend(await queue.get())
            except TimeoutError:
                if not segment:
                    # The pending decision completed while we waited for input.
                    continue
                revision += 1  # Fence late ASR results before the group cancels the candidate.
                raise AudioStalled(
                    "Microphone audio stopped. Check your input device and click the microphone to reconnect."
                ) from None
            while len(tail) >= BLOCK:
                raw = bytes(tail[:BLOCK])
                del tail[:BLOCK]
                value = probability((await detector.ask("vad", raw))["vad"])
                if not segment:
                    pre.append(raw)
                    voiced = voiced + 1 if value >= cfg.vad_threshold else 0
                    # Reject isolated 32/64 ms impulses. The buffered frames are
                    # still included, so this doesn't trim the beginning of a word.
                    if voiced < 3:
                        continue
                    pre_roll = len(pre) - voiced
                    segment.extend(b"".join(pre))
                    pre.clear()
                    last_voice = time.monotonic()
                    emit("start", "")
                    continue
                segment.extend(raw)
                if len(segment) > MAX_UTTERANCE:
                    raise Rejected("Continuous speech exceeded 25 seconds. Pause between instructions.")
                if value >= max(0.05, cfg.vad_threshold - 0.15):
                    last_voice = time.monotonic()
                    silence = 0
                    if candidate:
                        revision += 1
                        candidate.cancel()
                        candidate = None
                        emit("resume", "")
                    continue
                silence += 1
                advanced.set()
                if silence * 32 >= cfg.silence_ms and not candidate:
                    revision += 1
                    candidate = jobs.create_task(decide(revision, last_voice))
