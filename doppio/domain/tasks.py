"""Bounded request history. A reference can carry meaning, never executable data."""

import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import WindowSubject
    from .events import WindowEntry


@dataclass(slots=True, repr=False)
class Task:
    turn: int
    request: str
    details: tuple[str, ...] = ()
    subject: "WindowSubject | None" = None
    result: str = "active"
    remaining: str = ""
    steps: deque[dict] = field(default_factory=lambda: deque(maxlen=6))
    reply: str = ""
    uncertain: bool = False
    extends: str = ""
    viewport: str | int | None = None

    @property
    def key(self) -> str:
        return f"t{self.turn}"

    def window(self, entries: tuple["WindowEntry", ...]) -> str | None:
        if self.subject and time.monotonic() < self.subject.expires:
            return self.subject.resolve(entries)

    def summary(self, entries, *, compact=False) -> dict:
        data = {
            "id": self.key,
            "request": self.request[:140] if compact else self.request,
            "result": self.result,
        }
        if self.subject:
            live = self.window(entries)
            data["app"] = self.subject.entry.name
            data["window"] = next((f"w{i}" for i, e in enumerate(entries) if e.key == live), None)
        if self.viewport is not None:
            data["last_viewport"] = self.viewport
        if self.details:
            data["details"] = [s[:96] for s in self.details] if compact else list(self.details)
        if self.uncertain:
            data["unconfirmed_operation"] = True
        if self.remaining and self.result != "done":
            data["remaining"] = self.remaining[:100] if compact else self.remaining
        if self.steps:
            data["steps"] = [s["op"] for s in self.steps] if compact else [dict(s) for s in self.steps]
        if self.reply and not compact:
            data["reply"] = self.reply
        return data


@dataclass(slots=True, repr=False)
class TaskLookup:
    """A routing hypothesis, kept separate from the committed session."""

    choices: tuple[str, ...]
    choice: str = "new"


@dataclass(slots=True, repr=False)
class Tasks:
    recent: deque[Task] = field(default_factory=lambda: deque(maxlen=8))
    active: Task | None = None
    referenced: Task | None = None

    def find(self, key: str) -> Task | None:
        return next((t for t in self.recent if t.key == key), None)

    def start(self, turn: int, request: str, look_back: str, pending: dict | None):
        self.referenced = self.find(look_back)
        prior = self.referenced
        # Only an answer to a pending question extends an existing instruction.
        # A pronoun or correction alone never reopens the earlier job.
        if pending and prior and prior.result == "awaiting_details":
            self.active = Task(
                turn,
                prior.request,
                (*prior.details, request[:240])[-3:],
                subject=prior.subject,
                remaining=prior.remaining,
                extends=prior.key,
            )
            self.active.steps.extend(prior.steps)
        else:
            self.active = Task(turn, request[:480])

    def record(self, action: dict, result: str):
        if self.active:
            step = {
                k: v
                for k, v in action.items()
                if k in {"op", "key", "style", "enabled", "lines", "target"}
            }
            self.active.steps.append(step | {"result": result})

    def end(self, turn: int, result: str, *, uncertain=False, reply=""):
        task = self.active
        if not task or task.turn != turn:
            return
        task.result = result
        task.uncertain = uncertain or bool(
            result == "interrupted" and task.steps and task.steps[-1]["result"] == "dispatched"
        )
        if task.extends and self.referenced:
            self.recent.remove(self.referenced)
        task.reply = reply[:320]
        self.recent.appendleft(task)
        self.active = self.referenced = None

    def snapshot(self, entries, *, planner=False) -> dict:
        data = {}
        if self.active:
            data["current"] = self.active.summary(entries)
        if self.referenced:
            data["look_back"] = self.referenced.summary(entries)
        if self.recent and not planner:
            data["recent"] = [
                t.summary(entries, compact=True) for t in self.recent if t is not self.referenced
            ]
        return data

    def suspend(self):
        self.active = self.referenced = None
        for task in self.recent:
            task.subject = None
