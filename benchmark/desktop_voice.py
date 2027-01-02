"""Audio input and sensor coordination for isolated controller checks."""

import asyncio
import base64
import time
from contextlib import asynccontextmanager, suppress

from doppio.config import load
from doppio.models import Models
from doppio.speech import synthesize

from .audio import RATE, resample
from .interrupt_work import focused_field


async def spoken_clips(prompts, *, language="Chinese"):
    async with Models(load()) as models:
        cfg = models.config.tts.model_copy(update={"language": language})
        clips = []
        for text in prompts:
            chunks = [p async for p in synthesize(models.pool["tts"], cfg, text)]
            clips.append(await asyncio.to_thread(resample, b"".join(chunks), RATE, 16000))
        return clips


@asynccontextmanager
async def sensors(client, *, publish=None):
    raw = bytearray()
    sample = focused_field() if publish is None else None

    async def feed():
        start = time.monotonic()
        tick = 0
        while True:
            if tick % 5 == 0 and client.seq == client.frame_received:
                if publish is None:
                    await client.frame(sample)
                else:
                    await publish()
            chunk = bytes(raw[:640]).ljust(640, b"\0")
            del raw[:640]
            await client.send("audio", pcm=base64.b64encode(chunk).decode())
            tick += 1
            await asyncio.sleep(max(0, start + 0.02 * tick - time.monotonic()))

    task = asyncio.create_task(feed())
    try:
        await asyncio.sleep(0.35)
        yield raw
    finally:
        task.cancel()
        with suppress(asyncio.CancelledError):
            await task
