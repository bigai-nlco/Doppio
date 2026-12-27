"""Session-local goals. No frames, action arguments, receipts, leases or executable plans."""

import json
from dataclasses import dataclass, field
from typing import Literal

from .context import Clarification, Conversation, Frame
from .decisions import Rejected
from .events import SavedTask

Status = Literal["running", "waiting", "paused", "watching", "finished", "cancelled", "failed", "review"]
ReceiptState = Literal["none", "pending", "acknowledged", "unconfirmed"]
TASK_LIMIT = 16
TASK_INTENTS = {
    "list_tasks": "Only list this assistant's tasks, not tasks in another application.",
    "pause_task": "Only pause the current assistant task and keep it for later.",
    "resume_task": "Resume a paused assistant task, optionally by number, without changing the request.",
    "watch_task": "Only request a one-time alert for a visible condition in the shared window. No other action.",
    "insert_task": "Explicitly set aside the previous goal and do a different task first.",
    "supplement_task": "Add a missing fact to an interrupted task without changing its objective. Exclude unrelated speech, consent or new tasks.",
    "handback_task": "Explicitly hand control back after manual work on the interrupted task, with no new instruction.",
    "revise_task": "Explicitly amend the interrupted task, keeping its goal. Exclude unrelated new requests.",
}
Surface = tuple[str, str, str | None]
TERMINAL = {"finished", "failed", "cancelled"}


def surface(frame: Frame | None) -> Surface | None:
    if not frame or frame.desktop or not frame.foreground or not frame.image:
        return None
    return frame.app, frame.window, frame.target


@dataclass(slots=True)
class Milestone:
    step: int
    operation: str
    signature: int = field(repr=False)
    protected: bool = False
    outcome: Literal["pending", "acknowledged", "unconfirmed", "observed"] = "pending"

    def snapshot(self) -> dict:
        return {"step": self.step, "operation": self.operation, "outcome": self.outcome}


@dataclass(slots=True, repr=False)
class Checklist:
    """User-authored outcome fragments. Evidence expires on the next turn or view."""

    titles: tuple[str, ...]
    statuses: tuple[str, ...]
    checked: tuple[int, int, int] | None = None
    result: Literal["done", "remaining", "unknown"] = "unknown"

    @classmethod
    def extract(cls, request: str, titles: list[str]) -> "Checklist | None":
        # Only ordered, disjoint excerpts. Never copy invented steps or screen labels.
        parts = tuple(title.strip() for title in titles)
        if not all(parts) or len(set(parts)) != len(parts):
            return None
        start = 0
        for part in parts:
            pos = request.find(part, start)
            if pos < 0:
                return None
            start = pos + len(part)
        return cls(parts, ("unchecked",) * len(parts))

    def snapshot(self) -> list[dict]:
        return [
            {"title": title, "status": status}
            for title, status in zip(self.titles, self.statuses, strict=True)
        ]

    def invalidate(self) -> None:
        self.checked = None
        self.result = "unknown"


