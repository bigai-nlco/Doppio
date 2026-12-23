"""ElevenLabs Scribe Realtime and streamed 24 kHz speech."""

import asyncio
import base64
from contextlib import aclosing, asynccontextmanager

from ..domain.decisions import Rejected
from .realtime import stream_pcm, utterance_chunks


def synthesize(http, cfg, text):
    # The voice ID is a validated path segment. Never apply Qwen speaker/reference selection.
    return stream_pcm(
        http,
        cfg,
        f"text-to-speech/{cfg.voice}/stream",
        {"model_id": cfg.model, "text": text},
        params={"output_format": "pcm_24000"},
    )


@asynccontextmanager
async def socket(http, cfg):
    params = {"model_id": cfg.model, "audio_format": "pcm_16000", "commit_strategy": "manual"}
    if cfg.language != "auto":
        params["language_code"] = cfg.language
    async with (
        asyncio.timeout(8) as startup,
        http.ws_connect(
            cfg.url("speech-to-text/realtime"),
            headers=cfg.headers(),
            params=params,
            heartbeat=20,
            max_msg_size=65536,
        ) as ws,
    ):
        message = await ws.receive_json()
        if not isinstance(message, dict) or message.get("message_type") != "session_started":
            raise Rejected("ElevenLabs recognition session failed")
        startup.reschedule(None)
        yield ws


async def _transcribe(ws, first, chunks, emit):
    committing = False

    async def download():
        while True:
            message = await ws.receive_json()
            kind = message.get("message_type") if isinstance(message, dict) else None
            if kind == "warning":
                continue
            if kind not in ("partial_transcript", "committed_transcript"):
                raise Rejected("ElevenLabs recognition service error")
            text = message.get("text")
            if not isinstance(text, str) or len(text) > 5000:
                raise Rejected("Invalid ElevenLabs transcript")
            if kind == "partial_transcript":
                emit("partial", text)
            elif committing:
                return text.strip()
            else:
                raise Rejected("Unexpected ElevenLabs commit")

    async with asyncio.TaskGroup() as group:
        transcript = group.create_task(download())
        raw, _, final = first
        pending = bytearray()
        while True:
            pending.extend(raw)
            if len(pending) >= 3200 or final:  # 100 ms at 16 kHz, or the last samples
                committing = final
                await ws.send_json(
                    {
                        "message_type": "input_audio_chunk",
                        "audio_base_64": base64.b64encode(pending).decode(),
                        "sample_rate": 16000,
                        "commit": final,
                    }
                )
                pending.clear()
            if final:
                break
            raw, _, final = await anext(chunks)
        async with asyncio.timeout(6):
            return await transcript


async def recognize(http, cfg, queue, emit):
    # Scribe expires idle streams. Open at local onset, keeping pre-roll and one commit per socket.
    cfg.headers()
    emit("ready", "")
    async with aclosing(utterance_chunks(cfg, queue, emit)) as chunks:
        while True:
            first = await anext(chunks)
            async with asyncio.timeout(35), socket(http, cfg) as ws:
                text = await _transcribe(ws, first, chunks, emit)
                emit("final", text)
