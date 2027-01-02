"""The model can propose data, never code. Shared with the isolated benchmark."""

import unicodedata
from typing import Annotated, Literal

from pydantic import Field, PrivateAttr, model_serializer, model_validator

from .schema import Strict

Unit = Annotated[float, Field(ge=0, le=1, allow_inf_nan=False)]
Direction = Literal["left", "right", "up", "down"]
Approval = Literal["purchase", "admin"]
APPROVAL_OPS = frozenset({"press", "click", "key", "drag", "type", "fill", "insert"})
MarkColor = (
    Literal[
        "cream",
        "red",
        "blue",
        "green",
        "white",
        "yellow",
        "black",
        "orange",
        "purple",
        "pink",
        "navy",
        "teal",
        "cyan",
        "gray",
        "brown",
    ]
    | Annotated[str, Field(pattern=r"^#[0-9a-fA-F]{6}$")]
)
Background = MarkColor | Literal["auto", "transparent"]
MarkID = Annotated[str, Field(max_length=40, min_length=1)]
MarkSize = Annotated[int, Field(ge=12, le=120)]
CAPTION_ID = "doppio-caption"


class Point(Strict):
    x: Unit
    y: Unit


class Mark(Point):
    id: MarkID
    text: str = Field(default="", max_length=600)
    color: MarkColor = "cream"
    background: Background = "auto"
    background_opacity: Unit = 0.92
    opacity: Unit = 1
    size: MarkSize = 27
    shape: Literal["label", "arrow", "ring", "check", "box", "line", "path"] = "label"
    end: Point | None = None
    target: MarkID | None = None
    points: list[Point] = Field(default_factory=list, max_length=64)
    stroke: float = Field(default=3, ge=1, le=14, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_geometry(self):
        if self.target is not None and (
            self.shape != "arrow" or self.end is not None or self.target in (self.id, CAPTION_ID)
        ):
            raise ValueError("An attached arrow needs one distinct ordinary label")
        if self.shape == "label" and not self.text.strip():
            raise ValueError("A label needs visible text")
        if self.shape in ("box", "line") and self.end is None:
            raise ValueError("A box or line needs an endpoint")
        if self.end:
            if self.shape not in ("arrow", "line", "box"):
                raise ValueError("Unexpected endpoint")
            if self.x == self.end.x and self.y == self.end.y:
                raise ValueError("Coincident endpoints")
            if self.shape == "box" and (self.x == self.end.x or self.y == self.end.y):
                raise ValueError("Empty rectangle")
        if (self.shape == "path") != bool(self.points):
            raise ValueError("Only a path has additional vertices")
        if self.points and all(p.x == self.x and p.y == self.y for p in self.points):
            raise ValueError("Empty path")
        return self


class MarkChange(Strict):
    """Edit named properties while preserving the rest of a retained annotation."""

    id: MarkID
    text: str | None = Field(default=None, max_length=600)
    color: MarkColor | None = None
    background: Background | None = None
    background_opacity: Unit | None = None
    opacity: Unit | None = None
    size: MarkSize | None = None
    stroke: float | None = Field(default=None, ge=1, le=14, allow_inf_nan=False)

    @model_validator(mode="after")
    def check_fields(self):
        if not self.model_dump(exclude={"id"}, exclude_none=True):
            raise ValueError("No change requested")
        return self


class Overlay(Strict):
    op: Literal["overlay"]
    marks: list[Mark] = Field(default_factory=list, max_length=16)
    changes: list[MarkChange] = Field(default_factory=list, max_length=24)
    remove: list[MarkID] = Field(default_factory=list, max_length=24)
    clear: bool = False
    silent: bool = False

    @model_validator(mode="after")
    def reserve_caption(self):
        ids = [m.id for m in self.marks] + [m.id for m in self.changes] + self.remove
        if CAPTION_ID in ids:
            raise ValueError("Use the captions operation for assistant speech")
        if len(set(ids)) != len(ids):
            raise ValueError("Conflicting annotations")
        if self.clear and (self.changes or self.remove):
            raise ValueError("A cleared scene has no previous annotations to edit")
        if not self.clear and not ids:
            raise ValueError("Empty overlay operation")
        return self


class Captions(Strict):
    """Patch the session's subtitle surface. Text comes only from the reviewed reply."""

    op: Literal["captions"]
    enabled: bool | None = None
    silent: bool | None = None
    reset: bool = False
    x: Unit | None = None
    y: Unit | None = None
    size: int | None = Field(default=None, ge=12, le=120)
    color: MarkColor | None = None
    background: Background | None = None
    opacity: Unit | None = None
    background_opacity: Unit | None = None

    @model_validator(mode="after")
    def check_patch(self):
        if not self.reset and not self.model_dump(exclude={"op", "reset"}, exclude_none=True):
            raise ValueError("Specify a subtitle change")
        if self.enabled and self.opacity == 0:
            raise ValueError("Cannot enable an invisible subtitle")
        return self


class Hover(Point):
    op: Literal["hover"]


class Click(Point):
    op: Literal["click"]
    button: Literal["left", "double", "right", "option"] = "left"


class Drag(Point):
    op: Literal["drag"]
    end: Point


class CanvasText(Point):
    """A single new, literal label on a verified drawing surface."""

    op: Literal["canvas_text"]
    text: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]+$")
    color: Literal["black", "red", "green", "blue", "orange"]

    @model_validator(mode="after")
    def visible(self):
        if not self.text.strip():
            raise ValueError("Label must contain visible text")
        return self


