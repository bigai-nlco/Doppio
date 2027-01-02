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

ROOT = Path(__file__).resolve().parent
VERSION = 4
SPEC = ROOT / f"doppio-protocol.v{VERSION}.json"
Counter = Annotated[int, Field(ge=0, le=2**63 - 1)]


class WindowSearch(a.Search):
    """Wire-only narrowing. A model cannot choose or remove the window fence."""

    op: Literal["search_window"]


class CurrentSearch(a.Search):
    op: Literal["search_current"]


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
    | a.Hover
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
    | a.CreateFolder
    | a.OpenFolder
    | a.MoveFolder
    | a.CloseWindow
    | a.PlaceWindow
    | a.Search
    | a.SaveImage
    | a.FileOperation
    | a.KeySequence
    | a.BrowserTab
    | CurrentSearch
    | WindowSearch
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


class PlaybackControl(Envelope):
    event: Literal["playback"]
    phase: Literal["start", "pause", "resume", "discard", "aside", "task_pause", "task_resume"]
    stream: int = Field(ge=0, le=4294967295)
    serial: int = Field(ge=1, le=4294967295)


class Signal(Envelope):
    event: Literal["idle", "release", "listening", "question", "pcm_end"]


class Notice(Envelope):
    event: Literal["status", "pause", "mic_error", "error"]
    message: str
    progress_voice: bool | None = None
    voice_elapsed_ms: int | None = Field(default=None, ge=0)
    playback: Literal["hold", "resume", "discard"] | None = None


class Text(Envelope):
    event: Literal["partial", "utterance"]
    text: str


class Reply(Envelope):
    event: Literal["reply"]
    read_window: str | None = None
    text: str
    spoken: bool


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
    voice_commit: bool | None = None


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
    routine: bool = False
    approval: a.Approval | None = None
    document_focus: WindowKey | None = None
    continue_from: str | None = Field(default=None, min_length=1, max_length=128)

    model_config = ConfigDict(
        json_schema_extra={
            "allOf": [
                {
                    "if": {
                        "required": ["continue_from"],
                        "properties": {"continue_from": {"type": "string"}},
                    },
                    "then": {
                        "required": ["routine"],
                        "properties": {
                            "routine": {"const": True},
                            "document_focus": {"type": "null"},
                            "approval": {"type": "null"},
                            "action": {
                                "properties": {
                                    "op": {"enum": ["key", "type"]},
                                    "key": {"const": "tab"},
                                    "modifiers": {"maxItems": 0},
                                    "origin": {"type": "null"},
                                }
                            },
                        },
                    },
                },
                {
                    "if": {
                        "required": ["document_focus"],
                        "properties": {"document_focus": {"type": "string"}},
                    },
                    "then": {
                        "required": ["routine"],
                        "properties": {
                            "routine": {"const": True},
                            "action": {
                                "properties": {
                                    "op": {
                                        "enum": ["scroll", "key", "type", "select_text", "style_text"]
                                    },
                                    "key": {"enum": ["pageup", "pagedown"]},
                                }
                            },
                        },
                    },
                },
                {
                    "if": {
                        "properties": {
                            "action": {
                                "properties": {
                                    "op": {
                                        "enum": [
                                            "save_image",
                                            "file",
                                            "keys",
                                            "browser_tab",
                                            "search_current",
                                            "create_folder",
                                            "open_folder",
                                            "move_folder",
                                            "close_window",
                                            "place_window",
                                            "search_window",
                                            "hover",
                                        ]
                                    }
                                }
                            }
                        }
                    },
                    "then": {"required": ["routine"], "properties": {"routine": {"const": True}}},
                },
            ],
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
        if self.continue_from and (
            not self.routine
            or self.document_focus
            or self.approval
            or not (
                isinstance(self.action, a.TypeText)
                or isinstance(self.action, a.Key)
                and self.action.key == "tab"
                and not self.action.modifiers
                and not self.action.origin
            )
        ):
            raise ValueError("Invalid field continuation")
        if self.document_focus and (
            not self.routine
            or self.action.op not in {"scroll", "key", "type", "select_text", "style_text"}
            or self.action.op == "key"
            and self.action.key not in {"pageup", "pagedown"}
        ):
            raise ValueError("Invalid document focus")
        if isinstance(self.action, a.Hover) and not self.routine:
            raise ValueError("Hover requires a reviewed foreground target")
        if (
            isinstance(
                self.action,
                (WindowSearch, CurrentSearch, a.BrowserTab, a.FileOperation, a.KeySequence, a.SaveImage),
            )
            and not self.routine
        ):
            raise ValueError("Window search requires an independent review")
        if isinstance(self.action, (a.DesktopLeaf, a.CloseWindow, a.PlaceWindow)) and not self.routine:
            raise ValueError("Window and folder actions require a reviewed user request")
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
        | PlaybackControl
        | Signal
        | Notice
        | Text
        | Reply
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
