"""Interfaces consumed by the controller and individual workflows."""

import asyncio
from collections.abc import AsyncGenerator, Callable
from typing import Protocol

from ..domain.actions import Action, ActionSequence, Approval, Overlay, Plan, WaitCondition
from ..domain.context import DispatchTiming, Frame
from ..domain.decisions import UnconfirmedInsertion
from ..domain.events import WindowEntry

Metric = Callable[[str, float], None]
Transcript = Callable[[str, str], None]
ShortTurn = Callable[[str], bool]
Emit = Callable[..., None]


class Decisions(Protocol):
    async def ask(
        self, state: dict, questions: dict, image: str = "", fmt: str = "jpg"
    ) -> dict[str, str]: ...


class ComputerUse(Protocol):
    async def sequence(
        self, state: dict, image: str, emit: Callable[[Action], None], *, effort: str | None = None
    ) -> ActionSequence: ...

    async def outcome(self, state: dict, question: dict, image: str) -> str: ...


class Reasoning(Protocol):
    async def read_insertion(self, comparison: str) -> str | None: ...

    async def reason(
        self,
        state: dict,
        image: str = "",
        *,
        mode: str = "mac",
        fmt: str = "jpg",
        effort: str | None = None,
    ) -> Plan: ...


class Policy(Decisions, Reasoning, Protocol):
    async def choose_edit(self, state: dict, questions: dict) -> dict[str, str] | None: ...
    async def select(self, plan: Plan, state: dict, image: str = "", fmt: str = "jpg") -> Action: ...


class Voice(Protocol):
    async def recognize(
        self, queue: asyncio.Queue[bytes], emit: Transcript, *, short_turn: ShortTurn
    ) -> None: ...
    def synthesize(self, text: str) -> AsyncGenerator[bytes, None]: ...


class Desktop(Protocol):
    @property
    def invalidated(self) -> asyncio.Event: ...
    @property
    def control_revision(self) -> int: ...
    @property
    def image_revision(self) -> int: ...
    @property
    def modal_active(self) -> bool: ...
    @property
    def frame(self) -> Frame | None: ...
    @property
    def controls(self) -> list[dict]: ...
    @property
    def service(self) -> str | None: ...
    @property
    def editor(self) -> bool: ...
    @property
    def shortcut_scope(self) -> str | None: ...
    def metric(self, name: str, value: float) -> None: ...
    @property
    def windows(self) -> tuple[WindowEntry, ...]: ...
    async def target_window(self, key: str, *, present: bool) -> Frame: ...
    @property
    def timed_input(self) -> bool: ...
    @property
    def dispatch_timing(self) -> DispatchTiming | None: ...
    @property
    def dispatch_attempt(self) -> int: ...
    async def visible_controls(
        self,
        budget: float = 0.45,
        *,
        route_only: bool = False,
        web_document: bool = False,
        after_buttons: set[str] | None = None,
        quiet: float = 0,
    ) -> None: ...
    async def dispatch(
        self,
        action: dict,
        frame: Frame | None,
        *,
        routine: bool = False,
        approval: Approval | None = None,
        document: bool = False,
        continue_from: str | None = None,
    ) -> str: ...
    async def wait_until(self, before: Frame, condition: WaitCondition, ms: int) -> bool: ...
    async def next_frame(
        self, after: int, window: str | None = None, *, require_scan: bool = False
    ) -> Frame: ...
    def edit_evidence(self, before: Frame, pending: UnconfirmedInsertion) -> Frame | None: ...
    async def settle(
        self,
        before: Frame,
        *,
        pace: float = 0,
        response_budget: float = 1.5,
        quiet: float = 0,
        watch_dialog: bool = False,
        destinations: tuple[str, ...] = (),
        require_change: bool = True,
    ) -> Frame: ...


class Presenter(Protocol):
    @property
    def turn(self) -> int: ...
    @property
    def listening(self) -> bool: ...
    def check_current(self) -> None: ...
    def overlay(self, action: Overlay) -> None: ...
    def reply(self, text: str, *, spoken: bool, read_window: str | None = None) -> None: ...
    def emit(self, event: str, **fields) -> None: ...
    def shutdown(self, forget: bool = True) -> None: ...


class TurnDetector(Protocol):
    async def open(self) -> None: ...
    async def ask(self, op: str, raw: bytes = b"") -> dict: ...
    async def predict(self, segment: bytes | bytearray) -> dict: ...
