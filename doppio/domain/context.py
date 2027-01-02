"""Bounded conversational state and per-session settings."""

import hashlib
import re
import time
import unicodedata
from collections import deque
from dataclasses import dataclass, field, replace
from typing import NotRequired, TypedDict

from .actions import Captions, Overlay
from .annotations import resolve_overlay
from .capabilities import APPLICATIONS, PARENT_SERVICE
from .captions import CaptionMark, CaptionSurface
from .events import Control, InstalledApplication, WindowEntry
from .tasks import Tasks


@dataclass(frozen=True, slots=True, repr=False)
class ControlBinding:
    id: str
    role: str
    label: str
    service: str | None
    editor: bool


@dataclass(frozen=True, slots=True, repr=False)
class WaitScan:
    """Read-only evidence from a complete, sequenced scan, including modal controls."""

    modal: bool
    bindings: tuple[ControlBinding, ...]
    tab_origin: str | None


@dataclass(frozen=True, slots=True)
class Frame:
    seq: int
    window: str
    app: str
    image: str = field(repr=False)
    received: float
    captured_at_ns: int | None = None
    target: str | None = None
    foreground: bool = True
    desktop: bool = False
    desktop_unavailable: bool = False
    # First observation in this uninterrupted foreground/background binding.
    # Local metadata only. Switching away and back must retire old evidence.
    surface_seq: int = 0
    # A failed AX walk cannot prove that a dialog or a second match is absent.
    controls_incomplete: bool = False
    # A later successful scan cannot revive a review from before an incomplete walk.
    incomplete_seq: int = -1
    # A separate native focus probe never restores a failed form scan.
    document_focus: tuple[str, int] | None = field(default=None, repr=False)
    # The AX scan is local evidence. Never include it in frame logs or model state.
    bindings: tuple[ControlBinding, ...] = field(default=(), repr=False, compare=False)
    # Native window transition, bound to one preceding capture and committed turn.
    transition: tuple[int, str, int] | None = None
    # A sequenced, complete inventory only. A new image has no stamp until
    # its own scan arrives. A changed then restored inventory gets a new stamp.
    control_revision: int | None = None
    tab_origin: str | None = field(default=None, repr=False)
    wait_scan: WaitScan | None = field(default=None, repr=False, compare=False)

    document: str | None = field(default=None, repr=False)
    scan_start: int | None = None
    # Scoped to the frame returned by settle(), never retained on the observation stream.
    browser_effect: str | None = field(default=None, compare=False)

    def same_form(self, earlier: "Frame") -> bool:
        return bool(
            self.foreground
            and self.target
            and self.bindings
            and earlier.bindings
            and self.control_revision is not None
            and self.control_revision == earlier.control_revision
            and not self.controls_incomplete
            and not earlier.controls_incomplete
            and self.incomplete_seq == earlier.incomplete_seq
            and self.surface_seq <= earlier.seq <= self.seq
            and (
                self.continues(earlier)
                or (self.captured_at_ns == earlier.captured_at_ns and self.same_view(earlier))
            )
        )

    def same_focus(self, earlier: "Frame", origin: str) -> bool:
        return bool(
            origin and origin == self.tab_origin == earlier.tab_origin and self.same_form(earlier)
        )

    def same_browser_document(self, other: "Frame | None") -> bool:
        return bool(
            self.document
            and self.same_surface(other)
            and self.document == other.document
            and self.surface_seq == other.surface_seq
            and self.foreground
            and self.image
            and other.image
        )

    def rebound(self, prior: "Frame", turn: int) -> bool:
        if not (
            self.target
            and prior.target
            and self.image
            and self.app == prior.app
            and self.surface_seq > prior.seq
            and not self.desktop
        ):
            return False
        return self.transition == (turn, prior.target, prior.surface_seq)

    def continues(self, earlier: "Frame") -> bool:
        """A later view of the same uninterrupted surface, never a delayed capture."""
        return (
            earlier.same_surface(self)
            and self.surface_seq <= earlier.seq < self.seq
            and bool(self.image)
            and (
                earlier.captured_at_ns is None
                or self.captured_at_ns is not None
                and self.captured_at_ns > earlier.captured_at_ns
            )
        )

    def scope(self):
        return self.app, self.window, self.target, self.surface_seq

    def same_document(self, other: "Frame | None") -> bool:
        """A second, positive focus probe in the same uninterrupted native editor."""
        return bool(
            self.foreground
            and self.document_focus
            and self.same_surface(other)
            and self.scope() == other.scope()
            and self.document_focus == other.document_focus
        )

    def same_surface(self, other: "Frame | None") -> bool:
        return other is not None and (
            self.app,
            self.window,
            self.target,
            self.foreground,
            self.desktop,
            self.desktop_unavailable,
        ) == (
            other.app,
            other.window,
            other.target,
            other.foreground,
            other.desktop,
            other.desktop_unavailable,
        )

    def same_view(self, other: "Frame | None") -> bool:
        return other is not None and self.same_surface(other) and self.image == other.image


