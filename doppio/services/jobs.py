"""Named replaceable jobs. Retire canceled tasks only after their cleanup has completed."""

import asyncio
from collections.abc import Callable, Coroutine
from typing import Any, TypeVar

T = TypeVar("T")


class Jobs:
    def __init__(self, finished: Callable[[str, BaseException | None], None]):
        self.active: dict[str, asyncio.Task] = {}
        self._outstanding: set[asyncio.Task] = set()
        self._finished = finished
        self._closed = False

    def start(self, name: str, work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        if self._closed:
            work.close()
            raise RuntimeError("Scheduler closed")
        self.cancel(name)
        task = asyncio.create_task(work, name=name)
        self.active[name] = task
        self._outstanding.add(task)
        task.add_done_callback(self._finish)
        return task

    def speculate(self, work: Coroutine[Any, Any, T]) -> asyncio.Task[T]:
        """The candidate owns cancellation. Never replace a prediction claimed by another turn."""
        if self._closed:
            work.close()
            raise RuntimeError("Scheduler closed")
        task = asyncio.create_task(work)
        self._outstanding.add(task)
        task.add_done_callback(self._finish)
        return task

    def _finish(self, task: asyncio.Task) -> None:
        self._outstanding.discard(task)
        name = task.get_name()
        # Always retrieve a failure, including from superseded tasks.
        error = None if task.cancelled() else task.exception()
        if self.active.get(name) is task:
            self.active.pop(name)
            if not task.cancelled():
                self._finished(name, error)

    def cancel(self, name: str) -> None:
        task = self.active.pop(name, None)
        if task and task is not asyncio.current_task():
            task.cancel()

    def cancel_all(self, *, keep: str | None = None) -> None:
        for name in list(self.active):
            if name != keep:
                self.cancel(name)

    async def close(self) -> None:
        self._closed = True
        self.cancel_all()
        pending = self._outstanding.difference({asyncio.current_task()})
        for task in pending:
            if not task.cancelling():
                task.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)
