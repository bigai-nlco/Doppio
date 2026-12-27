"""A committed utterance may describe several goals, but grants no desktop authority."""

import json
import re
from copy import deepcopy
from dataclasses import dataclass
from enum import StrEnum
from typing import Literal, Self

from pydantic import BaseModel, ConfigDict, Field, model_validator

from .decisions import Rejected
from .tasks import TASK_LIMIT, TERMINAL, TaskBook


class Interruption(StrEnum):
    """Relationship to the active turn. Only INTERRUPT routes a replacement request."""

    INTERRUPT = "interrupt"
    BACKCHANNEL = "backchannel"
    BACKGROUND = "background"
    MUTE = "mute"
    SILENT = "silent"
    PROGRESS = "progress"
    LIST = "list"


Kind = Literal[
    "reply",
    "ask_screen",
    "query_tasks",
    "guide",
    "create_task",
    "watch_task",
    "revise_task",
    "supplement_task",
    "update_constraint",
    "pause_task",
    "resume_task",
    "cancel_task",
    "handback_task",
    "reschedule_task",
    "answer",
    "dictate",
    "set_mode",
    "stop_session",
]
UPDATE = {"revise_task", "supplement_task", "update_constraint"}
TARGETED = UPDATE | {"pause_task", "resume_task", "cancel_task", "handback_task", "reschedule_task"}
READ = {"reply", "ask_screen", "query_tasks", "guide"}


def list_position(mention: str) -> int | None:
    """Read a quoted position, never a task ID. Unrecognized ordinals need clarification."""
    english = (
        "first second third fourth fifth sixth seventh eighth ninth tenth eleventh "
        "twelfth thirteenth fourteenth fifteenth sixteenth"
    ).split()
    chinese = "一 二 三 四 五 六 七 八 九 十 十一 十二 十三 十四 十五 十六".split()
    word = mention.strip().casefold()
    if word.startswith("第") and word.endswith(("个", "项", "条", "件", "位")):
        word = word[:-1]
    for n, (en, zh) in enumerate(zip(english, chinese, strict=True), 1):
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n, "th")
        if word in {en, f"{n}{suffix}", f"第{zh}", f"第{n}"}:
            return n
    return None


