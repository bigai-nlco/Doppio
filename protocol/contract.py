"""Versioned wire contract. Reuse the agent's inbound and action models verbatim."""

import argparse
import json
from pathlib import Path
from typing import Annotated, Literal

from pydantic import ConfigDict, Field, TypeAdapter, model_validator

from doppio.adapters.stdio import MAX_LINE
from doppio.domain import actions as a
from doppio.domain.events import MESSAGES, Epoch, Window, WindowKey
from doppio.domain.schema import Strict
from doppio.domain.tasks import TASK_LIMIT, ReceiptState, Status

ROOT = Path(__file__).resolve().parent
VERSION = 2
SPEC = ROOT / f"doppio-protocol.v{VERSION}.json"
Counter = Annotated[int, Field(ge=0, le=2**63 - 1)]


class Move(Strict):
    op: Literal["move"]
    direction: a.Direction


class Hit(a.Point):
    op: Literal["hit"]


class Sample(Strict):
    op: Literal["sample"]
    seconds: float = Field(ge=0, le=86400, allow_inf_nan=False)


class Photo(a.Point):
    op: Literal["photo"]
    winner: str = Field(min_length=1, max_length=40)


# Exclude conversational, overlay and wait operations. The last four are lease-only.
DesktopAction = Annotated[
    a.Click
    | a.Drag
    | a.CanvasText
    | a.Scroll
    | a.Key
    | a.SelectText
    | a.StyleText
    | a.TypeText
    | a.Fill
    | a.Insert
    | a.Revise
    | a.Press
    | a.Open
    | a.Search
    | a.Play
    | a.Track
    | a.Clock
    | a.Scan
    | a.Video
    | a.Mail
    | a.Send
    | a.SendVisible
    | a.Round
    | Move
    | Hit
    | Sample
    | Photo,
    Field(discriminator="op"),
]


class Envelope(Strict):
    epoch: Counter
    turn: Counter


class Fatal(Strict):
    event: Literal["fatal"]
    message: str


class Ready(Envelope):
    event: Literal["ready"]
    endpoints: dict[str, str]
    missing: list[str]
    minutes: int = Field(ge=1, le=240)


class Signal(Envelope):
    event: Literal["idle", "release", "listening", "question", "pcm_end"]


class Notice(Envelope):
    event: Literal["status", "pause", "mic_error", "error"]
    message: str


class Text(Envelope):
    event: Literal["partial", "utterance"]
    text: str


class Reply(Envelope):
    event: Literal["reply"]
    text: str
    spoken: bool


class Milestone(Strict):
    step: Counter
    operation: str = Field(pattern="^[a-z_]{1,32}$")
    outcome: Literal["pending", "unconfirmed", "acknowledged", "observed"]


class TaskRow(Strict):
    parent: int | None = Field(default=None, gt=0, le=2**63 - 1)
    bookmark: str | None = Field(default=None, pattern="^[0-9a-f]{32}$")
    handoff: bool = False
    resumable: bool = False
    progress: list[Milestone] = Field(default_factory=list, max_length=12)
    id: int = Field(gt=0, le=2**63 - 1)
    title: str = Field(max_length=72)
    status: Status
    steps: Counter
    proposals: Counter
    receipt: ReceiptState


class TaskSpan(Strict):
    turn: Counter
    id: int = Field(gt=0, le=2**63 - 1)
    start: int = Field(ge=0, lt=20000)
    end: int = Field(gt=0, le=20000)


class TaskSnapshot(Envelope):
    started: TaskSpan | None = None
    queued: TaskSpan | None = None
    amendment: TaskSpan | None = None
    clarifying: bool = False
    resumed: int | None = Field(default=None, gt=0, le=2**63 - 1)
    revised: int | None = Field(default=None, gt=0, le=2**63 - 1)
    automatic: bool = False
    event: Literal["tasks"]
    items: list[TaskRow] = Field(max_length=TASK_LIMIT)

    @model_validator(mode="after")
    def check_task_bindings(self):
        if self.clarifying and any((self.revised, self.queued, self.resumed, self.started)):
            raise ValueError("A clarification cannot apply a task binding")
        for clause in (self.amendment, self.queued, self.started):
            if clause and (clause.turn > self.turn or clause.start >= clause.end):
                raise ValueError("Invalid source range for task binding")
        if self.amendment and self.amendment.id != self.revised:
            raise ValueError("An amendment must name the revised row")
        if self.queued is not None:
            span = self.queued
            rows = [row for row in self.items if row.id == span.id]
            if (
                self.resumed is not None
                or self.revised is not None
                or len(rows) != 1
                or rows[0].status != "paused"
                or rows[0].bookmark
                or rows[0].parent
                or rows[0].handoff
                or rows[0].steps
                or rows[0].proposals
                or rows[0].receipt != "none"
                or rows[0].progress
            ):
                raise ValueError("A queued span requires a newly paused task")
        if self.started and (
            self.queued or self.resumed or sum(row.id == self.started.id for row in self.items) != 1
        ):
            raise ValueError("A started span requires a unique task and no other binding")
        active = self.started.id if self.started else self.resumed
        if active is not None:
            running = [row for row in self.items if row.status == "running"]
            if (
                self.revised is not None
                or len(running) != 1
                or running[0].bookmark
                or running[0].id != active
            ):
                raise ValueError("Start or resume requires one matching live running task")
        if self.revised is not None and not any(
            row.id == self.revised
            and not row.bookmark
            and row.status in {"paused", "waiting", "review", "running"}
            for row in self.items
        ):
            raise ValueError("Revision requires a live task")
        return self