@dataclass(slots=True, repr=False)
class Task:
    id: int
    goal: str
    status: Status
    target: Surface | None
    summary: str = ""
    question: Clarification | None = None
    steps: int = 0
    proposals: int = 0
    pending: Milestone | None = None
    held_answer: str = ""
    revision: str = ""
    incomplete: bool = False
    parent: int | None = None
    bookmark: str | None = None
    handoff: bool = False
    fence: tuple[int, int, int | None] | None = None
    progress: list[Milestone] = field(default_factory=list)
    blocked: bool = False
    resume_blocked: bool = False
    supplements: list[str] = field(default_factory=list)
    resumed: bool = False
    guidance_only: bool = False
    checklist: Checklist | None = None

    @staticmethod
    def signature(action: dict) -> int:
        # Process-local replay guard only. Never retain or publish the action arguments.
        return hash(json.dumps(action, sort_keys=True, separators=(",", ":")))

    def check_new_action(self, action: dict, frame: Frame | None) -> None:
        if self.guidance_only or not self.target or self.target != surface(frame):
            raise Rejected("Return to the original foreground window before continuing.")
        if self.progress and self.signature(action) in {m.signature for m in self.progress}:
            raise Rejected(
                "This would repeat an earlier operation. Inspect the result and give a fresh instruction."
            )

    def propose(self, action: dict, protected: bool) -> None:
        if self.checklist:
            self.checklist.invalidate()
        if self.pending:
            raise Rejected("Another proposal is outstanding.")
        self.proposals += 1
        self.pending = Milestone(self.steps, action["op"], self.signature(action), protected)

    @property
    def receipt(self) -> ReceiptState:
        if self.pending:
            return "pending"
        if not self.progress:
            return "none"
        return "unconfirmed" if self.progress[-1].outcome == "unconfirmed" else "acknowledged"

    def acknowledge(self, ok: bool, *, not_delivered: bool = False) -> None:
        # A refused preflight counts as a proposal, never as a possible effect.
        # Commit to the replay journal only once the first live receipt is known.
        pending, self.pending = self.pending, None
        if pending is None or (not_delivered and not ok):
            return
        pending.outcome = "acknowledged" if ok else "unconfirmed"
        op = pending.operation
        # Never let an older, unresolved effect disappear when the journal rolls over.
        if self.progress and self.progress[-1].outcome != "observed":
            self.blocked = True
        # Observed gestures can be checked visually without authorizing a restart.
        self.resume_blocked |= op in {"key", "canvas_text", "drag"}
        self.blocked |= pending.protected or op not in {
            "key",
            "canvas_text",
            "drag",
            "press",
            "click",
            "scroll",
            "select_text",
            "open",
            "search",
            "insert",
            "fill",
            "type",
        }
        self.progress.append(pending)
        del self.progress[:-12]

    def observed(self) -> None:
        if self.progress and self.progress[-1].outcome == "acknowledged":
            self.progress[-1].outcome = "observed"

    @property
    def needs_review(self) -> bool:
        return self.resume_blocked or self.verification_blocked

    @property
    def verification_blocked(self) -> bool:
        return (
            self.pending is not None
            or self.blocked
            or bool(self.progress and self.progress[-1].outcome != "observed")
        )

    def interrupt_at(self, epoch: int, frame: Frame | None, manual: bool) -> None:
        if self.checklist:
            self.checklist.invalidate()
        self.handoff |= manual
        self.fence = (epoch, frame.seq, frame.captured_at_ns) if frame else None

    def fresh(self, epoch: int, frame: Frame, image_seq: int) -> bool:
        if not self.fence or epoch != self.fence[0]:
            return True
        _, seq, captured = self.fence
        # A heartbeat proves the shared view is live for read-only review.
        # After physical takeover only a new capture can show the user's edits.
        if not self.handoff:
            return frame.seq > seq
        return image_seq > seq and (
            captured is None or frame.captured_at_ns is not None and frame.captured_at_ns > captured
        )

    def amend(self, revision: str, supplement: str) -> None:
        if revision:
            self.held_answer = ""
            self.revision = revision
            self.checklist = None
        if supplement:
            self.supplements = [*self.supplements, supplement][-4:]
            if self.checklist:
                self.checklist.invalidate()

    @property
    def details(self) -> list[str]:
        # The handback reviewer needs the latest answer even before any plan runs.
        if self.held_answer:
            return [*self.supplements, self.held_answer][-4:]
        return list(self.supplements)

    def context(self) -> dict:
        return {
            "goal": self.goal,
            "revision": self.revision,
            "details": self.details,
            "progress": [m.snapshot() for m in self.progress],
            "manual_handoff": self.handoff,
            "from_previous_session": bool(self.bookmark),
            "planning_steps": self.steps,
            "prior_proposals": self.proposals,
        }

    @property
    def attempted(self) -> bool:
        return self.proposals > 0

    def snapshot(self) -> dict:
        progress = [*self.progress, self.pending] if self.pending else self.progress
        return {
            "id": self.id,
            "title": " ".join(self.goal.split())[:72],
            "status": self.status,
            "steps": self.steps,
            "proposals": self.proposals,
            "receipt": self.receipt,
            "progress": [m.snapshot() for m in progress[-12:]],
            "handoff": self.handoff,
            "resumable": self.status in {"paused", "review"}
            and not self.needs_review
            and bool(self.target or self.bookmark),
            **({"parent": self.parent} if self.parent else {}),
            **({"bookmark": self.bookmark} if self.bookmark else {}),
        }

    def checkpoint(self, state: Conversation) -> None:
        if self.receipt == "pending":
            self.acknowledge(False)
        self.summary = state.memory
        self.question = state.clarification

    def label(self, *, details=False) -> str:
        title = f"#{self.id} {self.status} · {' '.join(self.goal.split())[:72]}"
        if self.checklist:
            states = self.checklist.statuses
            title += f" · {states.count('visible')}/{len(states)} visible at last check"
            if details:
                for row in self.checklist.snapshot():
                    title += f"\n{row['status']} · {' '.join(row['title'].split())}"
        return title


