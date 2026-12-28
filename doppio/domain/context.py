"""Bounded conversational state and per-session settings."""

import time
from collections import deque
from dataclasses import dataclass, field
from typing import NotRequired, TypedDict

from .actions import Captions, Overlay
from .annotations import resolve_overlay
from .capabilities import APPLICATIONS, PARENT_SERVICE
from .captions import CaptionMark, CaptionSurface
from .events import Control, WindowEntry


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
            assisted=request.assisted and request.control,
            voice=request.voice,
            proactive=request.proactive,
            applications=apps,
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


@dataclass(slots=True, repr=False)
class Conversation:
    memory: str = ""
    destination: str = ""
    task_window: str | None = None
    subject: WindowSubject | None = None
    viewport: ViewportMove | None = None
    selection: SelectionRef | None = None
    screen_answer: ScreenAnswer | None = None
    unresolved_read: tuple[str, tuple[WindowEntry, ...], float] | None = None
    clarification: Clarification | None = None
    delegation: str = ""
    play_until: float = 0
    history: deque[dict] = field(default_factory=lambda: deque(maxlen=12))
    spans: deque[dict] = field(default_factory=lambda: deque(maxlen=20))
    marks: dict[str, dict] = field(default_factory=dict)
    captions: CaptionSurface = field(default_factory=CaptionSurface)
    scores: dict[str, int] = field(default_factory=dict)
    insertion: InsertionProof | None = None

    def ask(self, request: str, question: str, previous: Clarification | None) -> None:
        """Keep earlier missing details in order without turning answers into permissions."""
        current: Clarification = {"request": request, "question": question}
        if previous:
            prior = {"request": previous["request"], "question": previous["question"]}
            current["earlier"] = [*previous.get("earlier", []), prior][-3:]
        self.clarification = current

    def interrupt(self, turn: int, *, awaiting_evidence: bool) -> None:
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
        self.selection = None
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
        self.clarification = None
        self.history.clear()
        self.spans.clear()
        self.scores.clear()
        self.memory = ""
