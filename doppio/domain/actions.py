"""The model can propose data, never code. Shared with the isolated benchmark."""

from typing import Annotated, Literal

from pydantic import Field, PrivateAttr, model_serializer, model_validator

from .memory import RecallQuery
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
        pattern=r"^([a-z0-9]|left|right|up|down|tab|enter|escape|space|backspace|delete|home|end|minus|plus|comma|period|slash|backslash)$"
    )
    modifiers: list[Literal["cmd", "ctrl", "alt", "shift"]] = Field(default_factory=list, max_length=4)

    origin: str | None = Field(default=None, pattern="^[0-9a-f]{16}$")

    @model_validator(mode="after")
    def check_origin(self):
        if self.origin is not None and (self.key != "tab" or self.modifiers not in ([], ["shift"])):
            raise ValueError("Only field traversal can carry a focus binding")
        return self

    @model_serializer(mode="wrap")
    def serialize(self, handler):
        data = handler(self)
        if self.origin is None:
            data.pop("origin", None)
        return data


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


class Wait(Strict):
    op: Literal["wait"]
    ms: int = Field(ge=40, le=5000, default=300)


class Finish(Strict):
    op: Literal["done", "fail", "ask"]


class Open(Strict):
    op: Literal["open"]
    target: str = Field(pattern=r"^[A-Za-z][A-Za-z0-9_.-]{0,90}$")


class Search(Strict):
    """Only search text. The host owns the browser and the destination."""

    op: Literal["search"]
    query: str = Field(min_length=1, max_length=384, pattern=r"^[^\x00-\x1f\x7f]+$")

    @model_validator(mode="after")
    def meaningful(self):
        if not self.query.strip():
            raise ValueError("Empty query")
        return self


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
    | Click
    | Drag
    | CanvasText
    | Scroll
    | Key
    | SelectText
    | StyleText
    | TypeText
    | Fill
    | Insert
    | Revise
    | Wait
    | Finish
    | Open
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


Excerpt = Annotated[str, Field(min_length=1, max_length=120)]


class OutcomeOutline(Strict):
    """Read-only decomposition of a request. No operations or permission fields."""

    subgoals: list[Excerpt] | None = Field(default=None, min_length=2, max_length=6, repr=False)
    phases: list[Excerpt] | None = Field(default=None, min_length=2, max_length=6, repr=False)
    constraints: list[Excerpt] | None = Field(default=None, min_length=1, max_length=6, repr=False)
    ordered: bool = False

    @model_validator(mode="after")
    def one_kind(self):
        if self.phases and self.subgoals:
            raise ValueError("Choose only one outcome representation")
        if not (self.phases or self.subgoals) and self.model_fields_set:
            raise ValueError("Use an empty object for untracked work")
        return self


class Plan(Strict):
    # Origin and authority are separate. Neither is accepted in model JSON.
    _reasoned: bool = PrivateAttr(default=False)
    _routine: Action | None = PrivateAttr(default=None)
    _approval: Approval | None = PrivateAttr(default=None)
    _goal: Literal["gesture", "outcome", "sequence"] | None = PrivateAttr(default=None)
    alternatives: list[Action] = Field(min_length=1, max_length=4)
    subgoals: list[Excerpt] | None = Field(default=None, min_length=1, max_length=6, repr=False)
    phases: list[Excerpt] | None = Field(default=None, min_length=2, max_length=6, repr=False)
    constraints: list[Excerpt] | None = Field(default=None, min_length=1, max_length=6, repr=False)
    ordered: bool = False
    check_phase: bool = False
    stages: (
        list[Annotated[list[Annotated[int, Field(ge=1, le=6)]], Field(min_length=1, max_length=6)]]
        | None
    ) = Field(default=None, min_length=1, max_length=6)
    focus: list[Annotated[int, Field(ge=1, le=6)]] | None = Field(
        default=None, min_length=1, max_length=6
    )
    stage_order: list[Annotated[int, Field(ge=1, le=6)]] | None = Field(
        default=None, min_length=1, max_length=6
    )
    suggest_task: bool = False
    say: str = Field(default="", max_length=500)
    memory: str = Field(default="", max_length=1100)
    more: bool = False

    @model_validator(mode="after")
    def check_captions(self):
        if (self.constraints or self.ordered) and not (self.phases or self.subgoals):
            raise ValueError("Constraints and ordering require outcomes")
        if self.phases and (self.subgoals or self.stages):
            raise ValueError("Use phases or jointly verifiable outcomes")
        if self.check_phase and (
            self.say or not self.more or any(a.op != "wait" for a in self.alternatives)
        ):
            raise ValueError("A phase check must be a silent, nonterminal wait")
        for item in self.alternatives:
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


class WorkflowPlan(Plan):
    """One silent question to the controller, never a dispatchable step."""

    workflow_query: Literal["related", "previous"]

    @model_validator(mode="after")
    def only_query(self):
        if self.model_fields_set != {"alternatives", "workflow_query"} or self.alternatives != [
            Finish(op="done")
        ]:
            raise ValueError("Workflow queries cannot contain proposals or answers")
        return self


class RecallPlan(Plan):
    """A silent request for evidence. Only the read-only planner may parse this variant."""

    recall: RecallQuery

    @model_validator(mode="after")
    def check_request(self):
        if self.model_fields_set != {"alternatives", "recall"} or self.alternatives != [
            Finish(op="done")
        ]:
            raise ValueError("Recall cannot include an answer, a plan or an operation")
        return self


UI_OPS = {"click", "key", "type", "drag", "scroll", "wait", "done", "fail"}
GUIDE_OPS = {"overlay", "wait", "done", "fail"}
