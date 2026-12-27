"""Independent recognition and synthesis adapters for the configured APIs."""

import asyncio
from collections.abc import AsyncGenerator
from dataclasses import dataclass

from . import batch
from .config import Recognition, Synthesis
from .core.ports import Metric, ShortTurn, Transcript, TurnDetector
from .providers import elevenlabs, realtime, sglang
from .providers.gateway import Models
from .providers.realtime import asr_session, socket

__all__ = ["ConfiguredVoice", "QwenVoice", "asr_session", "socket", "recognize", "synthesize"]


def synthesize(http, cfg: Synthesis, text: str) -> AsyncGenerator[bytes, None]:
    if cfg.wire == "batch":
        return batch.speak(http, cfg, text)
    if cfg.wire == "elevenlabs":
        return elevenlabs.synthesize(http, cfg, text)
    speaker = batch.voice_for_reply(cfg, text)
    if cfg.wire == "sglang":
        return sglang.speak(http, speaker, batch.phrases(text))
    return realtime.synthesize(http, speaker, text)


async def recognize(
    http,
    cfg: Recognition,
    queue: asyncio.Queue[bytes],
    emit: Transcript,
    detector: TurnDetector | None = None,
    metric: Metric = lambda name, ms: None,
    *,
    short_turn: ShortTurn | None = None,
) -> None:
    if cfg.wire == "batch":
        if detector is None:
            raise ValueError("Batch recognition requires the local speech detector")
        await batch.listen(http, cfg, queue, emit, detector, metric, short_turn=short_turn)
    elif cfg.wire == "elevenlabs":
        await elevenlabs.recognize(http, cfg, queue, emit)
    elif cfg.wire == "sglang":
        await sglang.recognize(http, cfg, queue, emit, metric)
    else:
        await realtime.recognize(http, cfg, queue, emit)


@dataclass(slots=True)
class ConfiguredVoice:
    gateway: Models

    async def recognize(
        self, queue: asyncio.Queue[bytes], emit: Transcript, *, short_turn: ShortTurn
    ) -> None:
        await recognize(
            self.gateway.pool["asr"],
            self.gateway.config.asr,
            queue,
            emit,
            self.gateway.detector,
            self.gateway.metric,
            short_turn=short_turn,
        )

    def synthesize(self, text: str) -> AsyncGenerator[bytes, None]:
        return synthesize(self.gateway.pool["tts"], self.gateway.config.tts, text)


# Existing controller clients import this name.
QwenVoice = ConfiguredVoice
