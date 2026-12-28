"""Session-local goals. No frames, action arguments, receipts, leases or executable plans."""

import json
from dataclasses import dataclass, field
from typing import Literal

from .context import Clarification, Conversation, Frame
from .decisions import Rejected
from .events import SavedTask
from .memory import Timeline
from .planning import PRIORITIES, Evidence, Priority, Proof, TaskPlan, TaskSpec, ViewKey

Status = Literal["running", "waiting", "paused", "watching", "finished", "cancelled", "failed", "review"]
ReceiptState = Literal["none", "pending", "acknowledged", "unconfirmed"]
TASK_LIMIT = 16
TASK_INTENTS = {
    "list_tasks": "Only list this assistant's tasks, not tasks in another application.",
    "pause_task": "Only pause the current assistant task and keep it for later.",
    "resume_task": "Explicitly resume the paused assistant task, no new instruction or change.",
    "watch_task": "Only request a one-time alert for a visible condition in the shared window. No other action.",
    "insert_task": "Explicitly set aside the previous goal and do a different task first.",
    "supplement_task": "Add a missing fact to an interrupted task without changing its objective. Exclude unrelated speech, consent or new tasks.",
    "handback_task": "Explicitly hand control back after manual work on the interrupted task, with no new instruction.",
    "revise_task": "Explicitly amend the interrupted task, keeping its goal. Exclude unrelated new requests.",
}
TURN_INTENTS = {
    "reply_only": "Any direct answer available in words alone, including general knowledge, explanations, chat, recalling a message or describing current requirements. No desktop action, tracking, task listing, or answer to a pending clarification.",
    "screen_reply": "Answer about the current shared view only. No history, pointing, scrolling or input.",
    "screen_history": "The user explicitly asks to compare earlier pixels with now, or describe a just-seen screen change. Read-only, no input.",
    "unclear_task": "It is unclear which unfinished goal to update or whether to start a new one. Ask before proceeding.",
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
    number: int = 0
    version: int = 1
    outcomes: tuple[int, ...] = ()
    stage: int | None = None
    outcome: Literal["pending", "acknowledged", "unconfirmed", "observed"] = "pending"
    order_view: int | None = None
    protected: bool = False
    readback: bool = False

    @property
    def verified(self) -> bool:
        return self.outcome == "observed" or (self.readback and self.outcome == "acknowledged")

    def snapshot(self) -> dict:
        return {"step": self.step, "operation": self.operation, "outcome": self.outcome}


@dataclass(slots=True, repr=False)
class Checklist:
    """User-authored outcome fragments. Evidence expires on the next turn or view."""

    titles: tuple[str, ...]
    statuses: tuple[str, ...]
    origins: tuple[int, ...] = ()
    checked: tuple[int, int, int] | None = None
    obsolete: bool = False
    result: Literal["done", "remaining", "unknown"] = "unknown"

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
    revision_pending: bool = False
    pending_answer: str = field(default="", repr=False)
    changes: list[tuple[str, str]] = field(default_factory=list)
    incomplete: bool = False
    parent: int | None = None
    bookmark: str | None = None
    handoff: bool = False
    fence: tuple[int, int, int | None] | None = None
    progress: list[Milestone] = field(default_factory=list)
    blocked: bool = False
    resume_blocked: bool = False
    resumed: bool = False
    guidance_only: bool = False
    read_only: bool = False
    checklist: Checklist | None = None
    plan: TaskPlan | None = None
    evidence: list[Evidence] = field(default_factory=list)
    focus: tuple[int, ...] = ()
    proof: Proof | None = None
    external: bool = False
    obsolete: bool = False
    priority: Priority = "normal"
    queued: bool = False
    queue_order: int | None = None
    dependencies: tuple[int, ...] = ()
    remaining: str = ""
    last_reviewed: int = 0
    order_check: tuple[int, int, int] | None = field(default=None, repr=False)
    recallable: bool = True

    @property
    def spec(self) -> TaskSpec:
        return TaskSpec(self.goal, tuple(self.changes))

    @property
    def needs_constraint_check(self) -> bool:
        # A detail or revision may restrict an action in any language. Never rely
        # on a separate constraint label being available at admission.
        return bool(self.changes or (self.plan and self.plan.constraints))

    @property
    def completion(self) -> Proof | None:
        if self.revision_pending or self.external or self.obsolete or self.receipt == "pending":
            return None
        if self.plan and self.plan.fragments:
            return (
                "visual"
                if self.plan.checked and self.plan.verdict == "done" and not self.verification_blocked
                else None
            )
        if self.checklist:
            if (
                self.checklist.result == "done"
                and self.checklist.checked
                and not self.verification_blocked
            ):
                return "checklist"
            return None
        if self.proof == "gesture":
            # A manual arrow may first acquire a play lease. The lease posts no
            # input, so its acknowledgement needs no intervening screen change.
            operations = tuple(step.operation for step in self.progress)
            if operations != ("play", "move") and not (
                len(operations) == 1
                and operations[0] in {"press", "click", "scroll", "key", "open", "drag", "move"}
            ):
                return None
            if any(step.outcome not in {"acknowledged", "observed"} for step in self.progress):
                return None
        elif self.proof in {"guidance", "response"} and self.progress:
            return None
        elif self.proof == "visual" and self.needs_review:
            return None
        return self.proof

    def record_evidence(self, key: ViewKey, *, background: bool) -> None:
        assert self.checklist
        self.record_results(key, self.checklist.statuses, background=background)

    def record_results(
        self, key: ViewKey, statuses: tuple[str, ...], *, background: bool = False
    ) -> None:
        for number, status in enumerate(statuses, 1):
            links = (
                ()
                if self.handoff or background
                else tuple(
                    m.number
                    for m in self.progress
                    if m.version == self.spec.version
                    and m.outcome == "observed"
                    and number in m.outcomes
                    and m.number > self.last_reviewed
                )
            )
            source = "manual" if self.handoff else "post_action" if links else "view"
            self.evidence.append(
                Evidence(self.spec.version, key, self.steps, number, status, source, links)
            )
        # A read-only retry must not evict the only proof of earlier input
        # order. Keep those links inside the same budget, in chronological order.
        excess = len(self.evidence) - 36
        if excess > 0 and self.plan and self.plan.ordered:
            kept = []
            for entry in self.evidence:
                if excess and not self._order_evidence(entry):
                    excess -= 1
                    continue
                kept.append(entry)
            self.evidence = kept
        del self.evidence[:-36]
        self.last_reviewed = self.proposals
        if self.plan:
            self.plan.review(statuses, self.proposals)
            self.plan.checked = key

    def _order_evidence(self, entry: Evidence) -> bool:
        return (
            entry.version == self.spec.version
            and entry.status == "visible"
            and entry.source == "post_action"
            and entry.milestones == (entry.outcome,)
        )

    def reviewed_prefix(self, frame: Frame) -> tuple[int, ...]:
        """Identify previously reviewed input order, never the current results."""
        if (
            not self.fence
            or frame.seq <= self.fence[1]
            or (
                self.fence[2] is not None
                and (frame.captured_at_ns is None or frame.captured_at_ns <= self.fence[2])
            )
            or frame.surface_seq > self.fence[1]
            or frame.incomplete_seq > self.fence[1]
            or not self.plan
            or not self.plan.ordered
            or (self.checklist and self.handoff)
            or self.plan.constraints
            or self.external
            or self.needs_review
            or self.changes
            or not self.progress
            or len(self.progress) != self.proposals
            or self.proposals >= len(self.checklist.titles if self.checklist else self.plan.fragments)
        ):
            return ()
        for i, step in enumerate(self.progress, 1):
            if (
                step.number != i
                or step.version != self.spec.version
                or step.outcomes != (i,)
                or step.operation not in {"click", "press"}
                or step.protected
                or step.outcome != "observed"
                or not any(e.outcome == i and self._order_evidence(e) for e in self.evidence)
            ):
                return ()
        return tuple(range(1, self.proposals + 1))

    def handoff_prefix(self, frame: Frame) -> tuple[int, ...]:
        """Only an audited sequence of assistant inputs before a final manual step."""
        if (
            not self.handoff
            or not self.fence
            or not self.checklist
            or not self.plan
            or not self.plan.ordered
            or self.plan.constraints
            or self.external
            or self.needs_review
            or not self.progress
            or len(self.progress) != self.proposals
            or self.proposals + 1 != len(self.checklist.titles)
        ):
            return ()
        for i, m in enumerate(self.progress, 1):
            if (
                m.number != i
                or m.version != self.spec.version
                or m.outcomes != (i,)
                or m.outcome != "observed"
                or m.order_view is None
                or frame.surface_seq > m.order_view
            ):
                return ()
        return tuple(range(1, self.proposals + 1))

    def choose_focus(self, focus: list[int] | None) -> None:
        self.focus = ()
        if self.checklist:
            pending = [
                i
                for i, status in enumerate(self.checklist.statuses, 1)
                if status not in {"visible", "retained"}
            ]
        elif self.plan:
            pending = [i for s in self.plan.stages if not s.verified for i in s.outcomes]
        else:
            if focus:
                raise Rejected("No tracked outcomes for this step.")
            return
        if focus:
            if len(set(focus)) != len(focus) or not set(focus) <= set(pending):
                raise Rejected("Choose distinct unfinished outcomes.")
            if self.plan and self.plan.ordered and focus != pending[:1]:
                raise Rejected("Address the next requested result in order.")
            self.focus = tuple(focus)
        elif self.plan:
            self.focus = next(
                (
                    tuple(i for i in s.outcomes if i in pending)
                    for s in self.plan.stages
                    if not s.verified
                ),
                (),
            )
        else:
            self.focus = tuple(pending[:1])

    @staticmethod
    def signature(action: dict) -> int:
        # Process-local replay guard only. Never retain or publish the action arguments.
        return hash(json.dumps(action, sort_keys=True, separators=(",", ":")))

    def check_revision(self) -> None:
        if self.revision_pending:
            raise Rejected(
                f"#{self.id} has an unconfirmed change. Restate the full correction with /revise TEXT."
            )

    def check_new_action(self, action: dict, frame: Frame | None) -> None:
        self.check_revision()
        if self.guidance_only or not self.target or self.target != surface(frame):
            raise Rejected("Return to the original foreground window before continuing.")
        if self.progress and self.signature(action) in {m.signature for m in self.progress}:
            raise Rejected(
                "This would repeat an earlier operation. Inspect the result and give a fresh instruction."
            )

    def propose(self, action: dict, protected: bool) -> None:
        if self.checklist:
            self.checklist.invalidate()
        self.proof = None
        if self.plan:
            self.plan.checked = None
        op = action["op"]
        self.proposals += 1
        stage = (
            next((s.id for s in self.plan.stages if set(self.focus) <= set(s.outcomes)), None)
            if self.plan and self.focus
            else None
        )
        self.pending = Milestone(
            self.steps,
            op,
            self.signature(action),
            self.proposals,
            self.spec.version,
            self.focus,
            stage,
            protected=protected,
        )
        if self.order_check:
            step, signature, seq = self.order_check
            if step == self.steps and signature == self.pending.signature:
                self.pending.order_view = seq
            self.order_check = None

    @property
    def receipt(self) -> ReceiptState:
        if self.pending:
            return "pending"
        if not self.progress:
            return "none"
        return "unconfirmed" if self.progress[-1].outcome == "unconfirmed" else "acknowledged"

    def acknowledge(self, ok: bool, *, not_delivered: bool = False) -> None:
        # Refused preflight consumes one proposal without displacing earlier evidence.
        pending, self.pending = self.pending, None
        if not pending or (not_delivered and not ok):
            return
        op, protected = pending.operation, pending.protected
        pending.outcome = "acknowledged" if ok else "unconfirmed"
        self.external |= protected or op in {"send", "send_visible"}
        # Never let an older, unresolved effect disappear when the journal rolls over.
        if self.progress and not self.progress[-1].verified:
            self.blocked = True
        # Observed gestures can be checked visually without authorizing a restart.
        self.resume_blocked |= op in {"key", "canvas_text", "drag", "style_text"}
        self.blocked |= protected or op not in {
            "key",
            "canvas_text",
            "drag",
            "press",
            "click",
            "scroll",
            "select_text",
            "style_text",
            "open",
            "search",
            "insert",
            "fill",
            "type",
        }
        self.progress.append(pending)
        del self.progress[:-12]

    def confirm_text(self, operation: str) -> None:
        """A native readback verifies this step without claiming a visible pixel change."""
        if self.progress and not self.pending:
            last = self.progress[-1]
            if (
                last.operation == operation
                and operation in {"select_text", "style_text"}
                and last.outcome == "acknowledged"
            ):
                last.readback = True

    def observed(self) -> None:
        if self.progress and self.progress[-1].outcome == "acknowledged":
            self.progress[-1].outcome = "observed"

    @property
    def needs_review(self) -> bool:
        return self.resume_blocked or self.verification_blocked

    @property
    def verification_blocked(self) -> bool:
        return (
            self.revision_pending
            or self.pending is not None
            or self.blocked
            or self.obsolete
            or bool(self.checklist and self.checklist.obsolete)
            or bool(self.progress and not self.progress[-1].verified)
        )

    def interrupt_at(self, epoch: int, frame: Frame | None, manual: bool) -> None:
        if self.checklist:
            self.checklist.invalidate()
        self.proof = None
        if self.plan:
            self.plan.checked = None
        self.order_check = None
        self.handoff |= manual
        self.fence = (epoch, frame.seq, frame.captured_at_ns) if frame else None

    def fresh(self, epoch: int, frame: Frame) -> bool:
        if not self.fence or epoch != self.fence[0]:
            return True
        _, seq, captured = self.fence
        if not self.handoff:
            return frame.seq > seq
        return frame.seq > seq and (
            captured is None or frame.captured_at_ns is not None and frame.captured_at_ns > captured
        )

    @property
    def revision(self) -> str:
        return self.spec.revision

    @property
    def supplements(self) -> list[str]:
        return [value for kind, value in self.changes if kind == "detail"]

    def amend(self, revision: str, supplement: str, *, constraint: str = "") -> None:
        updates = [
            (k, v)
            for k, v in (("revision", revision), ("detail", supplement), ("constraint", constraint))
            if v
        ]
        if len(self.changes) + len(updates) > 8:
            raise Rejected("Task update limit reached. Restate the full goal with /new TEXT.")
        if not updates:
            return
        self.proof = None
        self.focus = ()
        self.order_check = None
        self.changes.extend(updates)
        if revision:
            self.pending_answer = ""
        if revision or constraint:
            self.summary = ""
            self.obsolete = False
            self.checklist = None
            self.plan = None
        elif self.plan and self.plan.fragments:
            self.plan.review(("unchecked",) * len(self.plan.fragments), self.proposals)
            self.plan.checked = None
            self.plan.reflect("requirements updated")
        elif self.checklist:
            self.checklist.invalidate()
            self.checklist.statuses = ("unchecked",) * len(self.checklist.titles)
            if self.plan:
                self.plan.review(self.checklist.statuses, self.proposals)
                self.plan.reflect("requirements updated")

    def set_phases(self, titles: list[str]) -> None:
        self.install_plan(titles, phases=True)

    def set_subgoals(self, titles: list[str], groups: list[list[int]] | None = None) -> None:
        self.install_plan(titles, groups=groups)

    def install_plan(
        self,
        titles: list[str],
        *,
        groups: list[list[int]] | None = None,
        phases: bool = False,
        constraints: list[str] | None = None,
        ordered: bool = False,
        reviewed: TaskSpec | None = None,
    ) -> None:
        if self.checklist or self.plan:
            raise Rejected("Review the existing outcomes before changing the task.")
        parts = tuple(title.strip() for title in titles)
        limits = tuple(c.strip() for c in constraints or ())
        if not parts or not all(parts + limits) or len(set(parts + limits)) != len(parts + limits):
            raise Rejected("The proposed outcomes do not match the request. Please clarify.")
        spec = self.spec
        if reviewed and reviewed != spec:
            raise Rejected("The task changed during review.")
        origins = spec.locate(parts, across_revisions=bool(reviewed))
        spec.locate(limits, across_revisions=bool(reviewed))
        if len(parts) == 1 and groups == [[1]]:
            groups = None
        if (phases or groups) and len(parts) < 2:
            raise Rejected("Stages require multiple requested outcomes.")
        if len(parts) > 1 or limits or ordered:
            plan = TaskPlan.build(len(parts), groups)
            if ordered and any(stage.outcomes != (stage.id,) for stage in plan.stages):
                raise Rejected("Keep ordered outcomes in separate stages in request order.")
            plan.ordered, plan.constraints, plan.origins = ordered, limits, origins
            if phases:
                plan.fragments = parts
            self.plan = plan
        if not phases:
            self.checklist = Checklist(parts, ("unchecked",) * len(parts), origins)

    def requirements(self) -> dict:
        return self.spec.requirements()

    def context(self) -> dict:
        return {
            "goal": self.goal,
            **self.requirements(),
            "progress": [m.snapshot() for m in self.progress],
            "manual_handoff": self.handoff,
            **({"remaining_guidance": self.remaining} if self.remaining else {}),
            **({"task_plan": self.plan.context()} if self.plan else {}),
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
        if self.revision_pending:
            title += " · unconfirmed change, use /revise TEXT"
        if self.queued:
            title += f" · queued ({self.priority})"
        elif self.priority != "normal":
            title += f" · {self.priority}"
        if self.dependencies:
            title += " · after " + ", ".join(f"#{n}" for n in self.dependencies)
        if self.obsolete or self.checklist and self.checklist.obsolete:
            title += " · Goal may no longer apply. Review or cancel."
        if self.checklist:
            states = self.checklist.statuses
            title += f" · {states.count('visible')}/{len(states)} visible at last check"
            if details:
                for row in self.checklist.snapshot():
                    title += f"\n{row['status']} · {' '.join(row['title'].split())}"
        if details:
            title += f"\nRequirements v{self.spec.version}"
            if self.guidance_only:
                title += " · guidance only"
            if self.remaining:
                title += f"\nRemaining guidance · {self.remaining}"
            if self.completion:
                title += f" · verified by {self.completion}"
            elif self.external:
                title += " · external effect unverified"
            elif self.status == "review":
                title += " · result unverified"
            if self.plan:
                title += f"\nPlan v{self.plan.generation} · {self.plan.reason}"
                if self.plan.history:
                    title += "\nChanges · " + " → ".join(self.plan.history)
                for stage in self.plan.stages:
                    if self.plan.fragments:
                        title += f"\n{self.plan.fragments[stage.id - 1]}"
                    status = "visible" if stage.visible else "pending"
                    if stage.retained:
                        status = "retained"
                    title += (
                        f"\nStage {stage.id} · outcomes {', '.join(map(str, stage.outcomes))} · {status}"
                    )
            for m in self.progress:
                title += f"\nv{m.version} step {m.step} · M{m.number} {m.operation} {m.outcome}"
                if m.outcomes:
                    title += " · " + ", ".join(f"G{i}" for i in m.outcomes)
            for e in self.evidence[-6:]:
                title += f"\nv{e.version} view {e.view[1]} · G{e.outcome} {e.status} · {e.source}"
                if e.milestones:
                    title += " " + ", ".join(f"M{i}" for i in e.milestones)
            for kind, text in self.changes:
                title += f"\n{kind} · {' '.join(text.split())[:120]}"
        return title


class TaskBook:
    """One foreground owner and bounded, independently addressable reminders."""

    def __init__(self):
        self.timeline = Timeline()
        self.generation = 0
        self.records: dict[int, Task] = {}
        self.current: Task | None = None
        self.interrupted: Task | None = None
        self._serial = 0
        self.watch_serial = 0
        self.automatic = False
        self.offered: int | None = None

    def clear(self) -> None:
        self.generation += 1
        self.timeline.clear()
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
            item = self.save_guidance(note.goal, None)
            item.bookmark = note.key
            item.amend("", note.constraints.strip())
            item.remaining = note.remaining.strip()
            item.priority = note.priority
            item.steps, item.proposals = note.steps, note.proposals
            keys.add(note.key)

    def save_guidance(self, goal: str, frame: Frame | None) -> Task:
        item = self.create(goal, frame, recallable=False)
        item.status = "paused"
        item.guidance_only = True
        return item

    def insert(
        self, state: Conversation, text: str, frame: Frame | None, *, paused_parent: int | None = None
    ) -> Task:
        self.capacity()
        parent = self.current or self.interrupted
        if paused_parent is not None:
            detached = self.records.get(paused_parent)
            if parent or not detached or detached.queued or detached.status not in {"paused", "review"}:
                raise Rejected("The paused task changed before insertion.")
            parent = detached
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

    def focus(self) -> Task | None:
        if self.current or self.interrupted:
            return self.current or self.interrupted
        candidates = [
            t for t in self.records.values() if t.status in {"paused", "review"} and not t.queued
        ]
        return candidates[0] if len(candidates) == 1 else None

    def intent_context(self) -> dict | None:
        item = self.focus()
        if not item and any(
            not t.queued and t.status in {"paused", "review"} for t in self.records.values()
        ):
            return {"ambiguous": True}
        if not item or item.bookmark:
            return None
        return {
            "goal": item.goal[:500],
            "revision": item.revision[:500],
            "manual_handoff": item.handoff,
            "changes": [{kind: text[:200]} for kind, text in item.changes],
            "status": item.status,
        }

    def capacity(self) -> int | None:
        if len(self.records) < TASK_LIMIT:
            return None
        protected = {
            n
            for t in self.records.values()
            if t.status not in TERMINAL
            for n in (*t.dependencies, t.parent)
        }
        for t in self.records.values():
            if t.status in TERMINAL and t.id not in protected:
                return t.id
        raise Rejected("Task book full. Cancel an unfinished task or clear a dependency first.")

    def schedule(self, item: Task, dependencies: tuple[int, ...]) -> None:
        if not item.queued or len(set(dependencies)) != len(dependencies):
            raise Rejected("Choose a queued task and distinct prerequisites.")
        pending = list(dependencies)
        seen = set()
        while pending:
            n = pending.pop()
            if n == item.id:
                raise Rejected("Task dependencies cannot form a cycle.")
            if n not in self.records:
                raise Rejected("Unknown prerequisite.")
            if n not in seen:
                seen.add(n)
                if self.records[n].status not in TERMINAL:
                    pending.extend(self.records[n].dependencies)
        item.dependencies = dependencies

    def blockers(self, item: Task) -> str:
        return ", ".join(
            f"#{n} {self.records[n].status if n in self.records else 'missing'}"
            for n in item.dependencies
            if n not in self.records or self.records[n].status != "finished"
        )

    def reposition(self, item: Task, position: Literal["first", "last"]) -> None:
        if not item.queued:
            raise Rejected("Choose a queued task.")
        queue = sorted(
            (t for t in self.records.values() if t.queued and t is not item),
            key=lambda t: t.queue_order if t.queue_order is not None else t.id,
        )
        queue.insert(0 if position == "first" else len(queue), item)
        for rank, task in enumerate(queue):
            task.queue_order = rank

    def next_ready(self, frame: Frame | None) -> Task:
        ready = [
            t
            for t in self.records.values()
            if t.queued
            and not t.needs_review
            and t.status == "paused"
            and not self.blockers(t)
            and t.target
            and t.target == surface(frame)
        ]
        if not ready:
            raise Rejected("No queued task is ready in this window. Use /tasks to check prerequisites.")
        return min(
            ready,
            key=lambda t: (
                PRIORITIES.index(t.priority),
                t.queue_order if t.queue_order is not None else t.id,
            ),
        )

    def create(self, goal: str, frame: Frame | None, *, watch=False, recallable=True) -> Task:
        if oldest := self.capacity():
            self.timeline.discard(oldest)
            del self.records[oldest]
        self._serial += 1
        item = Task(self._serial, goal, "watching" if watch else "running", surface(frame))
        self.records[item.id] = item
        item.recallable = recallable
        self.timeline.record(item, "request", goal)
        if watch:
            self.watch_serial = item.id
        return item

    def amend(self, item: Task, revision="", detail="", *, constraint="") -> None:
        before = len(item.changes)
        item.amend(revision, detail, constraint=constraint)
        for kind, text in item.changes[before:]:
            self.timeline.record(item, kind, text)

    def interrupt(self, state: Conversation, epoch: int, frame: Frame | None, *, manual: bool) -> None:
        task = self.current
        if manual:
            # A second physical edit retires evidence even for a detached handback.
            for item in self.records.values():
                if item.status in {"paused", "review"} and (item.handoff or item is self.interrupted):
                    item.interrupt_at(epoch, frame, True)
                    self.timeline.record(item, "takeover")
        if task and (task.status == "running" or manual and task.status == "waiting"):
            task.interrupt_at(epoch, frame, manual)
            self.timeline.record(task, "takeover" if manual else "interrupted")
            task.checkpoint(state)
            if task.bookmark:
                state.clear_memory()
                state.clarification = None
            task.status = "review" if task.needs_review else "paused"
            self.interrupted = task
            self.current = None

    def detach(self, state: Conversation) -> None:
        self.generation += 1
        if active := self.current or self.interrupted:
            self.timeline.record(active, "detached")
        if self.current:
            self.current.status = "review" if self.current.needs_review else "paused"
            self.current = None
        self.interrupted = None
        # Drop task-local references without discarding visible annotations or preferences.
        state.destination = state.delegation = ""
        state.play_until = 0
        state.task_window = state.insertion = state.clarification = None
        state.clear_memory()

    def begin(self, text: str, frame: Frame | None, *, recallable=True) -> Task:
        if self.current is None:
            self.capacity()
        self.offered = None
        self.interrupted = None
        if self.current is None:
            self.generation += 1
            self.current = self.create(text, frame, recallable=recallable)
        elif self.current.status != "running":
            self.current.recallable &= recallable
            self.amend(self.current, "", text)
            self.current.status = "running"
        return self.current

    def activate(self, item: Task, state: Conversation, frame: Frame | None, *, guidance: bool) -> dict:
        """Rebind a reviewed task. Preserve handoff in the first planning context only."""
        item.check_revision()
        if blocked := self.blockers(item):
            raise Rejected(f"Waiting for {blocked}.")
        self.detach(state)
        item.queued = False
        if item.plan:
            item.plan.reflect("resumed")
        self.offered = None
        self.current = item
        self.timeline.record(item, "resumed")
        if item.bookmark:
            item.target = surface(frame)
        item.resumed = True
        item.guidance_only |= guidance
        item.incomplete = False
        item.status = "running"
        state.summarize(item.summary)
        context = item.context()
        item.handoff = False
        return context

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
        elif not item.completion or self.blockers(item):
            item.status = "review"
        else:
            item.status = "finished"
        self.current = None
        self.generation += 1
        self.timeline.record(item, item.status)
        if item.bookmark:
            state.clear_memory()
            state.clarification = None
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

    def complete_observed(self, task: Task) -> None:
        if (
            task.status not in {"paused", "review"}
            or task.needs_review
            or not task.checklist
            or task.queued
            or self.blockers(task)
            or task.completion != "checklist"
        ):
            raise Rejected("Task completion needs current visual evidence.")
        task.status = "finished"
        self.timeline.record(task, "finished")
        if task is self.interrupted:
            self.interrupted = None
        if self.offered == task.id:
            self.offered = None

    def pending_checks(self, epoch: int, frame: Frame, paint: int) -> list[Task]:
        # A heartbeat or new reminder must not re-evaluate a disputed image.
        eligible = [
            task
            for task in reversed(self.records.values())
            if task.status in {"paused", "review"}
            and not task.queued
            and not self.blockers(task)
            and task.checklist
            and not (task.plan and task.plan.needs_history)
            and task.target == surface(frame)
            and (not task.checklist.checked or task.checklist.checked[1] != paint)
            and (not task.fence or task.fence[0] == epoch and task.fence[1] < paint)
            and task.fresh(epoch, frame)
            and not (
                task.needs_review or task.bookmark or task.question or task.handoff or task.guidance_only
            )
        ]

        # Prefer older observations. Keep complete requests together and never truncate constraints.
        eligible.sort(
            key=lambda t: (
                t.checklist.checked[1] if t.checklist.checked else -1,
                PRIORITIES.index(t.priority),
            )
        )
        selected = []
        budget = 12000
        for task in eligible:
            size = len(task.goal) + sum(len(text) for _, text in task.changes)
            if size <= budget:
                selected.append(task)
                budget -= size
                if len(selected) == 4:
                    break
        return selected

    def watches(self, frame: Frame) -> list[Task]:
        return [
            t for t in self.records.values() if t.status == "watching" and t.target == surface(frame)
        ]

    def cancel(self, item: Task, state: Conversation) -> None:
        if item is self.current or item is self.interrupted:
            self.detach(state)
        if item.id == self.offered:
            self.offered = None
        item.queued = False
        item.status = "cancelled"
        self.timeline.discard(item.id)

    def complete_watch(self, item: Task) -> bool:
        if self.records.get(item.id) is not item or item.status != "watching":
            return False
        item.status = "finished"
        self.timeline.record(item, "finished")
        return True

    def stop_watches(self) -> None:
        for item in self.records.values():
            if item.status == "watching":
                self.timeline.discard(item.id)
                item.status = "cancelled"
