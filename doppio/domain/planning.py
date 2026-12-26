"""Non-executable task requirements, planning hints and observation history."""

from dataclasses import dataclass, field
from typing import Literal

from .decisions import Rejected

Priority = Literal["high", "normal", "low"]
PRIORITIES = ("high", "normal", "low")
Proof = Literal["gesture", "visual", "readback", "response", "guidance", "checklist"]
ViewKey = tuple[int, int, int]


@dataclass(frozen=True, slots=True, repr=False)
class TaskSpec:
    original: str
    changes: tuple[tuple[str, str], ...]

    @property
    def version(self) -> int:
        return len(self.changes) + 1

    @property
    def revision(self) -> str:
        return next((v for k, v in reversed(self.changes) if k == "revision"), "")

    @property
    def effective_request(self) -> str:
        return "\n".join([self.original, *(f"{k}: {v}" for k, v in self.changes)])

    def locate(self, parts: tuple[str, ...], *, across_revisions: bool) -> tuple[int, ...]:
        """Resolve literal, disjoint excerpts in source order within each user message."""
        sources = {1: self.original}
        sources.update({i: v for i, (kind, v) in enumerate(self.changes, 2) if kind == "revision"})
        if not across_revisions:
            sources = {max(sources): sources[max(sources)]}
        offsets = dict.fromkeys(sources, 0)
        origins = []
        for part in parts:
            for version in reversed(sources):
                pos = sources[version].find(part, offsets[version])
                if pos >= 0:
                    origins.append(version)
                    offsets[version] = pos + len(part)
                    break
            else:
                raise Rejected("The proposed outcomes do not match the request. Please clarify.")
        return tuple(origins)

    def requirements(self) -> dict:
        # Keep the full ordered delta. A revision can replace just one clause.
        return {
            "version": self.version,
            "revision": self.revision,
            "details": [v for k, v in self.changes if k == "detail"],
            "changes": [{k: v} for k, v in self.changes],
        }

    def context(self) -> dict:
        return {"original": self.original, **self.requirements()}


@dataclass(frozen=True, slots=True)
class Evidence:
    version: int
    view: ViewKey
    step: int
    outcome: int
    status: str
    source: Literal["manual", "view", "post_action"]
    # Correlation only. A changed screen cannot establish causality.
    milestones: tuple[int, ...] = ()


@dataclass(slots=True)
class Stage:
    id: int
    outcomes: tuple[int, ...]
    visible: bool = False
    retained: bool = False

    @property
    def verified(self) -> bool:
        return self.visible or self.retained


@dataclass(slots=True)
class TaskPlan:
    """Stable outcome numbers. Regroup only unfinished work after a review."""

    stages: list[Stage]
    generation: int = 1
    reason: str = "initial"
    unchanged: int = 0
    last: tuple[str, ...] = ()
    last_proposal: int = 0
    history: list[str] = field(default_factory=list)
    fragments: tuple[str, ...] = field(default=(), repr=False)
    checked: ViewKey | None = None
    verdict: str = "unknown"
    constraints: tuple[str, ...] = field(default=(), repr=False)
    ordered: bool = False
    origins: tuple[int, ...] = ()

    @property
    def needs_history(self) -> bool:
        return bool(self.constraints or self.ordered)

    @classmethod
    def build(cls, count: int, groups: list[list[int]] | None) -> "TaskPlan":
        groups = groups or [[i] for i in range(1, count + 1)]
        if any(not group for group in groups) or sorted(i for group in groups for i in group) != list(
            range(1, count + 1)
        ):
            raise Rejected("Stages must cover each requested outcome exactly once.")
        return cls([Stage(n, tuple(group)) for n, group in enumerate(groups, 1)])

    def reflect(self, reason: str) -> None:
        self.generation += 1
        self.reason = reason
        self.history.append(reason)
        del self.history[:-8]

    def review(self, statuses: tuple[str, ...], proposals: int) -> None:
        before = tuple(stage.verified for stage in self.stages)
        for stage in self.stages:
            values = {statuses[i - 1] for i in stage.outcomes}
            stage.visible = values == {"visible"}
            stage.retained = "retained" in values and values <= {"visible", "retained"}
        after = tuple(stage.verified for stage in self.stages)
        if before != after:
            self.reflect(
                "stage reopened"
                if any(a and not b for a, b in zip(before, after, strict=True))
                else "stage verified"
            )
        elif self.last and self.last != statuses:
            self.reflect("evidence changed")
        if self.last != statuses:
            self.unchanged = 0
        elif proposals > self.last_proposal:
            self.unchanged += 1
            if self.unchanged == 2:
                self.reflect("stalled")
        self.last, self.last_proposal = statuses, proposals

    def reorder(self, order: list[int]) -> None:
        pending = {s.id: s for s in self.stages if not s.verified}
        if sorted(order) != sorted(pending):
            raise Rejected("Only reorder the remaining stages, keeping each one exactly once.")
        if self.ordered and order != list(pending):
            raise Rejected("Preserve the requested order.")
        if order != list(pending):
            self.stages = [s for s in self.stages if s.verified] + [pending[i] for i in order]
            self.reflect("replanned")

    def context(self) -> dict:
        return {
            **({"phases": list(self.fragments)} if self.fragments else {}),
            **({"ordered": True} if self.ordered else {}),
            **({"constraints": list(self.constraints)} if self.constraints else {}),
            **({"observations": list(self.last)} if self.last else {}),
            "generation": self.generation,
            "reason": self.reason,
            "next": next((s.id for s in self.stages if not s.verified), None),
            "stages": [
                {
                    "id": s.id,
                    "outcomes": list(s.outcomes),
                    "visible": s.visible,
                    **({"retained": True} if s.retained else {}),
                }
                for s in self.stages
            ],
        }