class Intent(BaseModel):
    """The model can quote the user and suggest a relation, never supply a task or action ID."""

    model_config = ConfigDict(extra="forbid", strict=True, frozen=True, hide_input_in_errors=True)
    kind: Kind
    text: str = Field(min_length=1, max_length=5000, repr=False)
    reference: Literal["focus", "name", "number", "unknown", "previous", "listed", "recent"] | None = (
        None
    )
    mention: str | None = Field(default=None, min_length=1, max_length=200, repr=False)
    view: Literal["list", "progress", "detail"] | None = None
    scope: Literal["visible", "recent", "document"] | None = None
    form: Literal["explain", "point", "both"] | None = None
    answer_type: Literal["value", "select", "confirm", "reject"] | None = None
    mode: (
        Literal["mute", "mute_turn", "unmute", "guide", "takeover", "dictate", "end_dictation"] | None
    ) = None
    schedule: Literal["now", "insert", "queue", "switch"] | None = None
    position: Literal["first", "last"] | None = None
    literal: str | None = Field(default=None, min_length=1, max_length=5000, repr=False)
    choice: int | None = Field(default=None, ge=1)
    after_watch: bool = False
    after_previous: bool = False
    priority: Literal["high", "normal", "low"] | None = None
    after: str | None = Field(default=None, min_length=1, max_length=200, repr=False)
    constraint: str | None = Field(default=None, min_length=1, max_length=1000, repr=False)
    proceed: bool | None = None
    ask_first: str | None = Field(default=None, min_length=1, max_length=500, repr=False)

    @model_validator(mode="after")
    def compatible(self) -> Self:
        k = self.kind
        allowed = {
            "ask_first": {"create_task"},
            "reference": TARGETED | {"query_tasks"},
            "mention": TARGETED | {"query_tasks"},
            "position": {"create_task", "reschedule_task"},
            "literal": {"dictate"},
            "view": {"query_tasks"},
            "scope": {"ask_screen"},
            "form": {"guide"},
            "answer_type": {"answer"},
            "mode": {"set_mode"},
            "schedule": {"create_task", "resume_task", "reschedule_task"},
            "priority": {"create_task", "reschedule_task"},
            "after": {"create_task", "reschedule_task"},
            "constraint": {"create_task", "resume_task", *UPDATE},
            "proceed": {"handback_task"},
        }
        if not self.text.strip() or any(
            getattr(self, key) is not None and k not in kinds for key, kinds in allowed.items()
        ):
            raise ValueError("Unexpected intent parameters")
        if self.ask_first is not None and (not self.ask_first.strip() or self.schedule != "now"):
            raise ValueError("A question requires one immediate dialogue turn")
        if self.choice is not None and (k != "answer" or self.answer_type != "select"):
            raise ValueError("Only a selection can identify an option")
        if (self.after_watch or self.after_previous) and (
            k != "create_task"
            or self.schedule != "queue"
            or self.after
            or (self.after_previous and self.after_watch)
        ):
            raise ValueError("Expected a dependent queued task")
        if (k == "set_mode" and not self.mode) or (k == "answer" and not self.answer_type):
            raise ValueError("Missing intent argument")
        if any(
            s is not None and (not s.strip() or s not in self.text)
            for s in (self.mention, self.constraint, self.after, self.literal)
        ):
            raise ValueError("Not a verbatim reference")
        for value in (self.mention, self.after):
            if (
                value
                and value.startswith("#")
                and (
                    not re.fullmatch(r"#[0-9]{1,12}", value)
                    or not re.search(re.escape(value) + r"(?![0-9])", self.text)
                )
            ):
                raise ValueError("Invalid task number")
        if self.reference == "number" and not (self.mention or "").startswith("#"):
            raise ValueError("Expected an explicit task number")
        if bool(self.mention) != (self.reference in {"name", "number", "listed"}):
            raise ValueError("Missing reference evidence")
        if self.reference == "listed" and not re.search(
            r"(?<![a-zA-Z0-9-])" + re.escape(self.mention) + r"(?![a-zA-Z0-9一二三四五六七八九十])",
            self.text,
        ):
            raise ValueError("Partial ordinal")
        if self.schedule and (self.schedule == "switch") != (k == "resume_task"):
            raise ValueError("Invalid scheduling request")
        if k == "reschedule_task" and (
            self.schedule or not (self.priority or self.after or self.position)
        ):
            raise ValueError("Expected priority or dependency")
        if (
            k == "create_task"
            and (self.after or self.priority or self.position)
            and self.schedule != "queue"
        ):
            raise ValueError("Only queued goals have priority and dependencies")
        return self


class InvalidIntentFormat(Rejected):
    """No usable structured operation was supplied."""


