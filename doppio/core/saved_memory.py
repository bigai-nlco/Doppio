"""Explicit local consent for notes, optional learning and advisory workflow recall."""

import secrets
import time
from dataclasses import dataclass
from hashlib import sha256
from typing import Protocol

from ..domain.context import Frame
from ..domain.saved_memory import (
    MAX_ACTIVE,
    MAX_HINTS,
    PHASES,
    Extraction,
    Hint,
    HintBook,
    Phase,
    missing_qualifier,
    normalized,
    terms,
    topic_terms,
)
from ..domain.tasks import Task, surface
from .workflow_feedback import WorkflowFeedback, WorkflowUse, context_key


class DuplicateHint(ValueError):
    pass


class HintStore(Protocol):
    def load(self) -> HintBook: ...
    def replace(self, previous: HintBook, updated: HintBook) -> None: ...


def audience_id(*identities: str) -> str:
    return sha256("\0".join(identities).encode()).hexdigest()


HELP = (
    "/memory save preference global|app TEXT · /memory save experience app TEXT\n"
    "/memory list · show ID · find WORDS · audit · edit ID TEXT · topic ID WORDS · delete ID\n"
    "/memory correct ID TEXT previews a replacement. expire ID DAYS|never sets retention. "
    "resolve ID keeps that entry enabled and disables its conflicting peers.\n"
    "/memory feedback shows verified phase comparisons in this app. reset ID clears session feedback.\n"
    "/memory enable ID shares with reasoning and decision services for questions. "
    "Use disable ID to stop sharing. reuse ID also allows verified workflow categories in planning.\n"
    "/memory route ID shares matching categories for intent. /memory consult ID permits "
    "a same-app workflow lookup after reuse, including phases for text reply review. "
    "Enable again to reset extra permissions.\n"
    "/memory learn on|off · pending · accept CODE · reject CODE. Use /memory before each command. "
    "Do not save secrets."
)


@dataclass(slots=True, repr=False)
class Candidate:
    item: Hint
    before: bytes
    until: float
    code: str = ""


def _expiry(note: Hint) -> str:
    if note.expires is None:
        return "no expiry"
    return time.strftime("%Y-%m-%d %H:%M UTC", time.gmtime(note.expires))


def _audit(book: HintBook, audience: str) -> str:
    """Local metadata only. Never include note text, topics or service identities."""
    active = sum(bool(h.audience) for h in book.items)
    lines = [f"Saved {len(book.items)}/{MAX_HINTS} · enabled {active}/{MAX_ACTIVE}"]
    for group in book.conflicts(audience):
        lines.append("Conflict · withheld · " + ", ".join(f"#{i}" for i in group))
    if len(lines) > 1:
        lines.append(
            "Use /memory show ID to compare. /memory resolve ID keeps only that one enabled in its group."
        )
    else:
        lines.append("No conflicting topics for the current services.")
    soon = time.time() + 7 * 86400
    due = sorted((h for h in book.items if h.expires and h.expires <= soon), key=lambda h: h.expires)
    if due:
        lines.append("Expiring within 7 days")
        lines.extend(f"#{h.id} · {_expiry(h)}" for h in due)
    return "\n".join(lines)


def verified_phases(task: Task) -> list[Phase]:
    """Do not learn from a receipt, manual work, partial history or an unverified result."""
    if (
        task.status != "finished"
        or task.completion not in {"visual", "checklist"}
        or task.needs_review
        or task.incomplete
        or task.handoff
        or task.resumed
        or task.guidance_only
        or task.read_only
        or task.bookmark
        or not task.recallable
        or not task.target
        or task.changes
        or not task.progress
        or task.proposals != len(task.progress)
    ):
        return []
    phases = []
    for entry in task.progress:
        if (
            entry.outcome != "observed"
            or entry.version != task.spec.version
            or entry.operation not in PHASES
        ):
            return []
        phase = PHASES[entry.operation]
        if not phases or phases[-1] != phase:
            phases.append(phase)
    return phases if len(phases) <= 6 else []


