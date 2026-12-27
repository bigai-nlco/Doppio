"""Bounded session text. This state carries neither images nor desktop authority."""

import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Literal

from pydantic import Field

from .schema import Strict

if TYPE_CHECKING:
    from .tasks import Task


@dataclass(frozen=True, slots=True, repr=False)
class MemoryStamp:
    revision: int
    summary: str


@dataclass(slots=True, repr=False)
class WorkingMemory:
    memory: str = ""
    history: deque[dict] = field(default_factory=lambda: deque(maxlen=12))
    spans: deque[dict] = field(default_factory=lambda: deque(maxlen=20))
    memory_revision: int = field(default=0, init=False)

    @property
    def memory_stamp(self) -> MemoryStamp:
        # Include the full summary for integrations which still assign memory directly.
        return MemoryStamp(self.memory_revision, self.memory)

    def summarize(self, text: str) -> None:
        self.memory = text
        self.memory_revision += 1

    def remember(self, turn: int, source: str, text: str, *, task_id: int | None = None) -> None:
        self.spans.append({"turn": turn, "source": source, "text": text, "_task": task_id})
        self.memory_revision += 1

    def interrupt(self, turn: int, *, awaiting_evidence: bool) -> None:
        if not self.spans or self.spans[-1]["turn"] != turn:
            return
        self.spans[-1] = {
            **self.spans[-1],
            "interrupted": True,
            "unconfirmed_operation": awaiting_evidence,
        }

    def clear_memory(self) -> None:
        self.spans.clear()
        self.history.clear()
        self.summarize("")


@dataclass(frozen=True, slots=True, repr=False)
class Episode:
    number: int
    when: float
    task: int | None
    version: int
    kind: str
    source: str
    text: str
    truncated: bool
    operation: int | None
    view: tuple | None


class Timeline:
    """Session-wide, non-executable journal. Only immutable records survive a preview."""

    def __init__(self):
        self.events: deque[Episode] = deque(maxlen=96)
        self.serial = 0

    def __deepcopy__(self, memo):
        copy = Timeline()
        copy.serial = self.serial
        copy.events = self.events.copy()
        return copy

    def discard(self, task_id: int) -> None:
        self.events = deque((e for e in self.events if e.task != task_id), maxlen=self.events.maxlen)

    def record(
        self,
        task: "Task | None",
        kind: str,
        text: str = "",
        *,
        operation: int | None = None,
        view: tuple | None = None,
    ):
        if task and (task.bookmark or not task.recallable):
            return
        if kind == "reply" and not text.strip():
            return
        source = {
            "request": "user",
            "revision": "user",
            "detail": "user",
            "constraint": "user",
            "reply": "assistant",
            "acknowledged": "host",
            "unconfirmed": "host",
            "observed": "host",
        }.get(kind, "session")
        limit = 240 if kind == "reply" else 800
        self.serial += 1
        self.events.append(
            Episode(
                self.serial,
                time.monotonic(),
                task.id if task else None,
                task.spec.version if task else 0,
                kind,
                source,
                text[:limit],
                len(text) > limit,
                operation,
                view,
            )
        )


class RecallQuery(Strict):
    """The model can narrow this turn's scope, never specify a task or a window."""

    kinds: list[
        Literal[
            "request",
            "reply",
            "revision",
            "detail",
            "constraint",
            "proposed",
            "acknowledged",
            "observed",
            "unconfirmed",
            "interrupted",
            "takeover",
            "detached",
            "resumed",
            "finished",
            "review",
            "failed",
        ]
    ] = Field(default_factory=list, max_length=6)
    keyword: str = Field(default="", max_length=80, repr=False)
    event: int | None = Field(default=None, ge=1)
    version: int | None = Field(default=None, ge=1)
    since_seconds: int | None = Field(default=None, ge=1, le=3600)
    earliest: bool = False
    position: int | None = Field(default=None, ge=1, le=96)
    visual: bool = False
