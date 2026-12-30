"""Bounded request history. A reference can carry meaning, never executable data."""

import time
from collections import deque
from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .context import ControlBinding, Frame, WindowSubject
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
    original_turn: int | None = None
    resumable: bool = True
    surface: tuple | None = None
    editor: tuple[str, int] | None = None
    fields: frozenset["ControlBinding"] = frozenset()

    def bind(self, frame: "Frame") -> None:
        """Local continuity checks only. Never export host identities in summaries."""
        if frame.foreground and frame.target and not frame.desktop:
            self.surface = frame.scope()
            self.editor = frame.document_focus
            self.fields = frozenset(b for b in frame.bindings if b.role == "AXEmptyField")

    def matches(self, frame: "Frame | None") -> bool:
        if not (frame and frame.image and frame.foreground and self.surface == frame.scope()):
            return False
        if self.editor:
            return self.editor == frame.document_focus
        return bool(
            self.fields
            and not frame.controls_incomplete
            and frame.control_revision is not None
            and any(b in self.fields for b in frame.bindings)
        )

    def unbind(self) -> None:
        self.surface = self.editor = None
        self.fields = frozenset()

    @property
    def key(self) -> str:
        return f"t{self.original_turn or self.turn}"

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
    paused: Task | None = None

    def pause(self, turn: int, *, uncertain: bool = False) -> bool:
        task = self.active
        if not task or task.turn != turn or task.surface is None:
            return False
        task.uncertain |= uncertain or any(
            step["result"] in {"dispatched", "uncertain"} for step in task.steps
        )
        task.result = "paused"
        if task.extends and self.referenced:
            self.recent.remove(self.referenced)
            task.extends = ""
        if self.paused:
            self.cancel_paused()
        self.paused = task
        self.active = self.referenced = None
        return True

    def cancel_turn(self, turn: int, *, uncertain: bool) -> None:
        """A held turn may have finished or returned to pause while the vote was pending."""
        if self.paused and self.paused.turn == turn:
            self.cancel_paused()
        elif self.recent and self.recent[0].turn == turn and self.recent[0].result == "awaiting_details":
            self.recent[0].result = "cancelled"
        else:
            self.end(turn, "cancelled", uncertain=uncertain)

    def cancel_paused(self) -> None:
        if task := self.paused:
            task.result = "cancelled"
            task.unbind()
            self.recent.appendleft(task)
            self.paused = None

    def resume(self, task: Task, turn: int) -> None:
        if task is not self.paused or self.active or task.uncertain or not task.resumable:
            raise ValueError("Task cannot be resumed")
        task.original_turn = task.original_turn or task.turn
        task.turn = turn
        task.result = "active"
        self.active = task
        self.paused = self.referenced = None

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
                resumable=prior.resumable and len(request) <= 240 and len(prior.details) < 3,
            )
            self.active.steps.extend(prior.steps)
        else:
            self.active = Task(turn, request[:480], resumable=len(request) <= 480)

    def record(self, action: dict, result: str):
        if self.active:
            step = {
                k: v
                for k, v in action.items()
                if k in {"op", "key", "style", "enabled", "lines", "target"}
            }
            if len(self.active.steps) == self.active.steps.maxlen:
                self.active.resumable = False
            self.active.steps.append(step | {"result": result})
            if result == "uncertain":
                self.active.uncertain = True

    def end(self, turn: int, result: str, *, uncertain=False, reply=""):
        task = self.active
        if not task or task.turn != turn:
            return
        task.unbind()
        task.result = result
        task.uncertain |= uncertain or bool(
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
        self.paused = None
        self.active = self.referenced = None
        for task in self.recent:
            task.subject = None
