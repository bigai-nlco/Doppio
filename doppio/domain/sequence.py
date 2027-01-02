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


class ScrollView(Strict):
    op: Literal["scroll_view"]
    lines: int = Field(ge=-12, le=12)


class Observe(Strict):
    op: Literal["read", "open_created"]


class NativeGesture(KeySequence):
    """A proposal only. A fresh foreground observation and review are required."""

    op: Literal["gesture"]


Continuation = FollowLink | ScrollView | Observe | NativeGesture
CONTINUATION = TypeAdapter(Annotated[Continuation, Field(discriminator="op")])


@dataclass(frozen=True, slots=True, repr=False)
class Proposal:
    call: int
    index: int
    reply: bool
    follows: bool
    step: Plan | Continuation