@dataclass(frozen=True, slots=True)
class DispatchTiming:
    """Sequence fences on the pipe and the final native input on the capture clock."""

    sent_seq: int
    receipt_seq: int
    posted_at_ns: int | None
    focus_verified: bool = False
    selection_unchanged: bool = False
    next_input: str | None = None
    continuation_id: str | None = None
    # Dispatch can rebind a reviewed control to a newer paint than the planner saw.
    button_frame: Frame | None = field(default=None, repr=False, compare=False)

    browser_effect: str | None = field(default=None, kw_only=True)

    def elapsed_ms(self, frame: Frame) -> int | None:
        """Age of these exact pixels relative to the last input on the same native clock."""
        if (
            self.posted_at_ns is None
            or frame.captured_at_ns is None
            or not frame.foreground
            or frame.surface_seq > self.sent_seq
            or not self.shows_after(frame.seq, frame.captured_at_ns)
        ):
            return None
        return (frame.captured_at_ns - self.posted_at_ns) // 1_000_000

    def shows_after(self, image_seq: int, captured_at_ns: int | None) -> bool:
        # Adapted from Freefall's capture/ring.py (see mac/Resources/Freefall-LICENSE.txt).
        # Never let a heartbeat re-date the pixels, or a partial clock pair prove freshness.
        if self.posted_at_ns is None:
            return image_seq > self.receipt_seq
        return (
            image_seq > self.sent_seq
            and captured_at_ns is not None
            and captured_at_ns > self.posted_at_ns
        )


def application_labels(item: InstalledApplication) -> set[str]:
    labels = {item.name, *item.aliases}
    # A publisher's product identifier may abbreviate a multiword display name.
    product = item.bundle.rsplit(".", 1)[-1]
    words = item.name.split()
    if len(product) >= 4 and len(words) > 1:
        for i in range(1, len(words)):
            compact = "".join(w[0] for w in words[:i]) + "".join(words[i:])
            if compact.casefold() == product.casefold():
                labels.add(product)
    return labels


def matches_label(label: str, request: str) -> bool:
    chars = "".join(unicodedata.normalize("NFKC", label).casefold().split())
    return bool(
        chars
        and re.search(r"(?<![a-z0-9])" + r"\s*".join(map(re.escape, chars)) + r"(?![a-z0-9])", request)
    )


