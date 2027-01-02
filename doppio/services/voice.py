"""Microphone ingestion and recognition callbacks remain independent of planning."""

import asyncio
import base64
import time
from collections.abc import Callable

from ..core.ports import Emit, Metric, Voice
from ..domain.decisions import AudioStalled, Rejected
from ..inference import TurnCalls, bind_recognition
from .intent import IntentCache


class VoiceInput:
    def __init__(
        self,
        emit: Emit,
        metric: Metric,
        intents: IntentCache,
        interrupt: Callable[[], None],
        submit: Callable[[str, str], None],
        answering: Callable[[], bool] = lambda: False,
        consume_final: Callable[[str], bool] = lambda text: False,
        preview: Callable[[str], None] = lambda text: None,
        *,
        onset: Callable[[], None] | None = None,
    ):
        self.emit = emit
        self.metric = metric
        self.intents = intents
        self.interrupt = interrupt
        self.submit = submit
        self.answering = answering
        self.consume_final = consume_final
        self.preview = preview
        self.onset = onset
        self.reset()

    def reset(self) -> None:
        self.queue: asyncio.Queue[bytes] = asyncio.Queue(maxsize=120)
        self.listening = self.busy = self.ignored = False
        self.started: float | None = None
        self.boundary: float | None = None
        self.trace: TurnCalls | None = None

    def supersede(self) -> None:
        self.ignored = self.busy
        self.boundary = None
        self.intents.cancel()

    def enqueue(self, base64_pcm: str) -> None:
        raw = base64.b64decode(base64_pcm, validate=True)
        if not raw or len(raw) % 2:
            raise ValueError("Expected whole PCM16 samples")
        self.queue.put_nowait(raw)

    async def receive(self, service: Voice) -> None:
        queue = self.queue

        def forward(kind: str, text: str) -> None:
            # A replacement session uses a new queue, even if a socket ignores cancellation.
            if queue is self.queue:
                self.heard(kind, text)
                if kind == "start":
                    bind_recognition(self.trace)
                elif kind == "final" and not text.strip() and self.trace and not self.trace.committed:
                    self.trace.finish("discarded")

        def short_turn(text: str) -> bool:
            return (
                queue is self.queue
                and not self.ignored
                and not self.answering()
                and self.intents.short_turn(text)
            )

        while queue is self.queue:
            try:
                await service.recognize(queue, forward, short_turn=short_turn)
                raise Rejected("Recognition stream ended")
            except* AudioStalled:
                if queue is not self.queue or not self.ignored:
                    raise
                # Cancel or typed input superseded this utterance. Start with
                # an empty segment on the same queue without disturbing new work.
                self._discard_ignored()

    def _discard_ignored(self) -> None:
        self.ignored = self.busy = False
        self.started = None
        self.emit("partial", text="")

    def heard(self, event: str, text: str) -> None:
        if event == "ready" and not self.listening:
            self.listening = True
            self.emit("listening")
        elif event == "start":
            self.boundary = None
            self.started = time.monotonic()
            self.ignored = False
            self.busy = True
            if self.onset is None:
                self.intents.cancel()
            self.interrupt()
            if self.onset:
                self.onset()
            self.emit("status", message="Listening…")
        elif self.ignored:
            if event == "final":
                self._discard_ignored()
        elif event == "boundary":
            quiet_ms = int(text)
            self.boundary = time.monotonic() - quiet_ms / 1000
            if not self.answering():
                self.emit("status", message="Listening…", voice_elapsed_ms=quiet_ms)
        elif event == "resume":
            self.boundary = None
            self.emit("status", message="Listening…")
            self.preview("")
            self.intents.cancel()
            self.emit("partial", text="")
        elif event == "partial":
            self.emit("partial", text=text[:600])
            if self.answering():
                self.preview(text.strip() if len(text) <= 5000 else "")
            elif text.strip() and len(text) <= 5000:
                self.intents.prepare(text.strip())
        elif event == "final":
            self.busy = False
            self.emit("partial", text="")
            if self.started:
                self.metric("speech_span_ms", (time.monotonic() - self.started) * 1000)
                self.started = None
            text = text.strip()
            if not text:
                self.metric("speech_empty", 1)
                self.intents.cancel()
            if self.consume_final(text):
                return
            if text:
                self.submit(text, "speech")
            else:
                self.emit("idle")