class Interpretation(BaseModel):
    model_config = ConfigDict(extra="forbid", strict=True, hide_input_in_errors=True)
    intents: list[Intent] = Field(max_length=8)
    resolution: Literal["resolved", "no_request", "needs_clarification"] = "resolved"

    @staticmethod
    def mentions_amendment(raw: str) -> bool:
        """An invalid response can inhibit a resume, never identify a task or supply an edit."""
        try:
            data = json.loads(raw)
        except (ValueError, TypeError, RecursionError):
            return False
        if not isinstance(data, dict):
            return False
        entries = data.get("intents", [])
        operations = [data.get("single")]
        if isinstance(entries, list):
            operations.extend(entries)
        return any(
            isinstance(op, dict) and isinstance(op.get("kind"), str) and op["kind"] in UPDATE
            for op in operations
        )

    @classmethod
    def parse(cls, raw: str, text: str) -> Self:
        try:
            payload = json.loads(raw)
            if payload is None or payload == {}:
                raise InvalidIntentFormat("Invalid intent response. No changes made.")
            # The explicit single-operation form references the entire committed input.
            # Never infer a missing segment in a list or replace a conflicting quote.
            if isinstance(payload, dict) and payload.keys() == {"single"}:
                op = payload["single"]
                if not isinstance(op, dict) or ("text" in op and op["text"] != text):
                    raise ValueError("Invalid single operation")
                payload = {"intents": [dict(op, text=text)]}
            draft = cls.model_validate(payload)
        except json.JSONDecodeError:
            raise InvalidIntentFormat("Invalid intent response. No changes made.") from None
        except (ValueError, TypeError, RecursionError):
            raise Rejected("Invalid intent response. No changes made.") from None
        if draft.resolution == "no_request":
            if draft.intents:
                raise Rejected("Inconsistent intent response.")
        elif draft.intents:
            # Require lossless segmentation including negatives, connectors and quoted material.
            if "".join(i.text for i in draft.intents) != text:
                # A provider may trim whitespace at clause boundaries. Restore only
                # these exact separators from the input, never words or punctuation.
                remaining = text
                aligned = []
                for i, op in enumerate(draft.intents):
                    gap = 0
                    if i and not remaining.startswith(op.text):
                        gap = len(remaining) - len(remaining.lstrip(" \t"))
                    if not remaining.startswith(op.text, gap):
                        raise Rejected("The intent segments did not cover the complete input.")
                    end = gap + len(op.text)
                    aligned.append(op.model_copy(update={"text": remaining[:end]}))
                    remaining = remaining[end:]
                if remaining:
                    raise Rejected("The intent segments did not cover the complete input.")
                draft.intents = aligned
        elif draft.resolution == "resolved":
            raise Rejected("Missing intent.")
        return draft


@dataclass(frozen=True, slots=True, repr=False)
class Snapshot:
    epoch: int
    turn: int
    signature: tuple
    question: object
    question_id: int
    entries: tuple[tuple[int, str, str], ...]
    focus: int | None
    listed: tuple[int, ...] = ()
    recent: int | None = None
    saved_ids: frozenset[int] = frozenset()

    @classmethod
    def capture(cls, book: TaskBook, epoch: int, turn: int, question: object, *, preview=False):
        def status(task):
            if preview and task is book.current and task.status == "running":
                return "review" if task.needs_review else "paused"
            return task.status

        focus = book.focus()
        entries = tuple(
            (t.id, t.goal, status(t)) for t in book.records.values() if t.status not in TERMINAL
        )
        signature = tuple(
            (
                t.id,
                status(t),
                t.spec.version,
                t.queued,
                t.dependencies,
                t.priority,
                t.queue_order,
                t.handoff,
                t.receipt,
                t.target,
                t.needs_review,
                t.revision_pending,
                t.parent,
                t.obsolete,
                t.question and id(t.question),
            )
            for t in book.records.values()
        )
        return cls(
            epoch,
            turn,
            signature,
            deepcopy(question),
            id(question),
            entries,
            focus.id if focus else None,
            saved_ids=frozenset(t.id for t in book.records.values() if t.bookmark),
        )

    def compatible(self, other: "Snapshot") -> bool:
        return self.same_tasks(other) and self.listed == other.listed and self.recent == other.recent

    def same_tasks(self, other: "Snapshot") -> bool:
        return (
            self.epoch == other.epoch
            and self.signature == other.signature
            and self.focus == other.focus
            and self.question_id == other.question_id
            and self.question == other.question
            and self.entries == other.entries
            and self.saved_ids == other.saved_ids
        )

    def matches(self, phrase: str) -> tuple[int, ...]:
        if re.fullmatch(r"#[0-9]+", phrase):
            return tuple(n for n, _, _ in self.entries if str(n) == phrase[1:])
        return tuple(n for n, goal, _ in self.entries if phrase.strip().casefold() in goal.casefold())

    def model_entries(self) -> tuple[tuple[int, str, str], ...]:
        """Keep stable local IDs and ordering without exposing saved note contents."""
        return tuple(
            (n, "" if n in self.saved_ids else goal[:500], status) for n, goal, status in self.entries
        )

    def context(self) -> dict:
        return {
            "tasks": [{"id": n, "goal": g, "status": s} for n, g, s in self.model_entries()],
            "focus": self.focus,
            "listed_order": list(self.listed),
            "recent_target": self.recent,
            "epoch": self.epoch,
            "turn": self.turn,
            "question": self.question,
        }