@dataclass(frozen=True, slots=True)
class Settings:
    """Created only on a new control epoch. Model output cannot change these."""

    control: bool
    assisted: bool
    voice: bool
    proactive: bool
    applications: frozenset[str]
    instructions: str = field(repr=False)
    pace: float
    effort: str
    continuous: bool = False
    revision: bool = False
    desktop_folders: bool = False
    folder_transfer: bool = False
    window_close: bool = False
    window_placement: bool = False
    window_search: bool = False
    pointer_hover: bool = False
    file_control: bool = False
    tab_control: bool = False
    key_sequences: bool = False
    launchables: tuple[InstalledApplication, ...] = field(default=(), repr=False)

    def for_request(self, text: str) -> "Settings":
        """Limit native candidates to a unique name the user actually supplied."""
        if not self.launchables:
            return self
        request = unicodedata.normalize("NFKC", text).casefold()
        matches = []
        for item in self.launchables:
            if any(matches_label(label, request) for label in application_labels(item)):
                matches.append(item)
        candidates = tuple(matches) if len(matches) == 1 else ()
        return replace(
            self,
            launchables=candidates,
            applications=self.applications.intersection(APPLICATIONS).union(
                item.key for item in candidates
            ),
        )

    def launch_options(self, text: str) -> frozenset[str]:
        """An explicit unique name narrows a launch vote, never authorizes it."""
        available = self.applications.difference({"photobooth"})
        labels = self.labels()
        request = unicodedata.normalize("NFKC", text).casefold()
        matches = frozenset(
            key
            for key in available
            if re.search(
                r"(?<![a-z0-9])"
                + re.escape(unicodedata.normalize("NFKC", labels.get(key, key)).casefold())
                + r"(?![a-z0-9])",
                request,
            )
        )
        matches |= frozenset(
            item.key
            for item in self.launchables
            if item.key in available and any(matches_label(s, request) for s in application_labels(item))
        )
        return matches if len(matches) == 1 else available

    def labels(self) -> dict[str, str]:
        return {item.key: item.name for item in self.launchables if item.key in self.applications}

    def destination(self, key: str) -> str:
        if key in APPLICATIONS:
            return APPLICATIONS[key]
        return next(
            item.bundle for item in self.launchables if item.key == key and key in self.applications
        )

    @classmethod
    def start(cls, request: Control) -> "Settings":
        apps = frozenset(APPLICATIONS if request.apps is None else request.apps).intersection(
            APPLICATIONS
        )
        # A nested view is a controller workflow, never an OS launch target.
        apps = apps.difference(PARENT_SERVICE).union(
            view for view, parent in PARENT_SERVICE.items() if parent in apps
        )
        return cls(
            control=request.control,
            continuous=request.control and request.continuous,
            revision=request.control and request.continuous and request.revision,
            desktop_folders=request.control and request.continuous and request.desktop_folders,
            folder_transfer=request.control
            and request.continuous
            and request.desktop_folders
            and request.folder_transfer,
            window_placement=request.control and request.continuous and request.window_placement,
            window_close=request.control and request.continuous and request.window_close,
            window_search=request.control and request.continuous and request.window_search,
            pointer_hover=request.control and request.continuous and request.pointer_hover,
            file_control=request.control and request.continuous and request.file_control,
            tab_control=request.control and request.continuous and request.tab_control,
            key_sequences=request.control and request.continuous and request.key_sequences,
            assisted=request.assisted and request.control,
            voice=request.voice,
            proactive=request.proactive,
            applications=apps,
            launchables=tuple(request.launchables) if request.control and request.continuous else (),
            instructions=request.instructions[:2000],
            pace={"slow": 0.55, "normal": 0.2, "fast": 0.07}[request.pace],
            effort=request.effort,
        )


class Clarification(TypedDict):
    request: str
    question: str
    earlier: NotRequired[list[dict[str, str]]]


@dataclass(frozen=True, slots=True, repr=False)
class InsertionProof:
    window: str
    target: str | None
    id: str
    text: str
    expires: float
    turn: int = 0


@dataclass(frozen=True, slots=True, repr=False)
class WindowSubject:
    """Recent object of discussion. Never reuse an old control, pixel or dispatch key."""

    entry: WindowEntry
    expires: float

    def resolve(self, entries: tuple[WindowEntry, ...]) -> str | None:
        prior = self.entry
        matches = [
            item.key
            for item in entries
            if item.name == prior.name
            and (item.reference == prior.reference if prior.reference else item.key == prior.key)
        ]
        return matches[0] if len(matches) == 1 else None


@dataclass(frozen=True, slots=True, repr=False)
class ViewportMove:
    """A settled scroll or page turn, without coordinates or authority to replay it."""

    surface: tuple[str, str, str | None, int]
    lines: int
    page: str
    expires: float

    def current(self, frame: Frame | None) -> bool:
        return bool(
            frame
            and frame.foreground
            and not frame.desktop
            and self.expires > time.monotonic()
            and self.surface == frame.scope()
        )


@dataclass(frozen=True, slots=True, repr=False)
class ScreenAnswer:
    """A short-lived referent for a visible document. Never keep the frame or its image."""

    surface: tuple[str, str, str | None, int]
    text: str
    expires: float

    @classmethod
    def remember(cls, frame: Frame, text: str):
        if frame.foreground and not frame.desktop and 0 < len(text) <= 120 and text.isprintable():
            return cls(frame.scope(), text, time.monotonic() + 60)

    def resolve(self, frame: Frame | None) -> str | None:
        if (
            frame
            and frame.foreground
            and not frame.desktop
            and self.expires > time.monotonic()
            and frame.scope() == self.surface
        ):
            return self.text


