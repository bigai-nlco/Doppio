"""Task-local correlation for asynchronous inference. Never store request contents."""

import asyncio
from contextlib import contextmanager
from contextvars import ContextVar
from functools import wraps
from itertools import count

from ..domain.decisions import Uncertain

_numbers = count(1)
_trace: ContextVar[tuple[int, int, int]] = ContextVar("inference", default=(0, 0, 0))
_commit: ContextVar[asyncio.Event | None] = ContextVar("speech_commit", default=None)


def identifier() -> int:
    return next(_numbers)


def speculative() -> bool:
    gate = _commit.get()
    return gate is not None and not gate.is_set()


async def wait_for_commit() -> None:
    """Only the owner of a matching transcript can release a pending resolution."""
    if gate := _commit.get():
        await gate.wait()


def identifiers() -> dict[str, int]:
    hypothesis, parent, span = _trace.get()
    if not span:
        return {}
    return dict(hypothesis=hypothesis, parent=parent, span=span, provisional=int(speculative()))


@contextmanager
def prediction(hypothesis: int, gate: asyncio.Event):
    token = _trace.set((hypothesis, 0, hypothesis))
    commit = _commit.set(gate)
    try:
        yield
    finally:
        _commit.reset(commit)
        _trace.reset(token)


@contextmanager
def decision_group():
    """Keep an optional resolution and its originating Jev vote under one parent."""
    hypothesis, _, parent = _trace.get()
    token = _trace.set((hypothesis, parent, identifier()))
    try:
        yield
    finally:
        _trace.reset(token)


def timed(name: str):
    """Stamp each call separately even when concurrent or cancelled after takeover."""

    def decorate(method):
        @wraps(method)
        async def call(self, *args, **kwargs):
            hypothesis, _, parent = _trace.get()
            token = _trace.set((hypothesis, parent, identifier()))
            try:
                self.metric(name + "_started", 1)
                return await method(self, *args, **kwargs)
            except asyncio.CancelledError:
                self.metric(name + "_cancelled", 1)
                raise
            except Uncertain:
                self.metric(name + "_abstained", 1)
                raise
            except Exception:
                self.metric(name + "_failed", 1)
                raise
            finally:
                _trace.reset(token)

        return call

    return decorate
