"""Unbound requests for later observations. None is a host action."""

from dataclasses import dataclass
from typing import Annotated, Literal

from pydantic import Field, TypeAdapter

from .actions import KeySequence, Plan
from .schema import Strict

MAX_STEPS = 6


class FollowLink(Strict):
    op: Literal["link"]
    label: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$")


class NamedControl(Strict):
    """A description, never an AX handle or authority to press it."""

    op: Literal["control"]
    label: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$")


class NamedField(Strict):
    op: Literal["field"]
    label: str = Field(min_length=1, max_length=160, pattern=r"^[^\x00-\x1f]+$")
    text: str = Field(
        min_length=1, max_length=1000, pattern=r"^[^\x00-\x1f\x7f-\x9f\u2028\u2029]+$", repr=False
    )


def can_defer_controls(state: dict) -> bool:
    """Only advertise form continuations on a structured, visible surface."""
    ops = state.get("available_ops", ())
    return bool(
        state.get("application_lookup")
        and any(
            (c.get("role") == "AXButton" and "press" in ops)
            or (c.get("role") == "AXEmptyField" and "fill" in ops)
            for c in state.get("controls", ())
        )
    )


def form_continuations(state: dict) -> list[str]:
    if not can_defer_controls(state):
        return []
    return [
        op
        for required, op in (("press", "control"), ("fill", "field"))
        if required in state["available_ops"]
    ]


class ScrollView(Strict):
    op: Literal["scroll_view"]
    lines: int = Field(ge=-12, le=12)


class Observe(Strict):
    op: Literal["read", "open_created"]


class NativeGesture(KeySequence):
    """A proposal only. A fresh foreground observation and review are required."""

    op: Literal["gesture"]


Continuation = FollowLink | ScrollView | Observe | NativeGesture | NamedControl | NamedField
CONTINUATION = TypeAdapter(Annotated[Continuation, Field(discriminator="op")])


@dataclass(frozen=True, slots=True, repr=False)
class Proposal:
    call: int
    index: int
    reply: bool
    follows: bool
    step: Plan | Continuation
    early: bool = False
    requires_completion: bool = False