@dataclass(frozen=True, slots=True)
class SelectionRef:
    """A nomination for the next turn only. The Mac retains the range and exact bytes."""

    surface: tuple[str, str, str | None, int]
    editor: tuple[str, int]
    turn: int
    expires: float

    def current(self, frame: Frame) -> bool:
        return (
            frame.foreground
            and self.surface == frame.scope()
            and self.editor == frame.document_focus
            and time.monotonic() < self.expires
        )


@dataclass(frozen=True, slots=True, repr=False)
class AreaFingerprint:
    size: tuple[int, int]
    box: tuple[int, int, int, int]
    digest: bytes


@dataclass(frozen=True, slots=True, repr=False)
class ObservedChange:
    """A single local before/after comparison. Never an input capability."""

    before: tuple
    after: tuple
    operation: str
    expires: float
    area: AreaFingerprint | None = None

    @staticmethod
    def _key(frame: Frame):
        return Conversation.view_key(frame), frame.document, frame.document_focus

    @classmethod
    def between(cls, before: Frame, after: Frame, operation: str):
        if (
            operation not in {"drag", "keys", "key", "click", "press", "scroll"}
            or not before.foreground
            or before.desktop
            or not before.image
            or not after.continues(before)
            or before.same_view(after)
            or before.surface_seq != after.surface_seq
            or before.document != after.document
        ):
            return None
        return cls(cls._key(before), cls._key(after), operation, time.monotonic() + 120)

    def comparable(self, origin: Frame, current: Frame) -> bool:
        return (
            time.monotonic() < self.expires
            and current.continues(origin)
            and origin.surface_seq == current.surface_seq
            and self.after == self._key(origin)
            and self.before[1:] == (current.document, current.document_focus)
        )

    def reversed_by(self, origin: Frame, current: Frame) -> bool:
        return self.comparable(origin, current) and self.before == self._key(current)