class TaskBook:
    """One foreground owner and bounded, independently addressable reminders."""

    def __init__(self):
        self.records: dict[int, Task] = {}
        self.current: Task | None = None
        self.interrupted: Task | None = None
        self._serial = 0
        self.watch_serial = 0
        self.automatic = False
        self.offered: int | None = None

    def clear(self) -> None:
        self.records.clear()
        self.automatic = False
        self.offered = None
        self.interrupted = None
        self.current = None

    def restore(self, saved: list[SavedTask]) -> None:
        keys = {item.bookmark for item in self.records.values()}
        for note in saved:
            if len(self.records) >= TASK_LIMIT:
                break
            if note.key in keys or not note.goal.strip():
                continue
            item = self.create(note.goal, None)
            item.status = "paused"
            item.bookmark = note.key
            item.guidance_only = True
            item.steps, item.proposals = note.steps, note.proposals
            keys.add(note.key)

    def insert(self, state: Conversation, text: str, frame: Frame | None) -> Task:
        parent = self.current or self.interrupted
        self.detach(state)
        item = self.begin(text, frame)
        if parent and parent.id in self.records:
            item.parent = parent.id
        return item

    def parent_of(self, task: Task) -> Task | None:
        parent = self.records.get(task.parent) if task.parent else None
        if parent and parent.status in {"paused", "review"}:
            return parent
        return None

    def intent_context(self) -> dict | None:
        item = self.interrupted
        if not item or item.bookmark:
            return None
        return {"goal": item.goal[:500], "revision": item.revision[:500], "manual_handoff": item.handoff}

    def create(self, goal: str, frame: Frame | None, *, watch=False) -> Task:
        if len(self.records) >= TASK_LIMIT:
            # Keep watches and the current question. Prefer dropping terminal records.
            candidates = [
                t
                for t in self.records.values()
                if t is not self.current and t is not self.interrupted and t.status != "watching"
            ]
            oldest = min(candidates, key=lambda t: t.status not in TERMINAL)
            del self.records[oldest.id]
            for other in self.records.values():
                if other.parent == oldest.id:
                    other.parent = None
        self._serial += 1
        item = Task(self._serial, goal, "watching" if watch else "running", surface(frame))
        self.records[item.id] = item
        if watch:
            self.watch_serial = item.id
        return item

    def interrupt(self, state: Conversation, epoch: int, frame: Frame | None, *, manual: bool) -> None:
        task = self.current
        if manual:
            # A handback can be interrupted while its checkpoint is detached.
            # Every subsequent physical edit retires earlier handback evidence.
            for item in self.records.values():
                if item.status in {"paused", "review"} and (item.handoff or item is self.interrupted):
                    item.interrupt_at(epoch, frame, True)
        if task and (task.status == "running" or manual and task.status == "waiting"):
            task.interrupt_at(epoch, frame, manual)
            task.checkpoint(state)
            task.status = "review" if task.needs_review else "paused"
            self.interrupted = task
            self.current = None

    def detach(self, state: Conversation) -> None:
        if self.current:
            self.current.status = "review" if self.current.needs_review else "paused"
            self.current = None
        self.interrupted = None
        # Drop task-local references without discarding visible annotations or preferences.
        state.memory = state.destination = state.delegation = ""
        state.play_until = 0
        state.task_window = state.insertion = state.clarification = None
        state.history.clear()
        state.spans.clear()

    def begin(self, text: str, frame: Frame | None) -> Task:
        self.offered = None
        self.interrupted = None
        if self.current is None:
            self.current = self.create(text, frame)
        elif self.current.status != "running":
            self.current.status = "running"
            # A clarification supplies context. Only a revision can replace the
            # verbatim instruction retained by the native client for /resume.
            self.current.amend("", text)
        return self.current

    def finish(self, state: Conversation, *, failed: bool) -> Task | None:
        item = self.current
        if not item or item.status != "running":
            return
        item.checkpoint(state)
        failed = failed or item.incomplete
        if not failed and item.question:
            item.status = "waiting"
            return
        if failed:
            item.status = "review" if item.attempted else "failed"
        elif item.checklist and item.checklist.result != "done":
            item.status = "review"
        else:
            item.status = "finished"
        self.current = None
        return item

    def candidates(self, *, cancel=False) -> list[Task]:
        return [
            t
            for t in self.records.values()
            if t.status not in TERMINAL and (cancel or t.status != "watching")
        ]

    def select(self, number: str, *, cancel=False) -> Task:
        candidates = self.candidates(cancel=cancel)
        if number:
            candidates = [t for t in candidates if str(t.id) == number]
        if len(candidates) != 1:
            raise Rejected("Choose one unfinished task by number. Use /tasks to see the list.")
        return candidates[0]

    def watches(self, frame: Frame) -> list[Task]:
        return [
            t for t in self.records.values() if t.status == "watching" and t.target == surface(frame)
        ]

    def cancel(self, item: Task, state: Conversation) -> None:
        if item is self.current or item is self.interrupted:
            self.detach(state)
        if item.id == self.offered:
            self.offered = None
        item.status = "cancelled"

    def stop_watches(self) -> None:
        for item in self.records.values():
            if item.status == "watching":
                item.status = "cancelled"