class Scroll(Point):
    op: Literal["scroll"]
    lines: int = Field(ge=-25, le=25)


class Key(Strict):
    op: Literal["key"]
    key: str = Field(
        pattern=r"^([a-z0-9]|left|right|up|down|tab|enter|escape|space|backspace|delete|home|end|pageup|pagedown|minus|plus|comma|period|slash|backslash)$"
    )
    modifiers: list[Literal["cmd", "ctrl", "alt", "shift"]] = Field(default_factory=list, max_length=4)

    origin: str | None = Field(default=None, pattern="^[0-9a-f]{16}$")

    @model_validator(mode="after")
    def check_origin(self):
        if self.key in {"pageup", "pagedown"} and self.modifiers:
            raise ValueError("Page navigation cannot carry modifiers")
        if self.origin is not None and (self.key != "tab" or self.modifiers not in ([], ["shift"])):
            raise ValueError("Only field traversal can carry a focus binding")
        return self

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.origin is None:
            data.pop("origin", None)
        return data


class KeySequence(Strict):
    """One short modal interaction. Arbitrary modifiers or embedded scripts are invalid."""

    op: Literal["keys"]
    keys: list[
        Annotated[
            str,
            Field(
                pattern=r"^(shift\+[a-z]|[a-z0-9]|minus|period|left|right|up|down|enter|escape|tab|space)$"
            ),
        ]
    ] = Field(min_length=2, max_length=16)

    @model_validator(mode="after")
    def single_commit(self):
        if any(k.startswith("shift+") for k in self.keys[1:]):
            raise ValueError("A modified shortcut may only begin a gesture")
        if "enter" in self.keys[:-1] or "escape" in self.keys[:-1]:
            raise ValueError("Reobserve before the next command")
        return self


class BrowserTab(Strict):
    op: Literal["browser_tab"]
    verb: Literal["previous", "close"]


class FileOperation(Strict):
    op: Literal["file"]
    verb: Literal["create", "open", "append", "rename", "copy", "move", "trash", "restore"]
    kind: Literal["file", "folder"]
    base: Literal["desktop", "current"]
    name: str = Field(max_length=180)
    parent: str = Field(default="", max_length=180)
    destination: str = Field(default="", max_length=180)
    new_name: str = Field(default="", max_length=180)
    text: str = Field(default="", max_length=16000, repr=False)

    def matches(self, objective: str) -> bool:
        return objective == self.verb + "_" + self.kind

    @model_validator(mode="after")
    def verify_object(self):
        for part in (self.name, self.parent, self.destination, self.new_name):
            if (
                part.startswith((".", "~"))
                or part != part.strip()
                or part.casefold().endswith((".app", ".bundle", ".pkg", ".framework"))
                or any(c in "/\\:" or unicodedata.category(c).startswith("C") for c in part)
            ):
                raise ValueError("Invalid workspace component")
        if not self.name and self.verb != "create":
            raise ValueError("Missing source")
        if (
            self.verb == "rename"
            and not self.new_name
            or self.verb in {"copy", "move"}
            and not (self.destination or self.new_name)
        ):
            raise ValueError("Missing destination")
        if (
            self.text
            and (self.kind != "file" or self.verb not in {"append", "create"})
            or self.verb == "append"
            and not self.text
        ):
            raise ValueError("Incompatible payload")
        if (
            self.new_name
            and self.verb not in {"rename", "copy", "move"}
            or self.destination
            and self.verb not in {"move", "copy"}
        ):
            raise ValueError("Unexpected destination")
        return self


