"""Live boundaries and speculative, interruptible adapters for non-streaming speech servers."""

import asyncio
import base64
import io
import json
import math
import re
import struct
import wave
from pathlib import Path

import aiohttp

from .domain.decisions import LocalAudioError, Rejected
from .inference import measured
from .providers import local_audio
from .providers.http import checked, read_json
from .services import segments

BLOCK = segments.BLOCK


def wav(raw: bytes):
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as f:
        f.setparams((1, 2, 16000, 0, "NONE", "NONE"))
        f.writeframes(raw)
    return buffer.getvalue()


@measured("asr", "transcribe")
async def transcribe(http, cfg, raw):
    if cfg.transport == "system":
        data = json.loads(await local_audio.post(cfg, "transcriptions", wav(raw)))
    else:
        form = aiohttp.FormData()
        form.add_field("model", cfg.model)
        form.add_field("file", wav(raw), filename="speech.wav", content_type="audio/wav")
        form.add_field("response_format", "json")
        if cfg.language != "auto":
            form.add_field("language", cfg.language)
        async with (
            asyncio.timeout(12),
            http.post(
                cfg.url("audio/transcriptions"), data=form, headers=cfg.headers(), allow_redirects=False
            ) as resp,
        ):
            checked(resp)
            data = await read_json(resp, limit=65536)
    text = data.get("text")
    if not isinstance(text, str) or len(text) > 5000:
        raise Rejected("ASR returned an invalid transcript")
    return text.strip()


async def listen(http, cfg, queue, emit, detector, metric=lambda name, ms: None, *, short_turn=None):
    # Keep the public keyword for existing callers. DoppioTurn has no independent
    # validity score, so a short-turn hint cannot bypass the ordinary pause policy.
    await segments.listen(
        cfg,
        queue,
        emit,
        detector,
        lambda raw: transcribe(http, cfg, raw),
        metric,
    )


def reference(cfg):
    if not cfg.reference_wav:
        return {}
    path = Path(cfg.reference_wav).expanduser()
    if not path.is_file() or not 44 < path.stat().st_size < 4_000_000:
        raise Rejected("Missing or oversized TTS reference WAV")
    data = path.read_bytes()
    with wave.open(io.BytesIO(data), "rb") as f:
        if f.getnchannels() != 1 or f.getsampwidth() != 2 or f.getnframes() > f.getframerate() * 20:
            raise Rejected("Expected a short mono PCM16 reference")
    payload = {"ref_audio": "data:audio/wav;base64," + base64.b64encode(data).decode()}
    if cfg.reference_text.strip():
        payload["ref_text"] = cfg.reference_text.strip()
    return payload


