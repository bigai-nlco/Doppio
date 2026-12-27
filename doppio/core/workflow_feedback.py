"""Session-only comparison of supplied methods with verified operation journals."""

from dataclasses import dataclass
from hashlib import sha256

from ..domain.context import Frame
from ..domain.saved_memory import Hint, HintBook, Phase, normalized
from ..domain.tasks import Surface, Task


def context_key(frame: Frame | None, goal: str) -> int | None:
    """Session-local grouping only. No pixels, control labels, window IDs or goal text retained."""
    if not frame or frame.review_blocked or frame.control_revision is None or not frame.bindings:
        return None
    roles = tuple(sorted((control.role, control.editor) for control in frame.bindings))
    return hash((normalized(goal), roles))


def signature(note: Hint) -> bytes:
    return sha256(note.model_dump_json().encode()).digest()


@dataclass(slots=True, repr=False)
class WorkflowUse:
    """Shared only by copies of a single work item, never by the session history."""

    task: Task | None = None
    target: Surface | None = None
    surface_seq: int = 0
    withheld: bool = False
    number: int = 0
    version: bytes = b""
    mode: str = ""
    context: int | None = None

    def bind(self, task: Task, note: Hint, frame: Frame, *, lookup: bool, withheld=False) -> None:
        self.task = task
        self.target = task.target
        self.surface_seq = frame.surface_seq
        self.withheld = withheld
        self.number = note.id
        self.version = signature(note)
        self.mode = "lookup" if lookup else "exact"
        self.context = context_key(frame, task.goal)


@dataclass(slots=True, repr=False)
class Outcomes:
    aligned: int = 0
    partial: int = 0
    disjoint: int = 0
    streak: int = 0

    @property
    def paused(self) -> bool:
        # Allow one more variation for a method that has fit a verified task before.
        return self.streak >= (3 if self.aligned or self.partial else 2)

    def observe(self, expected: list[Phase], actual: list[Phase]) -> str:
        if set(expected).isdisjoint(actual):
            self.disjoint += 1
            self.streak += 1
            return "workflow_disjoint"
        self.streak = 0
        if expected == actual:
            self.aligned += 1
            return "workflow_aligned"
        self.partial += 1
        return "workflow_partial"


class WorkflowFeedback:
    """A paused winner never promotes a different workflow or expands its permissions."""

    def __init__(self):
        self._results: dict[tuple[int, bytes, str], Outcomes] = {}
        self._contexts: dict[tuple[int, bytes, str, int], Outcomes] = {}

    def prune(self, book: HintBook, audience: str) -> None:
        if self._results:
            live = {h.id: signature(h) for h in book.items if h.reuse and h.audience == audience}
            self._results = {k: v for k, v in self._results.items() if live.get(k[0]) == k[1]}

        self._contexts = {k: v for k, v in self._contexts.items() if k[:3] in self._results}

    def clear(self, number: int) -> None:
        self._results = {k: v for k, v in self._results.items() if k[0] != number}
        self._contexts = {k: v for k, v in self._contexts.items() if k[0] != number}

    def paused(self, note: Hint, mode: str, context: int | None = None) -> bool:
        key = (note.id, signature(note), mode)
        stats = self._results.get(key)
        if stats and stats.paused:
            return True
        if context is None:
            # An incomplete inventory cannot bypass a known mismatch.
            return any(k[:3] == key and v.paused for k, v in self._contexts.items())
        local = self._contexts.get((*key, context))
        return bool(local and local.paused)

    def observe(self, use: WorkflowUse, note: Hint, phases: list[Phase]) -> str | None:
        if not phases or note.id != use.number or signature(note) != use.version:
            return None
        key = (note.id, use.version, use.mode)
        context = (*key, use.context) if use.context is not None else None
        if use.withheld:
            # Only a verified overlap in the same context can lift its local pause.
            if set(note.phases).isdisjoint(phases):
                return None
            resumed = False
            for stats in (self._results.get(key), self._contexts.get(context) if context else None):
                if stats and stats.paused:
                    stats.streak = 0
                    resumed = True
            return "workflow_resumed" if resumed else None
        stats = self._results.setdefault(key, Outcomes())
        if context:
            # Do not evict a pause to admit a new context. Aggregate feedback always applies.
            if context in self._contexts or len(self._contexts) < 64:
                self._contexts.setdefault(context, Outcomes()).observe(note.phases, phases)
        return stats.observe(note.phases, phases)

    def report(self, book: HintBook, app: str | None, *, paused_only=False) -> str:
        lines = []
        for note in book.items:
            if note.app != app or not note.reuse:
                continue
            for mode in ("exact", "lookup"):
                key = (note.id, signature(note), mode)
                stats = self._results.get(key)
                local = sum(v.paused for k, v in self._contexts.items() if k[:3] == key)
                if stats and (stats.paused or local or not paused_only):
                    lines.append(
                        f"#{note.id} · {mode} · aligned {stats.aligned} · partial {stats.partial} · "
                        f"disjoint {stats.disjoint}"
                        + (" · paused" if stats.paused else "")
                        + (f" · paused contexts {local}" if local else "")
                    )
        if lines:
            lines.append("Use /memory reset ID to clear session feedback for that method.")
        return "\n".join(lines)