class StyleText(Strict):
    """Set a style on a previously verified exact selection once."""

    op: Literal["style_text"]
    style: Literal["bold", "italic", "underline"]
    enabled: bool


class SelectText(Strict):
    """Select one visible, verbatim span in the focused editor."""

    op: Literal["select_text"]
    text: str = Field(min_length=1, max_length=120, pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]+$")
    then: StyleText | None = None

    @model_validator(mode="after")
    def visible(self):
        if not self.text.strip() or self.text != self.text.strip():
            raise ValueError("Select visible text without surrounding whitespace")
        return self


class TypeText(Strict):
    op: Literal["type"]
    text: str = Field(min_length=1, max_length=2000, pattern=r"^[^\x00-\x08\x0b-\x1f\x7f]+$")


class FieldEntry(Strict):
    id: str = Field(pattern=r"^[0-9a-f]{16}$")
    text: str = Field(min_length=1, max_length=1000, pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]+$")


class Insert(FieldEntry):
    """Insert at a verified caret in one named editor, never replace a selection."""

    op: Literal["insert"]


class Revise(Strict):
    """Review one change to a proven, still-focused insertion."""

    op: Literal["revise"]
    id: str = Field(pattern=r"^[0-9a-f]{16}$")
    before: str = Field(min_length=1, max_length=1000, pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]+$")
    after: str = Field(max_length=1000, pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]*$")

    @model_validator(mode="after")
    def changed(self):
        if self.before == self.after:
            raise ValueError("A revision must change the insertion")
        return self


class Fill(Strict):
    op: Literal["fill"]
    fields: list[FieldEntry] = Field(min_length=1, max_length=4)

    @model_validator(mode="after")
    def unique_fields(self):
        if len({entry.id for entry in self.fields}) != len(self.fields):
            raise ValueError("Each field may only be filled once")
        return self


class ControlCondition(Strict):
    kind: Literal["control_available", "control_gone"]
    role: str = Field(min_length=1, max_length=128)
    label: str = Field(min_length=1, max_length=512)


class TransitionCondition(Strict):
    kind: Literal["focus_changed", "modal_changed"]


class RegionCondition(Strict):
    kind: Literal["region_changed", "region_stable"]
    x: Unit
    y: Unit
    width: Unit
    height: Unit

    @model_validator(mode="after")
    def check_bounds(self):
        if not self.width or not self.height or self.x + self.width > 1 or self.y + self.height > 1:
            raise ValueError("Wait region must fit inside the shared window")
        return self


WaitCondition = Annotated[
    ControlCondition | TransitionCondition | RegionCondition, Field(discriminator="kind")
]


class Wait(Strict):
    op: Literal["wait"]
    ms: int = Field(ge=40, le=5000, default=300)
    until: WaitCondition | None = Field(default=None, exclude_if=lambda value: value is None)


class Finish(Strict):
    op: Literal["done", "fail", "ask"]


class PlaceWindow(Strict):
    """Host-only operation, unavailable to model-generated Plans."""

    op: Literal["place_window"]
    side: Literal["left", "right"]


class CloseWindow(Strict):
    op: Literal["close_window"]


class Open(Strict):
    op: Literal["open"]
    target: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,90}$")


