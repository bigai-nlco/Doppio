"""Qwen3-ASR on SGLang-Omni. Server VAD owns segmentation on this socket."""

import asyncio
import base64
import time
from contextlib import aclosing, asynccontextmanager

from ..config import Recognition, Synthesis
from ..core.ports import Metric, Transcript
from ..domain.decisions import Rejected
from .realtime import packet, synthesize


async def speak(http, cfg: Synthesis, phrases):
    """Stream the first clause promptly even when the host buffers a whole request."""
    blocks = asyncio.Queue(maxsize=6)

    async def produce():
        for phrase in phrases:
            received = False
            async with aclosing(synthesize(http, cfg, phrase)) as stream:
                async for block in stream:
                    received = True
                    await blocks.put(block)
            if not received:
                raise Rejected("No speech returned for phrase")
        await blocks.put(None)

    # A TaskGroup spanning yield would cancel the caller on an upstream error.
    # Forward failures at the read boundary and always close outstanding I/O on barge-in.
    async def buffer():
        try:
            await produce()
        except Exception as exc:
            await blocks.put(exc)

    task = asyncio.create_task(buffer())
    try:
        while (item := await blocks.get()) is not None:
            if isinstance(item, Exception):
                raise item
            yield item
    finally:
        task.cancel()
        await asyncio.gather(task, return_exceptions=True)


@asynccontextmanager
async def socket(http, cfg: Recognition):
    # No session.created greeting. Model selection belongs to the serving process.
    session = {
        "decode_interval_ms": cfg.decode_interval_ms,
        "turn_detection": {
            "type": "server_vad",
            "threshold": cfg.vad_threshold,
            "prefix_padding_ms": 300,
            "silence_duration_ms": cfg.silence_ms,
        },
    }
    if cfg.language != "auto":
        session["language"] = cfg.language
    async with http.ws_connect(
        cfg.url("realtime"),
        params={"intent": "transcription"},
        headers=cfg.headers(),
        heartbeat=20,
        max_msg_size=65536,
    ) as ws:
        async with asyncio.timeout(10):
            await ws.send_json({"type": "session.update", "session": session})
            ack = await packet(ws)
            detection = ack.get("session", {}).get("turn_detection")
            if (
                ack["type"] != "session.updated"
                or not isinstance(detection, dict)
                or detection.get("type") != "server_vad"
            ):
                raise Rejected("SGLang-Omni did not enable speech detection")
        yield ws


async def recognize(http, cfg: Recognition, queue, emit: Transcript, metric: Metric) -> None:
    connect = time.monotonic()
    async with socket(http, cfg) as ws:
        metric("asr_ready_ms", (time.monotonic() - connect) * 1000)
        emit("ready", "")

        async def upload():
            while True:
                pcm = await queue.get()
                async with asyncio.timeout(6):
                    await ws.send_json(
                        {
                            "type": "input_audio_buffer.append",
                            "audio": base64.b64encode(pcm).decode("ascii"),
                        }
                    )

        async def download():
            loop = asyncio.get_running_loop()
            started = stopped = None
            first_partial = True
            segment = None
            last_final = -1
            while True:
                # Idle sessions may be silent indefinitely. Bound an active utterance
                # and never dispatch a prefix split off by the server's 30 s limit.
                deadline = None
                if stopped is not None:
                    deadline = stopped + 6
                elif started is not None:
                    deadline = started + 26 + cfg.silence_ms / 1000
                async with asyncio.timeout_at(deadline):
                    msg = await packet(ws)
                now = loop.time()
                match msg["type"]:
                    case "input_audio_buffer.speech_started" if started is None:
                        started = now
                        emit("start", "")
                    case "input_audio_buffer.speech_stopped" if started is not None and stopped is None:
                        stopped = now
                    case "transcription.segment":
                        index = msg.get("segment_id")
                        text = msg.get("text")
                        final = msg.get("is_final")
                        if type(index) is not int or index < 0:
                            raise Rejected("Invalid transcription segment ID")
                        if index <= last_final:
                            continue
                        if (
                            started is None
                            or segment not in (None, index)
                            or type(final) is not bool
                            or not isinstance(text, str)
                            or len(text) > 5000
                        ):
                            raise Rejected("Invalid transcription segment")
                        segment = index
                        if final:
                            if stopped is None:
                                raise Rejected("Transcription ended before speech stopped")
                            metric("asr_finalize_ms", (now - stopped) * 1000)
                            emit("final", text.strip())
                            last_final = index
                            started = stopped = segment = None
                            first_partial = True
                        else:
                            # Each revision replaces the entire hypothesis, including
                            # rollbacks. Only an immutable final can commit a request.
                            if first_partial and text.strip():
                                metric("asr_first_partial_ms", (now - started) * 1000)
                                first_partial = False
                            emit("partial", text)
                    case _:
                        raise Rejected("Unexpected SGLang-Omni transcription event")

        async with asyncio.TaskGroup() as group:
            group.create_task(upload())
            group.create_task(download())