def phrases(text):
    """Give the model contiguous clauses. Avoid cutting ordinary sentences in half."""
    text = text.strip()
    size = 110
    while text:
        # CJK speech covers more audio per character than space-delimited text.
        limit = size // 3 if re.search(r"[\u3040-\u9fff\uac00-\ud7a3]", text[:size]) else size
        end = min(limit, len(text))
        sentence = re.search(r"[。！？；]|[.!?;](?=\s|$)", text)
        # For the first batch only, start a long reply at a natural clause
        # boundary. Keep short sentences and unbroken words intact.
        clause = None
        if size == 110 and len(text) > limit * 3 // 4:
            clause = next(
                (
                    m.end()
                    for m in re.finditer(r"[，、：]|[,:](?=\s)|\s[–—]\s", text[:end])
                    if limit // 4 <= m.end() <= limit * 2 // 3
                ),
                None,
            )
        if clause and (not sentence or sentence.end() > limit * 3 // 4):
            end = clause
        elif sentence and sentence.end() <= end:
            end = sentence.end()
        elif end < len(text):
            pauses = [m.end() for m in re.finditer(r"[，、：]|[,：:](?=\s)|\s[–—]\s", text[:end])]
            if pauses and pauses[-1] >= limit // 4:
                end = pauses[-1]
            elif (space := text.rfind(" ", limit // 2, end)) > 0:
                end = space
        yield text[:end].strip()
        text = text[end:].lstrip()
        size = 160


def trim_leading_quiet(pcm: bytes) -> bytes:
    """Bound model-added delay without cutting into breaths or low-level speech.

    Inspect at most 800 ms of 24 kHz mono PCM, in 10 ms windows. Keep 70 ms
    before the first window above -63 dBFS. Unknown/quiet signals pass unchanged.
    """
    width = 240
    samples = memoryview(pcm).cast("h")
    for start in range(0, min(len(samples), 80 * width) - width + 1, width):
        power = sum(x * x for x in samples[start : start + width])
        if power >= width * 24 * 24:
            return pcm[2 * max(0, start - 7 * width) :]
    return pcm


def soften_edges(pcm: bytes) -> bytes:
    """Taper only the outer 4ms of independent phrases, never each transport packet."""
    width = min(96, len(pcm) // 4)
    if width < 2:
        return pcm
    result = bytearray(pcm)
    for i in range(width):
        gain = (1 - math.cos(math.pi * i / (width - 1))) / 2
        for offset in (i * 2, len(pcm) - 2 - i * 2):
            sample = struct.unpack_from("<h", pcm, offset)[0]
            struct.pack_into("<h", result, offset, round(sample * gain))
    return bytes(result)


def speech_request(cfg, phrase, voice):
    body = {
        "model": cfg.model,
        "input": phrase,
        "response_format": "wav",
        "stream": False,
        **(voice or {"voice": cfg.voice}),
    }
    if cfg.language != "auto":
        body["language"] = cfg.language
    if cfg.seed is not None:
        body["seed"] = cfg.seed
    return body


class _RetryableClip(Rejected):
    """A complete speech packet never reached the playback queue."""


@measured("tts", "phrase")
async def clip(http, cfg, phrase, voice):
    body = speech_request(cfg, phrase, voice)
    if cfg.transport == "system":
        return decode_wav(await local_audio.post(cfg, "speech", json.dumps(body).encode()))
    async with (
        asyncio.timeout(35),
        http.post(
            cfg.url("audio/speech"), headers=cfg.headers(), json=body, allow_redirects=False
        ) as resp,
    ):
        if resp.status in (502, 503, 504):
            raise _RetryableClip("Speech service temporarily unavailable")
        checked(resp)
        data = bytearray()
        async for part in resp.content.iter_chunked(16384):
            data.extend(part)
            if len(data) > 2_880_000:
                raise Rejected("TTS audio exceeded one minute")
    return decode_wav(data)


def decode_wav(data: bytes | bytearray) -> bytes:
    if len(data) > 2_880_000:
        raise Rejected("TTS audio exceeded one minute")
    with wave.open(io.BytesIO(data), "rb") as f:
        if (f.getnchannels(), f.getframerate(), f.getsampwidth()) != (1, 24000, 2):
            raise Rejected("Expected a 24 kHz mono PCM16 WAV")
        pcm = f.readframes(f.getnframes())
        if not pcm or len(pcm) != f.getnframes() * 2:
            raise _RetryableClip("Incomplete TTS audio")
    return pcm


def voice_for_reply(cfg, text):
    """Select a single speaker from the actual reply, before splitting it into phrases."""
    if cfg.language == "Chinese" or (
        cfg.language == "auto"
        and re.search(r"[\u3400-\u9fff]", text)
        and not re.search(r"[\u3040-\u30ff\uac00-\ud7af]", text)
    ):
        if cfg.wire == "batch" and cfg.mandarin_reference is not None:
            return cfg.model_copy(update={**cfg.mandarin_reference.model_dump(), "language": "Chinese"})
        if cfg.mandarin_voice and (cfg.wire != "batch" or not cfg.reference_wav):
            return cfg.model_copy(update={"voice": cfg.mandarin_voice, "language": "Chinese"})
    return cfg


async def _buffer_phrase(http, cfg, phrase, voice):
    """Retry only an unplayed batch phrase, once, within the existing deadline."""
    async with asyncio.timeout(35):
        try:
            return await clip(http, cfg, phrase, voice)
        except LocalAudioError as error:
            # System transport may have a partial transfer or a reset with
            # no HTTP body. Never repeat an authentication or validation failure.
            if error.status not in (502, 503, 504) and not (
                error.status in (0, 200) and error.code in (18, 52, 55, 56)
            ):
                raise
        except (_RetryableClip, aiohttp.ServerDisconnectedError, aiohttp.ClientPayloadError):
            pass
        await asyncio.sleep(0.08)
        return await clip(http, cfg, phrase, voice)


async def speak(http, cfg, text):
    cfg = voice_for_reply(cfg, text)
    chunks = iter(phrases(text))
    voice = await asyncio.to_thread(reference, cfg)
    pending = None
    first = next(chunks, None)
    if not first:
        return
    try:
        pending = asyncio.create_task(_buffer_phrase(http, cfg, first, voice))
        while pending:
            pcm = await pending
            following = next(chunks, None)
            pending = (
                asyncio.create_task(_buffer_phrase(http, cfg, following, voice)) if following else None
            )
            if voice:
                pcm = soften_edges(trim_leading_quiet(pcm))
            # Keep one phrase ahead and yield small cancellable units to the native player.
            for i in range(0, len(pcm), 3840):
                yield pcm[i : i + 3840]
    finally:
        if pending:
            pending.cancel()
            await asyncio.gather(pending, return_exceptions=True)
