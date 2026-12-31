"""Typed requests on the inherited pipe. Optional client timing is a separate event."""

from typing import Annotated, Literal

from pydantic import ConfigDict, Field, TypeAdapter, model_validator

from .schema import Strict

Window = Annotated[str, Field(min_length=1, max_length=2048)]
Epoch = Annotated[int, Field(ge=1, le=2**63 - 1)]
HostTime = Annotated[int, Field(gt=0, le=2**63 - 1)]
WindowKey = Annotated[str, Field(pattern="^[0-9a-f]{16}$")]


class Message(Strict):
    epoch: Epoch


class Control(Message):
    event: Literal["control"]
    mode: Literal["start", "pause", "stop"]
    mic: bool = False
    voice: bool = False
    control: bool = False
    continuous: bool = False
    revision: bool = False
    proactive: bool = False
    assisted: bool = False
    apps: list[str] | None = Field(default=None, max_length=256)
    instructions: str = Field(default="", max_length=16384)
    pace: Literal["slow", "normal", "fast"] = "normal"
    effort: Literal["default", "none", "low", "medium", "high"] = "default"


class WindowEntry(Strict):
    key: WindowKey
    reference: WindowKey | None = None
    name: str = Field(min_length=1, max_length=64)
    front: bool


class Observation(Message):
    event: Literal["frame"]
    app: str = Field(min_length=1, max_length=512)
    window: Window
    seq: int = Field(ge=0, le=2**63 - 1)
    image: str = Field(default="", max_length=3_000_000)
    captured_at_ns: HostTime | None = None
    target: WindowKey | None = None
    foreground: bool = True
    windows: list[WindowEntry] = Field(default_factory=list, max_length=16)
    additional_windows: list[WindowEntry] = Field(default_factory=list)

    @property
    def directory(self) -> list[WindowEntry]:
        return self.windows + self.additional_windows

    rebound_from: WindowKey | None = None
    binding_turn: Epoch | None = None
    desktop: bool = False
    desktop_unavailable: bool = False

    @model_validator(mode="after")
    def check_desktop(self):
        if self.additional_windows and (
            len(self.windows) != 16
            or len({w.key for w in self.directory}) != len(self.directory)
            or sum(w.front for w in self.directory) > 1
        ):
            raise ValueError("Invalid window directory extension")
        if (self.rebound_from is None) != (self.binding_turn is None) or (
            self.rebound_from and (not self.target or not self.image or self.desktop)
        ):
            raise ValueError("A task transition requires a fresh window image and turn")
        if self.desktop != (self.window == "finder-desktop"):
            raise ValueError("Desktop identity mismatch")
        if self.desktop_unavailable and (
            not self.desktop or self.image or self.captured_at_ns is not None
        ):
            raise ValueError("Unavailable desktop cannot carry screen evidence")
        if self.desktop and (
            self.app != "com.apple.finder"
            or not self.foreground
            or self.target is not None
            or self.windows
        ):
            raise ValueError("The desktop cannot provide any application window")
        return self


class Element(Strict):
    window_action: Literal["close", "minimize", "zoom"] | None = None
    tab_origin: bool | None = None
    listing_peer: bool | None = None
    modal: bool | None = None
    enabled: bool | None = None
    id: str = Field(pattern="^[0-9a-f]{16}$")
    role: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=512)


class Controls(Message):
    event: Literal["controls"]
    window: Window
    seq: int | None = Field(default=None, ge=0)
    items: list[Element] = Field(max_length=50)
    service: Literal["gmail", "excalidraw", "other"] | None = None
    editor: bool = False
    shortcut_scope: Literal["timeline", "drawing"] | None = None
    incomplete: bool = False
    static_sheet: bool = False
    document_focus: str | None = Field(default=None, pattern="^[0-9a-f]{16}$")

    @model_validator(mode="after")
    def check_coverage(self):
        if self.static_sheet and (
            self.seq is None
            or self.items
            or self.incomplete
            or self.document_focus
            or self.service
            or self.editor
            or self.shortcut_scope
        ):
            raise ValueError("A static sheet requires an empty sequenced snapshot without input hints")
        if any(
            item.listing_peer and (item.role != "AXLink" or self.seq is None or not self.service)
            for item in self.items
        ):
            raise ValueError("Listing hints require a document-bound link")
        origins = [item for item in self.items if item.tab_origin]
        if origins and (
            self.seq is None
            or len(origins) != 1
            or (
                origins[0].role not in {"AXEmptyField", "AXFocusedField"}
                and not (origins[0].role == "AXInsertField" and self.service and not self.editor)
            )
            or self.shortcut_scope
            or sum(item.id == origins[0].id for item in self.items) != 1
            or origins[0].enabled is False
            or any(item.modal for item in self.items)
        ):
            raise ValueError("Navigation requires one focused field in a current, non-modal scan")
        if self.document_focus and not self.incomplete:
            fields = [item for item in self.items if item.role.endswith("Field")]
            if (
                self.seq is None
                or self.service
                or self.editor
                or self.shortcut_scope
                or any(item.modal for item in self.items)
                or len(fields) != 1
                or fields[0].role != "AXFocusedField"
                or fields[0].enabled is False
            ):
                raise ValueError("A native focus probe requires a single focused document")
        if self.incomplete and (
            self.seq is None or self.items or self.service or self.editor or self.shortcut_scope
        ):
            raise ValueError("An incomplete scan can only revoke hints for a specific view")
        return self