class DesktopLeaf(Strict):
    """One direct child of the OS desktop, never a filesystem path."""

    target: Literal["desktop"]
    name: str = Field(max_length=100, pattern=r"^[^/\\:\x00-\x1f\x7f]*$")

    @model_validator(mode="after")
    def leaf_only(self):
        if (
            self.name.strip() != self.name
            or self.name.startswith(".")
            or self.name.endswith(".")
            or any(unicodedata.category(c) in {"Cc", "Cf", "Zp", "Zl"} for c in self.name)
            or len(self.name.encode()) > 240
        ):
            raise ValueError("Invalid folder name")
        return self


class CreateFolder(DesktopLeaf):
    op: Literal["create_folder"]


class MoveFolder(DesktopLeaf):
    op: Literal["move_folder"]
    destination: str = Field(min_length=1, max_length=100, pattern=r"^[^/\\:\x00-\x1f\x7f]*$")

    @model_validator(mode="after")
    def distinct(self):
        DesktopLeaf(target=self.target, name=self.destination)
        if not self.name or self.name.casefold() == self.destination.casefold():
            raise ValueError("Expected two different desktop directories")
        return self


class OpenFolder(DesktopLeaf):
    op: Literal["open_folder"]
    selection: Literal["named", "last_created", "unique"]

    @model_validator(mode="after")
    def unambiguous(self):
        if bool(self.name) != (self.selection == "named"):
            raise ValueError("Only a named request takes a leaf")
        return self


class Search(Strict):
    """Only search text. The host owns the browser and the destination."""

    op: Literal["search"]
    query: str = Field(min_length=1, max_length=384, pattern=r"^[^\x00-\x1f\x7f]+$")

    @model_validator(mode="after")
    def meaningful(self):
        if not self.query.strip():
            raise ValueError("Empty query")
        return self


class SaveImage(Strict):
    """A visible public resource handle with a host-derived filename."""

    op: Literal["save_image"]
    id: str = Field(pattern=r"^[0-9a-f]{16}$")
    base: Literal["desktop", "downloads"]


class Press(Strict):
    op: Literal["press"]
    id: str = Field(pattern=r"^[0-9a-f]{16}$")


class Play(Strict):
    op: Literal["play"]
    directions: list[Direction] = Field(default_factory=list, max_length=32)
    autonomous: bool = False
    interval_ms: int = Field(ge=60, le=3000, default=260)


class Track(Strict):
    op: Literal["track"]
    instruction: str = Field(min_length=2, max_length=200)
    seconds: int = Field(ge=1, le=65, default=60)


class Clock(Strict):
    op: Literal["clock"]
    style: Literal["school", "railway"]
    size: int = Field(default=800, ge=300, le=1600)
    ticking: bool = False
    create: bool = False


class Scan(Strict):
    op: Literal["scan"]
    subject: str = Field(min_length=2, max_length=220)
    start: float = Field(default=0, ge=0, le=86400, allow_inf_nan=False)
    end: float | None = Field(default=None, gt=0, le=86400, allow_inf_nan=False)
    samples: int = Field(default=24, ge=2, le=48)


class Video(Strict):
    op: Literal["video"]
    seconds: float = Field(ge=0, le=86400, allow_inf_nan=False)
    play: bool = False


class Paragraph(Strict):
    text: str = Field(max_length=1000)
    font: Literal["Arial", "Georgia", "Comic Sans MS", "Verdana", "Courier New", "Times New Roman"] = (
        "Arial"
    )
    size: int = Field(default=16, ge=10, le=48)


class Mail(Strict):
    op: Literal["compose"]
    subject: str = Field(max_length=200)
    paragraphs: list[Paragraph] = Field(max_length=20)
    underline: str = Field(default="", max_length=80)


class Send(Strict):
    op: Literal["send"]


class SendVisible(Point):
    """A single, visible send control with material details for operator review."""

    op: Literal["send_visible"]
    recipient: str = Field(min_length=1, max_length=254, pattern=r"^[^\x00-\x1f\x7f]+$")
    subject: str = Field(max_length=200, pattern=r"^[^\x00-\x1f\x7f]*$")


