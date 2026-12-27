"""Qwen3 streaming APIs and shared PCM transport. 16 kHz mono PCM16 in, 24 kHz mono PCM16 out."""

import asyncio
import base64
import contextlib
import math
import struct
import uuid
from collections import deque

from ..domain.decisions import Rejected
from .http import checked


def energy(audio: bytes) -> float:
    return (
        math.sqrt(sum(v * v for (v,) in struct.iter_unpack("<h", audio)) / max(1, len(audio) // 2))
        / 32768
    )


async def send(ws, kind, **data):
    await ws.send_json({"event_id": uuid.uuid4().hex, "type": kind, **data})


async def packet(ws):
    msg = await ws.receive_json()
    if msg["type"] in ("error", "conversation.item.input_audio_transcription.failed"):
        raise Rejected("Qwen realtime service error")
    return msg


@contextlib.asynccontextmanager
async def socket(http, cfg, session):
    # Disable redirects, including on WebSocket upgrades, in the session middleware.
    dash = cfg.wire == "dashscope"
    async with http.ws_connect(
        cfg.url("realtime"),
        headers=cfg.headers(),
        params={"model": cfg.model} if dash else {},
        heartbeat=20,
    ) as ws:
        async with asyncio.timeout(8):
            if (await packet(ws))["type"] != "session.created":
                raise Rejected("Missing session.created")
            if dash:
                await send(ws, "session.update", session=session)
                if (await packet(ws))["type"] != "session.updated":
                    raise Rejected("Missing session.updated")
            else:
                await ws.send_json({"type": "session.update", "model": cfg.model})
        yield ws


async def dashscope_speech(http, cfg, text):
    async with asyncio.timeout(45):
        session = {
            "voice": cfg.voice,
            "mode": "commit",
            "language_type": "Auto" if cfg.language == "auto" else cfg.language,
            "response_format": "pcm",
            "sample_rate": 24000,
        }
        async with socket(http, cfg, session) as ws:
            await send(ws, "input_text_buffer.append", text=text)
            await send(ws, "input_text_buffer.commit")
            while True:
                msg = await packet(ws)
                if msg["type"] == "response.audio.delta":
                    yield base64.b64decode(msg["delta"], validate=True)
                elif msg["type"] == "response.audio.done":
                    return


async def stream_pcm(http, cfg, path, body, *, params=None):
    async with (
        asyncio.timeout(45),
        http.post(
            cfg.url(path), headers=cfg.headers(), json=body, params=params, allow_redirects=False
        ) as resp,
    ):
        checked(resp)
        if resp.content_type not in (
            "application/octet-stream",
            "audio/pcm",
            "audio/raw",
            "audio/L16",
            "audio/l16",
        ):
            raise Rejected("Expected raw PCM")
        carry = b""
        async for chunk in resp.content.iter_chunked(3840):
            pcm = carry + chunk
            n = len(pcm) & ~1
            carry = pcm[n:]
            if n:
                yield pcm[:n]
        if carry:
            raise Rejected("Truncated PCM")


def synthesize(http, cfg, text):
    if cfg.wire == "dashscope":
        return dashscope_speech(http, cfg, text)
    body = {
        "model": cfg.model,
        "voice": cfg.voice,
        "input": text,
        "stream": True,
        "stream_format": "audio",
        "response_format": "pcm",
    }
    if cfg.wire == "sglang" and cfg.language != "auto":
        body["language"] = cfg.language
    return stream_pcm(http, cfg, "audio/speech", body)


def asr_session(cfg):
    return {
        "input_audio_format": "pcm",
        "sample_rate": 16000,
        "input_audio_transcription": {} if cfg.language == "auto" else {"language": cfg.language},
        "turn_detection": {
            "type": "server_vad",
            "threshold": 0.0,
            # A local batch pause can be shorter than the DashScope VAD minimum.
            "silence_duration_ms": max(200, cfg.silence_ms),
        },
    }


async def utterance_chunks(cfg, queue, emit):
    """Gate manual-commit streams locally, retaining the onset and bounding each utterance."""
    pre = deque()
    buffered = silence = total = 0
    while True:
        raw = await queue.get()
        loud = energy(raw) >= cfg.rms
        first = total == 0
        if first:
            pre.append(raw)
            buffered += len(raw)
            while len(pre) > 1 and buffered - len(pre[0]) >= 4800:
                buffered -= len(pre.popleft())
            if not loud:
                continue
            emit("start", "")
            raw = b"".join(pre)
            pre.clear()
            buffered = 0
        silence = 0 if loud else silence + len(raw)
        total += len(raw)
        final = silence >= cfg.silence_ms * 32 or total >= 32000 * 25
        yield raw, first, final
        if final:
            silence = total = 0


async def recognize(http, cfg, queue, emit):
    """Keep sending while decoding. Endpoint vLLM utterances locally, use native VAD on DashScope."""
    dash = cfg.wire == "dashscope"
    async with socket(http, cfg, asr_session(cfg)) as ws:
        emit("ready", "")
        done = asyncio.Event()

        async def upload():
            if dash:
                while True:
                    raw = await queue.get()
                    await send(ws, "input_audio_buffer.append", audio=base64.b64encode(raw).decode())
            async for raw, first, final in utterance_chunks(cfg, queue, emit):
                if first:
                    done.clear()
                    await ws.send_json({"type": "input_audio_buffer.commit", "final": False})
                await ws.send_json(
                    {"type": "input_audio_buffer.append", "audio": base64.b64encode(raw).decode()}
                )
                if final:
                    await ws.send_json({"type": "input_audio_buffer.commit", "final": True})
                    async with asyncio.timeout(6):
                        await done.wait()

        async def download():
            partial = ""
            seen = deque(maxlen=128)
            while True:
                msg = await packet(ws)
                match msg["type"]:
                    case "input_audio_buffer.speech_started":
                        emit("start", "")
                    case "conversation.item.input_audio_transcription.text":
                        emit("partial", msg["text"] + msg.get("stash", ""))
                    case "transcription.delta":
                        partial += msg["delta"]
                        emit("partial", partial)
                    case "conversation.item.input_audio_transcription.completed" | "transcription.done":
                        identity = msg.get("item_id") or msg.get("event_id")
                        if identity and identity in seen:
                            continue
                        seen.append(identity)
                        emit("final", msg.get("transcript", msg.get("text", "")).strip())
                        partial = ""
                        done.set()

        async with asyncio.TaskGroup() as group:
            group.create_task(upload())
            group.create_task(download())
