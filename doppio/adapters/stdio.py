"""Private, bounded JSON lines over inherited handles. Never expose a controller socket."""

import asyncio
import json
import os
import sys

from ..domain.events import MESSAGES, Observation
from ..metrics import Metrics
from ..providers.gateway import Models
from ..runtime import LiveSession

MAX_LINE = 4 * 1024 * 1024


def write(message: dict) -> None:
    print(json.dumps(message, ensure_ascii=False, allow_nan=False, separators=(",", ":")), flush=True)


async def serve(models: Models, *, configure=None) -> int:
    session = LiveSession(models, write)
    override = os.getenv("DOPPIO_METRICS_PATH", "")
    models.metric = Metrics(
        lambda name, ms: session.emit("metric", name=name, ms=ms),
        override if override.endswith(".jsonl") else models.config.runtime.metrics_path,
        context=lambda: (session.epoch, session.turn),
    )
    session.new_trace = models.metric.turn_calls
    if configure is not None:
        configure(session)
    session.ready()
    if models.config.asr.wire == "batch" and models.config.asr.prewarm:
        models.detector.prewarm(models.metric)
    try:
        while line := await asyncio.to_thread(sys.stdin.buffer.readline, MAX_LINE + 1):
            if len(line) > MAX_LINE:
                # A partial JSON record leaves the protocol out of sync.
                session.emit("pause", message="Desktop message exceeded its size limit")
                return 2
            try:
                message = MESSAGES.validate_json(line)
                session.accept(message)
                if isinstance(message, Observation) and message.epoch == session.epoch:
                    session.emit("frame_ack", seq=message.seq)
            except (ValueError, TypeError):
                session.emit("pause", message="Malformed sensor message")
                session.shutdown()
    finally:
        await session.close()
    return 0