class Round(Strict):
    op: Literal["round"]
    left: str = Field(min_length=1, max_length=40)
    right: str = Field(min_length=1, max_length=40)
    capture_if: Literal["left", "right", "never"] = "never"
    shutter: Point | None = None
    show_gesture: bool = False

    @model_validator(mode="after")
    def check_capture(self):
        if (self.shutter is None) != (self.capture_if == "never"):
            raise ValueError("A shutter target and a conditional photo request must occur together")
        if self.left.casefold().strip() == self.right.casefold().strip():
            raise ValueError("Players need distinct score labels")
        return self


Action = Annotated[
    Overlay
    | Captions
    | Hover
    | Click
    | Drag
    | CanvasText
    | Scroll
    | Key
    | FileOperation
    | KeySequence
    | SelectText
    | StyleText
    | TypeText
    | Fill
    | Insert
    | Revise
    | Wait
    | Finish
    | Open
    | CloseWindow
    | CreateFolder
    | OpenFolder
    | MoveFolder
    | Search
    | Press
    | Play
    | Track
    | Clock
    | Scan
    | Video
    | Mail
    | Send
    | SendVisible
    | Round,
    Field(discriminator="op"),
]


class ActionSequence(Strict):
    """Ordered operations, never alternatives. A navigation ends this observation's scope."""

    actions: list[Action] = Field(min_length=1, max_length=6)
    say: str = Field(default="", max_length=500)
    memory: str = Field(default="", max_length=1100)

    @model_validator(mode="after")
    def structure(self):
        for index, action in enumerate(self.actions):
            if isinstance(action, (Finish, Captions, Overlay)) and len(self.actions) != 1:
                raise ValueError("A terminal response cannot accompany input")
            if isinstance(action, Key) and action.origin:
                raise ValueError("Only the host can bind keyboard focus")
            if (
                isinstance(action, (Open, Search, Revise, Captions, Overlay))
                and index != len(self.actions) - 1
            ):
                raise ValueError("Obtain a new observation before continuing")
            if action.op == "ask" and not self.say.strip():
                raise ValueError("Missing question")
            if isinstance(action, SelectText) and action.then:
                raise ValueError("List selection and formatting as separate steps")
        return self


class Plan(Strict):
    # Origin and authority are separate. Neither is accepted in model JSON.
    _reasoned: bool = PrivateAttr(default=False)
    _enter_created: bool = PrivateAttr(default=False)
    _search_goal: Literal["destination", "answer", "inspect", "lookup", "stop"] | None = PrivateAttr(
        default=None
    )
    _routine: Action | None = PrivateAttr(default=None)
    _approval: Approval | None = PrivateAttr(default=None)
    _goal: Literal["gesture", "outcome", "sequence"] | None = PrivateAttr(default=None)
    alternatives: list[Action] = Field(min_length=1, max_length=4)
    say: str = Field(default="", max_length=500)
    memory: str = Field(default="", max_length=1100)
    more: bool = False

    @model_validator(mode="after")
    def check_captions(self):
        for item in self.alternatives:
            if isinstance(item, (DesktopLeaf, CloseWindow, FileOperation)) and (
                len(self.alternatives) != 1 or self.say or self.more
            ):
                raise ValueError("Window close or folder action must be a single silent final step")
            if isinstance(item, (SelectText, StyleText)) and (
                len(self.alternatives) != 1 or self.say or (self.more and isinstance(item, StyleText))
            ):
                raise ValueError("Exact text needs one silent proposal")
            if isinstance(item, Revise) and self.more:
                raise ValueError("A revision is terminal")
            if isinstance(item, (Fill, Insert, Revise)) and len(self.alternatives) != 1:
                raise ValueError("Field entry requires a single proposal")
            if item.op in {"send", "send_visible"} and (len(self.alternatives) != 1 or self.more):
                raise ValueError("A send must be the only and final operation")
            if item.op == "ask" and (len(self.alternatives) != 1 or not self.say.strip() or self.more):
                raise ValueError("Ask one question and wait for a new user turn")
            if isinstance(item, Captions):
                if len(self.alternatives) != 1:
                    raise ValueError("Review one caption change at a time")
                if item.enabled and not self.say.strip():
                    raise ValueError("An enabled caption needs a reply")
        return self


UI_OPS = {"click", "key", "type", "drag", "scroll", "wait", "done", "fail"}
GUIDE_OPS = {"overlay", "wait", "done", "fail"}