class SavedMemory:
    def __init__(self, store: HintStore, audience: str):
        self.store = store
        self.audience = audience
        self.reset()

    def reset(self):
        self.feedback = WorkflowFeedback()
        self.learning = False
        self.pending: Candidate | None = None

    def _book(self) -> HintBook:
        book = self.store.load()
        now = time.time()
        live = [h for h in book.items if h.expires is None or h.expires > now]
        if len(live) != len(book.items):
            fresh = HintBook(serial=book.serial, items=live)
            self.store.replace(book, fresh)
            book = fresh
        self.feedback.prune(book, self.audience)
        return book

    def selection(
        self, app: str | None, query: str | None = None, *, context: str = ""
    ) -> tuple[Hint, ...]:
        """Pin the local identities as well as the projected text across async calls."""
        try:
            ranked = self._book().ranked(app, self.audience, query, context=context)
            return tuple(ranked[: MAX_ACTIVE if query is None else 2])
        except (OSError, ValueError):
            return ()

    @staticmethod
    def project(notes: tuple[Hint, ...]) -> list[dict]:
        return [{"kind": h.kind, "text": h.text} for h in notes]

    def selected(self, app: str | None, query: str | None = None, *, context: str = "") -> list[dict]:
        return self.project(self.selection(app, query, context=context))

    def routing(self, app: str | None, text: str, *, frame: Frame | None = None) -> list[dict]:
        """Only disclose categories and terms already supplied by this utterance."""
        try:
            ranked = self._book().ranked(app, self.audience, text)
        except (OSError, ValueError):
            return []
        words = terms(text)
        result = []
        for note in ranked:
            if not note.route:
                continue
            matches = sorted(words & terms(note.topic or note.text), key=lambda s: (-len(s), s))
            matches = [w for w in matches if len(w) <= 24][:3]
            if not matches:
                continue
            item = dict(kind=note.kind, matched=matches, scope="app" if note.app else "global")
            if (
                note.reuse
                and not (frame and frame.review_blocked)
                and not self.feedback.paused(note, "exact", context_key(frame, text))
                and topic_terms(note.topic) <= topic_terms(text)
            ):
                item["phases"] = list(note.phases)
            result.append(item)
            if len(result) == 2:
                break
        return result

    def for_task(self, task: Task, frame: Frame, text: str):
        options = self.workflow_options(task, frame, text)
        return {k: (v.id, tuple(v.phases)) for k, v in options.items()} if options else None

    def workflow_options(
        self, task: Task, frame: Frame, text: str, *, track: WorkflowUse | None = None
    ) -> dict[str, Hint] | None:
        if (
            task.status != "running"
            or task.goal != text
            or task.changes
            or task.progress
            or task.resumed
            or task.read_only
            or task.guidance_only
            or task.bookmark
            or not task.recallable
            or task.needs_review
            or task.external
            or task.handoff
            or not task.target
            or task.target != surface(frame)
            or frame.review_blocked
            or frame.desktop_unavailable
        ):
            return None
        try:
            book = self._book()
        except (OSError, ValueError):
            return None
        exact = book.ranked(frame.app, self.audience, text, planning=True)
        if exact:
            if self.feedback.paused(exact[0], "exact", context_key(frame, text)):
                if track is not None:
                    track.bind(task, exact[0], frame, lookup=False, withheld=True)
                return None
            return {"exact": exact[0].model_copy(deep=True)}
        # A broader search requires separate consent. Neither app nor search terms
        # can be supplied by the planner. Never infer which tied example to use.
        choices = {}
        candidates = book.eligible(frame.app, self.audience)
        words = topic_terms(text)
        if any(h.reuse and topic_terms(h.topic) <= words for h in candidates):
            # A tied exact match cannot be bypassed through the broader lookup.
            return None
        eligible = [h for h in candidates if h.consult]
        # A conflict must never promote an unrelated record to the only example.
        if any(
            h.consult and h.app == frame.app and h.audience == self.audience and h not in eligible
            for h in book.items
        ):
            return None
        if len(eligible) == 1:
            topic = topic_terms(eligible[0].topic)
            # Never turn an incomplete version or account reference into a generic lookup.
            if topic & words and missing_qualifier(topic - words):
                return None
            choices["previous"] = eligible[0]
        triggers = terms(text)
        scored = sorted(
            (
                (len(topic_terms(h.topic) & words), h.id, h)
                for h in eligible
                if terms(h.topic) & triggers and not missing_qualifier(topic_terms(h.topic) - words)
            ),
            reverse=True,
        )
        if scored and scored[0][0] and (len(scored) == 1 or scored[0][0] > scored[1][0]):
            choices["related"] = scored[0][2]
        if not choices:
            return None
        # Both choices, if offered together, refer to the sole consultable record.
        winner = next(iter(choices.values()))
        if self.feedback.paused(winner, "lookup", context_key(frame, text)):
            if track is not None:
                track.bind(task, winner, frame, lookup=True, withheld=True)
            return None
        return {key: note.model_copy(deep=True) for key, note in choices.items()}

    def assess(self, use: WorkflowUse, task: Task, frame: Frame | None) -> str | None:
        """Consume a reviewed method once, only on its original task and surface."""
        if use.task is not task:
            return None
        use.task = None
        if (
            not frame
            or frame.desktop_unavailable
            or frame.review_blocked
            or frame.surface_seq != use.surface_seq
            or task.target != use.target
            or task.target != surface(frame)
            or not (phases := verified_phases(task))
        ):
            return None
        try:
            eligible = self._book().eligible(task.target[0], self.audience)
        except (OSError, ValueError):
            return None
        for note in eligible:
            if note.id == use.number and note.reuse:
                return self.feedback.observe(use, note, phases)
        return None

    def workflow(self, app: str, query: str) -> tuple[int, tuple[Phase, ...]] | None:
        try:
            matches = self._book().ranked(app, self.audience, query, planning=True)
            if matches and not self.feedback.paused(matches[0], "exact"):
                return matches[0].id, tuple(matches[0].phases)
        except (OSError, ValueError):
            pass
        return None

    def propose(self, raw: str, source: str, app: str | None, phases: list[Phase]) -> bool:
        if not self.learning or len(raw) > 2048:
            return False
        if raw.strip() == "{}":
            return False
        draft = Extraction.model_validate_json(raw)
        if draft.scope == "app" and not app or phases and draft.scope != "app":
            return False
        if draft.topic not in source or (not phases and draft.text not in source):
            return False
        book = self._book()
        note = Hint(
            id=book.serial + 1,
            kind="experience" if phases else "preference",
            app=app if draft.scope == "app" else None,
            text=draft.text,
            topic=draft.topic,
            phases=phases,
        )
        for old in book.items:
            if not old.same_scope(note):
                continue
            if normalized(old.text) == normalized(note.text) and old.phases == note.phases:
                return False
            if normalized(old.topic) == normalized(note.topic):
                note = note.updated(id=old.id, expires=old.expires)
        if any(
            h.same_scope(note) and h.id != note.id and normalized(h.text) == normalized(note.text)
            for h in book.items
        ):
            return False
        if note.id > book.serial and len(book.items) >= MAX_HINTS:
            return False
        self._stage(book, note)
        return True

    def _stage(self, book: HintBook, note: Hint) -> None:
        self.pending = Candidate(
            note, sha256(book.model_dump_json().encode()).digest(), time.monotonic() + 300
        )

    def command(self, argument: str, app: str | None) -> str:
        try:
            return self._command(argument.strip(), app)
        except DuplicateHint:
            return "That text or topic already exists. Edit the existing entry instead."
        except (OSError, ValueError):
            return "Memory unavailable or changed. Check local storage and try /memory list."

    def _review(self, argument, book, app):
        candidate = self.pending
        if (
            not candidate
            or time.monotonic() >= candidate.until
            or candidate.before != sha256(book.model_dump_json().encode()).digest()
        ):
            self.pending = None
            return "No current suggestion."
        h = candidate.item
        if h.app and h.app != app:
            return "Return to the original application."
        if argument == "pending":
            candidate.code = candidate.code or secrets.token_hex(4)
            old = next((item for item in book.items if item.id == h.id), None)
            change = (
                f"Replace #{h.id} · {_expiry(h)} · sharing will turn off\nCurrent · {old.text}\nNew"
                if old
                else "Save"
            )
            return (
                f"{change} · {h.kind} · {h.app or 'global'} · {h.topic}\n{h.text}\n"
                f"{' → '.join(h.phases)}\n/memory accept {candidate.code} · /memory reject {candidate.code}"
            )
        op, _, code = argument.partition(" ")
        if op not in {"accept", "reject"} or not code or code != candidate.code:
            return "Review /memory pending first."
        if op == "reject":
            self.pending = None
            return "Suggestion discarded."
        self._write(book, h)
        self.pending = None
        return f"Saved #{h.id} locally. Sharing off."

    def _check_duplicate(self, book, note):
        items = [h for h in book.items if h.id != note.id]
        if any(
            h.same_scope(note)
            and (
                normalized(h.text) == normalized(note.text)
                or (note.topic and normalized(h.topic) == normalized(note.topic))
            )
            for h in items
        ):
            raise DuplicateHint

    def _write(self, book: HintBook, note: Hint) -> HintBook:
        if not any(
            h.id == note.id and h.topic == note.topic and h.text == note.text for h in book.items
        ):
            self._check_duplicate(book, note)
        items = [h for h in book.items if h.id != note.id]
        items.append(note)
        updated = HintBook(serial=max(book.serial, note.id), items=sorted(items, key=lambda h: h.id))
        self.store.replace(book, updated)
        return updated

    def _command(self, argument: str, app: str | None) -> str:
        if not argument or argument == "help":
            return HELP
        if argument in {"learn on", "learn off"}:
            self.pending = None
            self.learning = argument == "learn on"
            return (
                "Learning until pause. Eligible typed text goes to the reasoning service. "
                "Review /memory pending before saving."
                if self.learning
                else "Learning off. Suggestions cleared."
            )
        book = self._book()
        parts = argument.split(maxsplit=3)
        op = parts[0]
        if op in {"pending", "accept", "reject"}:
            return self._review(argument, book, app)
        if argument == "audit":
            paused = self.feedback.report(book, app, paused_only=True)
            return _audit(book, self.audience) + ("\n" + paused if paused else "")
        if argument == "feedback":
            return (
                self.feedback.report(book, app)
                or "No verified workflow comparisons in this application."
            )
        if argument == "list" or op == "find" and len(parts) >= 2:
            blocked = {i for group in book.conflicts(self.audience) for i in group}
            items = book.items
            if op == "find":
                needle = normalized(argument.split(maxsplit=1)[1])
                items = [
                    h
                    for h in items
                    if (not h.app or h.app == app)
                    and (needle in normalized(h.topic) or needle in normalized(h.text))
                ]
                if not items:
                    return "No matches in this application or global memory."

            def label(item):
                status = (
                    "off"
                    if not item.audience
                    else (
                        ("on + reuse" if item.reuse else "on")
                        if item.audience == self.audience
                        else "recipient changed"
                    )
                )
                if item.audience == self.audience:
                    status += (" + route" if item.route else "") + (" + consult" if item.consult else "")
                if item.id in blocked:
                    status += " · conflict withheld"
                if item.expires:
                    status += " · " + _expiry(item)
                return f"#{item.id} · {item.kind} · {item.app or 'global'} · {status}"

            return "\n".join(map(label, items)) or "No saved memories. See /memory help."
        if op == "save":
            if (
                len(parts) != 4
                or parts[1] not in {"preference", "experience"}
                or parts[2] not in {"app", "global"}
            ):
                return HELP
            _, kind, scope, text = parts
            if scope == "app" and not app or scope == "global" and kind == "experience":
                return "Choose a shared foreground app. Experience requires app scope."
            if len(text) > 240 or not text.isprintable():
                return "Use one line of up to 240 characters."
            note = Hint(id=book.serial + 1, kind=kind, app=app if scope == "app" else None, text=text)
            for h in book.items:
                if note.same_scope(h) and normalized(note.text) == normalized(h.text):
                    return f"Already saved as #{h.id}."
            if len(book.items) >= MAX_HINTS:
                return "Memory is full. Delete an entry first."
            self._write(book, note)
            return f"Saved #{note.id} locally. /memory enable {note.id} shares it with the configured reasoning and decision services for questions."
        if len(parts) < 2 or (len(parts) != 2 and op not in {"edit", "correct", "topic", "expire"}):
            return HELP
        item = next((h for h in book.items if str(h.id) == parts[1]), None)
        if not item:
            return "Unknown memory. Use /memory list."
        if op == "reset":
            if not item.reuse or item.audience != self.audience or not app or item.app != app:
                return "Choose a reusable workflow in the current application."
            self.feedback.clear(item.id)
            return f"Cleared session feedback for #{item.id}. Permissions unchanged."
        if op == "show":
            return f"#{item.id} · {item.kind} · {item.app or 'global'} · {item.topic} · {_expiry(item)}\n{item.text}\n{' → '.join(item.phases)}"
        if op == "resolve":
            group = next((g for g in book.conflicts(self.audience) if item.id in g), None)
            if not group or item.app and item.app != app:
                return "No matching conflict in this application. Use /memory audit."
            peers = set(group) - {item.id}
            items = [
                h.updated(audience="", reuse=False, route=False, consult=False) if h.id in peers else h
                for h in book.items
            ]
            self.store.replace(book, HintBook(serial=book.serial, items=items))
            self.pending = None
            return (
                f"Kept #{item.id} enabled. Disabled " + ", ".join(f"#{i}" for i in sorted(peers)) + "."
            )
        if op == "delete":
            self.store.replace(
                book, HintBook(serial=book.serial, items=[h for h in book.items if h.id != item.id])
            )
            self.pending = None
            return f"Deleted #{item.id}."
        if op in {"enable", "reuse", "route", "consult"} and item.app and app != item.app:
            return "Return to the saved application to enable this memory."
        if op in {"route", "consult"}:
            if item.audience != self.audience or (op == "consult" and not item.reuse):
                return "Enable sharing first. Consult also requires a verified workflow with reuse."
            note = item.updated(**{op: True})
        elif op == "reuse":
            if not item.phases or item.audience != self.audience:
                return "Enable a verified experience in this application first."
            note = item.updated(reuse=True)
        elif op in {"enable", "disable"}:
            if (
                op == "enable"
                and not item.audience
                and sum(bool(h.audience) for h in book.items) >= MAX_ACTIVE
            ):
                return "Disable another memory first. At most four can be enabled."
            note = item.updated(
                audience=self.audience if op == "enable" else "", reuse=False, route=False, consult=False
            )
        elif op == "expire" and len(parts) == 3:
            value = parts[2]
            if value == "never":
                note = item.updated(expires=None)
            elif value.isascii() and value.isdigit() and len(value) <= 4 and 1 <= int(value) <= 3650:
                note = item.updated(expires=int(time.time()) + int(value) * 86400)
            else:
                return "Use /memory expire ID DAYS with 1–3650 days or never."
        elif op in {"edit", "correct", "topic"} and len(parts) >= 3:
            if op == "correct" and item.app and item.app != app:
                return "Return to the original application."
            value = argument.split(maxsplit=2)[2]
            limit = 64 if op == "topic" else 240
            if len(value) > limit or not value.isprintable() or (op == "topic" and not terms(value)):
                return f"Use one searchable line of up to {limit} characters."
            note = item.updated(
                text=item.text if op == "topic" else value,
                topic=value if op == "topic" else item.topic,
                phases=[],
                reuse=False,
                route=False,
                consult=False,
                audience="",
            )
            if op == "correct":
                self._check_duplicate(book, note)
                self._stage(book, note)
                return self._review("pending", book, app)
        else:
            return HELP
        updated = self._write(book, note)
        self.pending = None
        if op == "expire":
            return f"#{note.id} · {_expiry(note)}"
        if op == "enable" and any(note.id in group for group in updated.conflicts(self.audience)):
            return f"#{note.id} enabled but withheld due to a topic conflict. Use /memory audit."
        if op in {"route", "consult"}:
            return f"#{item.id} · {op} enabled."
        return f"#{item.id} · " + (
            "reuse enabled"
            if note.reuse
            else "enabled"
            if note.audience
            else "saved locally, sharing off"
        )