@dataclass(slots=True, repr=False)
class Conversation:
    # Task facts, never credentials, pixels, control IDs or authority. Replacements
    # clear this context. Explicit cross-window requests read their source afresh.
    file_reference: tuple[float, dict] | None = field(default=None, repr=False)
    discarded_item: tuple[float, dict] | None = field(default=None, repr=False)
    last_change: ObservedChange | None = field(default=None, repr=False)
    task_goal: str = ""
    amendments: deque[str] = field(default_factory=lambda: deque(maxlen=4))
    task_started: float = 0
    reference: tuple[str, str, float, str] | None = None
    continuing: bool = False
    memory: str = ""
    destination: str = ""
    task_window: str | None = None
    subject: WindowSubject | None = None
    viewport: ViewportMove | None = None
    selection: SelectionRef | None = None
    screen_answer: ScreenAnswer | None = None
    unresolved_read: tuple[str, tuple[WindowEntry, ...], float] | None = None
    clarification: Clarification | None = None
    # Private and short-lived. No window or field identity goes to the planner.
    question_scope: tuple = ()
    delegation: str = ""
    play_until: float = 0
    pause_generation: int = 0
    history: deque[dict] = field(default_factory=lambda: deque(maxlen=12))
    spans: deque[dict] = field(default_factory=lambda: deque(maxlen=20))
    chat: deque[dict[str, str]] = field(default_factory=lambda: deque(maxlen=3))
    marks: dict[str, dict] = field(default_factory=dict)
    captions: CaptionSurface = field(default_factory=CaptionSurface)
    scores: dict[str, int] = field(default_factory=dict)
    insertion: InsertionProof | None = None
    tasks: Tasks = field(default_factory=Tasks)
    preferences: tuple[str, ...] = ()

    def decision_memory(
        self, frame: Frame | None, entries: tuple[WindowEntry, ...], *, planner=False
    ) -> dict:
        """Resolve references against this observation. Never export native authority or handles."""
        choices = {entry.key: f"w{i}" for i, entry in enumerate(entries)}
        subject = self.subject
        target = subject.resolve(entries) if subject and subject.expires > time.monotonic() else None
        memory = {
            "focus": next((choices[e.key] for e in entries if e.front), None),
            "windows": [{"choice": choices[e.key], "app": e.name} for e in entries],
            "task_window": choices.get(target),
            "active_editor": bool(frame and frame.foreground and frame.document_focus),
            "input": "verified insertion"
            if self.insertion
            and frame
            and self.insertion.window == frame.window
            and self.insertion.target == frame.target
            and self.insertion.expires > time.monotonic()
            else None,
            "destination": self.destination,
        }
        active = self.tasks.active
        turns = {t.turn for t in (active, self.tasks.referenced) if t}
        conversation = {
            "preferences": list(self.preferences),
            "recent_turns": [
                {
                    k: v[:320] if isinstance(v, str) else v
                    for k, v in span.items()
                    if k in {"turn", "text", "source", "reply", "interrupted", "unconfirmed_operation"}
                }
                for span in list(self.spans)[-5:]
                if not planner or span["turn"] in turns
            ],
        }
        if self.clarification:
            conversation["pending"] = self.clarification
        if self.memory and (not planner or active):
            conversation["context"] = self.memory[:320]
        effects = [
            {
                "op": item.get("window_operation") or item.get("action", {}).get("op"),
                "result": "uncertain"
                if item.get("unconfirmed_operation")
                else item.get("outcome", "attempted"),
                **({"readback": item["readback"]} if item.get("readback") else {}),
            }
            for item in list(self.history)[-6:]
            if not planner or item.get("turn") in turns
        ]
        if (
            active
            and active.steps
            and frame
            and frame.target
            and active.window(entries) == frame.target
            and frame.foreground
        ):
            last = active.steps[-1]["result"]
            if last in {"field focused", "caret advanced", "insertion verified"}:
                memory["input"] = last
        if frame and self.selection and self.selection.current(frame):
            memory["selection"] = "verified in focused editor"
        if self.viewport and self.viewport.current(frame):
            memory["viewport"] = self.viewport.page or self.viewport.lines
        if self.screen_answer and (answer := self.screen_answer.resolve(frame)):
            memory["screen_answer"] = answer
        if planner and not self.tasks.referenced:
            memory.pop("destination", None)
            memory.pop("screen_answer", None)
        return {
            "conversation": conversation,
            "tasks": self.tasks.snapshot(entries, planner=planner),
            "workspace": memory,
            "execution": {"recent_effects": effects},
        }

    def remember_window(self, frame: Frame, entries: tuple[WindowEntry, ...]) -> None:
        """Keep a single referent for both explicit window selection and observed navigation."""
        self.task_window = frame.target
        self.subject = None
        if frame.target:
            entry = next((e for e in entries if e.key == frame.target), None)
            if entry:
                self.subject = WindowSubject(entry, time.monotonic() + 90)
        if self.tasks.active:
            self.tasks.active.subject = self.subject

    # Never retain an image or expose its identity to a provider. The prior
    # answer is a hint for resolving references, never evidence or authority.
    reading: tuple[tuple, str, str] | None = None
    creation: str | None = None
    # Ephemeral task discourse, separate from exact-pixel answers and native authority.
    _progress: deque = field(default_factory=lambda: deque(maxlen=4), repr=False)
    _search: tuple[tuple, float, str] | None = field(default=None, repr=False)

    def remember_search(self, frame: Frame, query: str) -> None:
        if frame.foreground and frame.image and not frame.desktop:
            self._search = (self._scope(frame), time.monotonic(), query)

    def search_context(self, frame: Frame | None) -> dict:
        if self._search and frame and frame.image:
            scope, at, query = self._search
            if scope == self._scope(frame) and time.monotonic() - at < 120:
                return {"last_public_query": query}
        return {}

    @staticmethod
    def _scope(frame: Frame) -> tuple:
        return (
            frame.window,
            frame.app,
            frame.target,
            frame.foreground,
            frame.desktop,
            frame.surface_seq,
        )

    def remember_step(self, frame: Frame | None, request: str, operation: str) -> None:
        if frame and frame.foreground and not frame.desktop and frame.image:
            self._progress.append((self._scope(frame), time.monotonic(), request[:300], operation))

    def task_context(self, frame: Frame | None) -> dict:
        """Share semantic references only. Never expose a control, window ID or old coordinates."""
        if not frame or not frame.foreground or frame.desktop or not frame.image:
            return {}
        scope = self._scope(frame)
        now = time.monotonic()
        steps = [
            {"request": text, "posted": op}
            for key, at, text, op in self._progress
            if key == scope and now - at < 120
        ]
        hints = {"recent_steps": steps} if steps else {}
        if self.reading and self.reading[0][:-1] == scope:
            hints["last_subject"] = self.reading[1]
        return {"surface_context": hints} if hints else {}

    prior_visual_reference: str = field(default="", repr=False)

    def begin_task(self, text: str, *, amend=False) -> None:
        self.prior_visual_reference = ""
        if amend and self.task_goal and time.monotonic() - self.task_started < 120:
            self.amendments.append(text[:500])
        else:
            self.task_goal = text[:700]
            self.amendments.clear()
            self.reference = None
            self.task_started = time.monotonic()
        self.continuing = False

    def goal_context(self) -> dict:
        if not self.task_goal or time.monotonic() - self.task_started >= 120:
            return {}
        return {"task_goal": self.task_goal, "amendments": list(self.amendments)}

    def reference_for(self, frame: Frame | None, windows) -> dict:
        if not self.reference or not frame or not frame.foreground:
            return {}
        origin, destination, expires, note = self.reference
        if (
            frame.target != destination
            or time.monotonic() >= expires
            or {origin, destination} - {entry.key for entry in windows}
        ):
            return {}
        evidence = {"visual_reference": note}
        if self.prior_visual_reference:
            evidence["prior_visual_reference"] = self.prior_visual_reference
        return evidence

    def forget_task(self) -> None:
        self.last_change = None
        self.task_goal = ""
        self.prior_visual_reference = ""
        self.continuing = False
        self.amendments.clear()
        self.reference = None
        self._progress.clear()
        self._search = None
        self.reading = None

    @staticmethod
    def view_key(frame: Frame) -> tuple:
        return (
            frame.window,
            frame.app,
            frame.target,
            frame.foreground,
            frame.desktop,
            frame.surface_seq,
            hashlib.sha256(frame.image.encode()).digest(),
        )

    def remember_reading(self, frame: Frame, request: str, reply: str) -> None:
        self.reading = (self.view_key(frame), request[:500], reply[:500])

    def references(self, frame: Frame | None, *, reading=False) -> dict:
        hints = {}
        if self.creation is not None and not reading:
            hints["created_desktop_folder"] = {"requested_name": self.creation}
        if self.reading and frame and frame.image and not frame.desktop_unavailable:
            key, request, reply = self.reading
            if key == self.view_key(frame):
                hints["previous_question"] = request
                if reading:
                    hints["previous_answer"] = reply
        return {"references": hints} if hints else {}

    def ask(
        self, request: str, question: str, previous: Clarification | None, *, scope: tuple = ()
    ) -> None:
        """Keep earlier missing details in order without turning answers into permissions."""
        current: Clarification = {"request": request, "question": question}
        if previous:
            prior = {"request": previous["request"], "question": previous["question"]}
            current["earlier"] = [*previous.get("earlier", []), prior][-3:]
        self.clarification = current
        self.question_scope = scope

    def close_question(self) -> None:
        self.clarification = None
        self.question_scope = ()

    def interrupt(self, turn: int, *, awaiting_evidence: bool) -> None:
        self.last_change = None
        self.tasks.end(turn, "interrupted", uncertain=awaiting_evidence)
        if not self.spans or self.spans[-1]["turn"] != turn:
            return
        self.spans[-1] = {
            **self.spans[-1],
            "interrupted": True,
            "unconfirmed_operation": awaiting_evidence,
        }

    @property
    def caption(self) -> CaptionMark | None:
        return self.captions.mark()

    def visible(self) -> list[dict]:
        items = list(self.marks.values())
        caption = self.caption
        return items if caption is None else [*items, caption.model_dump(exclude_none=True)]

    def caption_reply(self, text: str, request: Captions | None = None) -> list[dict]:
        self.captions = self.captions.change(request, text) if request else self.captions.follow(text)
        return self.visible()

    def update(self, overlay: Overlay) -> list[dict]:
        self.marks = resolve_overlay(self.marks, overlay)
        return self.visible()

    def suspend(self) -> None:
        self.tasks.suspend()
        self.file_reference = self.discarded_item = None
        self.preferences = ()
        self.selection = None
        self.forget_task()
        self.reading = self.creation = None
        self.insertion = None
        self.task_window = None
        self.subject = None
        self.screen_answer = None
        self.viewport = None
        self.unresolved_read = None
        # The native client already removed the visible overlays and leases.
        self.destination = ""
        self.delegation = ""
        self.play_until = 0
        self.marks.clear()
        self.captions = CaptionSurface()

    def forget(self) -> None:
        self.suspend()
        self.close_question()
        self.preferences = ()
        self.tasks.recent.clear()
        self.history.clear()
        self.spans.clear()
        self.chat.clear()
        self.scores.clear()
        self.memory = ""