@dataclass(frozen=True, slots=True, repr=False)
class Bound:
    intent: Intent
    target: int | None = None
    dependency: int | None = None
    basis: str | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Missing:
    index: int
    field: Literal["target", "dependency", "schedule"]
    candidates: tuple[int, ...]


@dataclass(frozen=True, slots=True, repr=False)
class Turn:
    snapshot: Snapshot
    intents: tuple[Bound, ...]
    resolution: Literal["resolved", "needs_clarification", "no_request"]
    missing: tuple[Missing, ...] = ()
    legacy: str | None = None
    held_revisions: frozenset[int] = frozenset()

    @classmethod
    def bind(
        cls, draft: Interpretation, snapshot: Snapshot, choices: dict[tuple[int, str], int] | None = None
    ):
        bound = []
        missing = []
        available = tuple(n for n, _, _ in snapshot.entries)
        for index, item in enumerate(draft.intents):
            if (
                item.kind == "watch_task"
                and index + 1 < len(draft.intents)
                and not (index + 2 == len(draft.intents) and draft.intents[index + 1].after_watch)
            ):
                raise Rejected("Only a dependent queued goal may follow a reminder.")
            if item.after_previous and (
                not bound
                or bound[-1].intent.kind
                not in {
                    "create_task",
                    "resume_task",
                    "revise_task",
                    "supplement_task",
                    "update_constraint",
                    "reschedule_task",
                }
            ):
                raise Rejected("A dependent goal needs a preceding task.")
            target = dependency = None
            basis = item.reference
            if item.kind == "create_task" and (
                not item.schedule or (snapshot.question and item.schedule == "now")
            ):
                selected = (choices or {}).get((index, "schedule"))
                if selected in (1, 2):
                    action = "insert" if snapshot.question or snapshot.focus is not None else "now"
                    item = item.model_copy(update={"schedule": action if selected == 1 else "queue"})
                else:
                    missing.append(Missing(index, "schedule", (1, 2)))
            if (
                item.kind in TARGETED
                or item.reference
                or (item.kind == "query_tasks" and item.view == "detail")
            ):
                candidates = ()
                if (
                    item.reference == "number"
                    and item.mention
                    and re.fullmatch(r"#[0-9]+", item.mention)
                ):
                    candidates = snapshot.matches(item.mention)
                elif item.reference == "name" and item.mention:
                    candidates = snapshot.matches(item.mention)
                elif item.reference == "listed" and item.mention:
                    rank = list_position(item.mention)
                    if rank and rank <= min(len(snapshot.listed), TASK_LIMIT):
                        number = snapshot.listed[rank - 1]
                        if number in available:
                            candidates = (number,)
                elif item.reference == "recent" and snapshot.recent in available:
                    candidates = (snapshot.recent,)
                elif item.reference == "focus" and snapshot.focus is not None:
                    candidates = (snapshot.focus,)
                elif item.reference == "previous" and bound and bound[-1].target:
                    candidates = (bound[-1].target,)
                numbers = set(re.findall(r"#[0-9]+", item.text))
                numbers.discard(item.after)
                if numbers and (len(candidates) != 1 or numbers != {f"#{candidates[0]}"}):
                    candidates = ()
                if len(candidates) == 1:
                    target = candidates[0]
                elif (index, "target") in (choices or {}):
                    target = choices[index, "target"]
                    basis = "selection"
                else:
                    missing.append(Missing(index, "target", candidates or available))
            if item.after:
                candidates = snapshot.matches(item.after)
                if len(candidates) == 1:
                    dependency = candidates[0]
                elif (index, "dependency") in (choices or {}):
                    dependency = choices[index, "dependency"]
                else:
                    missing.append(Missing(index, "dependency", candidates or available))
            bound.append(Bound(item, target, dependency, basis))
        resolution = "needs_clarification" if missing else ("resolved" if choices else draft.resolution)
        return cls(snapshot, tuple(bound), resolution, tuple(missing))