class Audio(Message):
    event: Literal["audio"]
    pcm: str = Field(min_length=1, max_length=65536)


class Submit(Message):
    event: Literal["say"]
    text: str = Field(max_length=65536)


class Cancel(Message):
    event: Literal["cancel"]


class Takeover(Message):
    event: Literal["takeover"]
    serial: Epoch


class SheetReturn(Strict):
    press: str = Field(min_length=1, max_length=128)
    parent: WindowKey
    turn: Epoch


class ViewChanged(Message):
    event: Literal["view_changed"]
    sheet_return: SheetReturn | None = None


class Receipt(Message):
    model_config = ConfigDict(
        json_schema_extra={
            "if": {"required": ["next_input"], "properties": {"next_input": {"type": "string"}}},
            "then": {
                "required": ["posted_at_ns"],
                "properties": {"posted_at_ns": {"type": "integer"}, "result": {"const": "ok"}},
            },
        }
    )
    event: Literal["receipt"]
    id: str = Field(min_length=1, max_length=128)
    result: str = Field(min_length=1, max_length=2048)
    info: str = Field(default="", max_length=65536)
    posted_at_ns: HostTime | None = None
    focus_verified: bool | None = None
    next_input: Literal["type", "tab"] | None = None
    reason: (
        Literal[
            "repaint",
            "held",
            "obscured",
            "foreground",
            "background",
            "target",
            "permission",
            "expired",
            "interrupted",
        ]
        | None
    ) = None
    delivery: Literal["none", "started", "unknown"] | None = None
    completed_fields: int | None = Field(default=None, ge=1, le=3)

    @model_validator(mode="after")
    def check_delivery(self):
        if self.next_input and (self.result != "ok" or not self.posted_at_ns):
            raise ValueError("A field continuation requires successful delivery.")
        if self.completed_fields is not None and self.delivery != "started":
            raise ValueError("Partial form requires started delivery")
        if self.reason or self.delivery or self.result == "Input refused":
            if (
                not self.reason
                or not self.delivery
                or self.result != "Input refused"
                or self.posted_at_ns is not None
                or self.focus_verified is not None
            ):
                raise ValueError("Inconsistent input refusal")
        return self


class Confirmation(Message):
    """Only the native writer may hold one request for a conversational answer."""

    event: Literal["confirmation"]
    turn: Epoch
    id: str = Field(min_length=1, max_length=128)
    phase: Literal["ask", "close", "redirect"]
    question: str = Field(default="", max_length=240)

    @model_validator(mode="after")
    def check_question(self):
        if (self.phase == "ask") != bool(self.question.strip()):
            raise ValueError("Only a new question carries a spoken prompt")
        return self


class Timing(Message):
    event: Literal["timing"]
    name: Literal[
        "visible_ms",
        "stop_ms",
        "playback_ms",
        "first_audible_ms",
        "first_applied_ms",
        "link_arrived_ms",
        "review_ms",
        "approved_ms",
        "review_open_ms",
        "review_clarify_ms",
        "review_cancel_ms",
        "review_redirect_ms",
        "review_expire_ms",
        "review_revoke_ms",
    ]
    turn: int | None = Field(default=None, ge=0)
    ms: float = Field(ge=0, le=3_600_000, allow_inf_nan=False)


Inbound = Annotated[
    Control
    | Observation
    | Controls
    | Audio
    | Submit
    | Cancel
    | Takeover
    | Receipt
    | Confirmation
    | Timing
    | ViewChanged,
    Field(discriminator="event"),
]
MESSAGES = TypeAdapter(Inbound)
