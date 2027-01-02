"""Read microphone frames while non-streaming ASR and acoustic turn scoring run concurrently."""

import asyncio
import math
import time
from collections import deque
from collections.abc import Awaitable, Callable

from ..config import Recognition
from ..core.ports import Metric, Transcript, TurnDetector
from ..domain.decisions import AudioStalled, Rejected

BLOCK = 1024  # 512 mono samples at 16 kHz
MAX_UTTERANCE = 32_000 * 25
AUDIO_GAP_TIMEOUT_S = 2.0
FRAME_MS = 32
RECHECK_FRAMES = 5  # 160 ms keeps the 40 ms encoder strides aligned.
RESUME_FRAMES = 2


def next_probe(last: int, floor_ms: int, limit: int) -> int:
    """Skip redundant retries, but always score by the last required quiet frame."""
    latest = floor_ms // FRAME_MS - RESUME_FRAMES
    intervals = max(1, (latest - last) // RECHECK_FRAMES)
    return min(last + intervals * RECHECK_FRAMES, limit)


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

    async def hold_until(quiet_frames: int):
        # Only received quiet samples count. Resumption and stalled input
        # cancel the candidate through the same revision fence.
        while silence < quiet_frames:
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
        # Speech duration stays fixed until resumption cancels this candidate.
        frames = len(segment) // BLOCK - silence
        duration_ms = (frames - pre_roll) * FRAME_MS
        if opening and frames * FRAME_MS <= 1400:
            floor = cfg.opening_pause_ms
        else:
            floor = min(cfg.clause_pause_ms, duration_ms * 3 // 2)
        floor = min(floor, cfg.max_silence_ms)
        limit = math.ceil(cfg.max_silence_ms / FRAME_MS)
        # ASR can start as soon as we have a plausible boundary. A transcript is
        # speculative until the current silence is confirmed.
        async with asyncio.TaskGroup() as jobs:
            transcript = jobs.create_task(provisional(ticket))
            due = 0
            while True:
                if revision != ticket:
                    return
                if silence < due:
                    advanced.clear()
                    await advanced.wait()
                    continue
                last = silence
                started = time.monotonic()
                vote = await detector.predict(segment)
                if ticket != revision:
                    return
                metric("turn_inference_ms", (time.monotonic() - started) * 1000)
                end = probability(vote.get("eot"))
                if due:
                    # Give resumed speech two frames to revoke a fast retry,
                    # without requiring audio beyond the silence limit.
                    await hold_until(min(last + RESUME_FRAMES, limit))
                if end >= cfg.end_threshold or silence >= limit:
                    break
                due = next_probe(last, floor, limit)
            text = await transcript
        if text and ticket == revision:
            await hold_until(math.ceil(floor / FRAME_MS))
        if ticket == revision:
            candidate = None
            metric("speech_voiced_ms", duration_ms)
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
                if silence * FRAME_MS >= cfg.silence_ms and not candidate:
                    revision += 1
                    # Notify the client as soon as a candidate exists. The transcript
                    # and endpoint vote are deliberately not on the feedback clock.
                    emit("boundary", str(silence * FRAME_MS))
                    candidate = jobs.create_task(decide(revision, last_voice))
