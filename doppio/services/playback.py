"""Paced PCM delivery. Closing this coroutine also closes phrase lookahead."""

import asyncio
import base64
import time
from collections.abc import Awaitable, Callable
from contextlib import aclosing

from ..core.ports import Emit, Metric, Voice
from ..domain.decisions import Rejected


async def play(
    voice: Voice,
    text: str,
    emit: Emit,
    metric: Metric,
    owns_output: Callable[[], bool],
    before_output: Callable[[], Awaitable[None]] | None = None,
    *,
    permit: asyncio.Event | None = None,
) -> None:
    started = playhead = time.monotonic()
    first = True
    async with aclosing(voice.synthesize(text)) as stream:
        async for pcm in stream:
            if not pcm or len(pcm) % 2:
                raise Rejected("Malformed PCM16 audio")
            if first:
                metric("tts_first_ms", (time.monotonic() - started) * 1000)
                first = False
            for offset in range(0, len(pcm), 3840):
                block = pcm[offset : offset + 3840]
                delay = playhead - time.monotonic() - 0.4
                if delay > 0:
                    await asyncio.sleep(delay)
                if permit and not permit.is_set():
                    frozen = time.monotonic()
                    await permit.wait()
                    playhead += time.monotonic() - frozen
                if before_output:
                    await before_output()
                if not owns_output():
                    return
                emit("pcm", pcm=base64.b64encode(block).decode())
                playhead = max(playhead, time.monotonic()) + len(block) / 48000
    if first:
        raise Rejected("No audio received")
    if before_output:
        await before_output()
    if owns_output():
        # Device buffers may outlive the producer. Consumers need both this
        # boundary and their own playback completion callback to detect silence.
        emit("pcm_end")