class ConfirmationOnset(Envelope):
    event: Literal["confirmation_onset"]
    id: str = Field(min_length=1, max_length=128)


class ConfirmationText(Envelope):
    event: Literal["confirmation_text"]
    id: str = Field(min_length=1, max_length=128)
    text: str = Field(min_length=1, max_length=5000)


class Invalidate(Envelope):
    event: Literal["invalidate"]
    takeover: Epoch | None = None
    aside: bool = False


class FrameAck(Envelope):
    event: Literal["frame_ack"]
    seq: Counter


class Scene(Envelope):
    event: Literal["overlay"]
    window: Window | None = None
    marks: list[a.Mark] = Field(max_length=25)


class Playback(Envelope):
    event: Literal["pcm"]
    pcm: str = Field(min_length=1, max_length=5120)
    confirmation: str | None = Field(default=None, min_length=1, max_length=128)


class Metric(Envelope):
    event: Literal["metric"]
    name: str = Field(min_length=1)
    ms: float = Field(ge=0, allow_inf_nan=False)


class BoundRequest(Envelope):
    epoch: Epoch
    id: str = Field(min_length=1, max_length=128)
    window: Window
    seq: Counter


class Proposal(BoundRequest):
    event: Literal["action"]
    action: DesktopAction
    literal_task: int | None = Field(default=None, gt=0, le=2**63 - 1)
    routine: bool = False
    approval: a.Approval | None = None

    model_config = ConfigDict(
        json_schema_extra={
            "if": {"required": ["approval"], "properties": {"approval": {"type": "string"}}},
            "then": {
                "properties": {
                    "routine": {"const": False},
                    "action": {"properties": {"op": {"enum": sorted(a.APPROVAL_OPS)}}},
                }
            },
        }
    )

    @model_validator(mode="after")
    def verified_scope(self):
        if self.literal_task is not None and self.action.op != "select_text":
            raise ValueError("Only a selection can reference a task literal")
        if self.approval and (self.routine or self.action.op not in a.APPROVAL_OPS):
            raise ValueError("Invalid approval scope")
        return self


class TargetWindow(BoundRequest):
    event: Literal["target_window"]
    key: WindowKey
    present: bool


OUTBOUND = TypeAdapter(
    Annotated[
        Fatal
        | Ready
        | Signal
        | Notice
        | Text
        | Reply
        | TaskSnapshot
        | ConfirmationOnset
        | ConfirmationText
        | Invalidate
        | FrameAck
        | Scene
        | Playback
        | Metric
        | Proposal
        | TargetWindow,
        Field(discriminator="event"),
    ]
)
ADAPTERS = {"client": MESSAGES, "service": OUTBOUND}


def schema() -> dict:
    directions, common = TypeAdapter.json_schemas(
        [(side, "validation", adapter) for side, adapter in ADAPTERS.items()]
    )
    defs = common["$defs"]
    for (side, _), definition in directions.items():
        defs[side] = definition
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": f"urn:doppio:protocol:v{VERSION}",
        "title": "Doppio inherited pipes",
        "x-client-record-bytes": MAX_LINE,
        "oneOf": [{"$ref": f"#/$defs/{side}"} for side in ADAPTERS],
        "$defs": defs,
    }


def render() -> str:
    return json.dumps(schema(), ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--write", action="store_true", help="Regenerate the schema for review")
    args = parser.parse_args()
    expected = render()
    if args.write:
        SPEC.write_text(expected, encoding="utf-8")
    elif not SPEC.is_file() or SPEC.read_text(encoding="utf-8") != expected:
        raise SystemExit("Protocol drift. Review the changes and run make protocol-schema.")


if __name__ == "__main__":
    main()
