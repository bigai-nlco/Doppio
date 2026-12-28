"""Short-lived bindings for a decision on an already shared desktop."""

import asyncio
import time
from collections.abc import Coroutine
from dataclasses import dataclass

from ...domain.context import Frame
from ..candidates import workspace_controls
from ..ports import Desktop


async def read_current(
    desktop: Desktop, request: Coroutine[None, None, dict[str, str]]
) -> dict[str, str] | None:
    """Race only read-only inference against revocation. Preserve completed vetoes."""
    changed = getattr(desktop, "invalidated", None)
    if not isinstance(changed, asyncio.Event):
        return await request
    decision = asyncio.create_task(request)
    invalidation = asyncio.create_task(changed.wait())
    try:
        await asyncio.wait((decision, invalidation), return_when=asyncio.FIRST_COMPLETED)
        if decision.done():
            return decision.result()
        desktop.metric("review_superseded", 1)
        return None
    finally:
        for task in (decision, invalidation):
            if not task.done():
                task.cancel()
        await asyncio.gather(decision, invalidation, return_exceptions=True)


@dataclass(frozen=True, slots=True, repr=False)
class Observation:
    frame: Frame
    service: str | None
    scope: str | None
    controls: tuple
    revision: int
    paint: int

    @classmethod
    def capture(cls, desktop: Desktop, frame: Frame) -> "Observation":
        return cls(
            frame,
            desktop.service,
            desktop.shortcut_scope,
            workspace_controls(desktop.controls),
            desktop.control_revision,
            desktop.image_revision,
        )

    def current(self, desktop: Desktop, *, transition=False) -> bool:
        """A verified native selection may change pixels on the same editor."""
        latest = desktop.frame
        return bool(
            latest
            and latest.foreground
            and latest.image
            and latest.surface_seq <= self.frame.seq
            and time.monotonic() - self.frame.received < 12
            and (
                latest.continues(self.frame)
                or (
                    self.frame.same_view(latest)
                    and latest.seq >= self.frame.seq
                    and latest.captured_at_ns == self.frame.captured_at_ns
                )
            )
            and (transition or self.paint == desktop.image_revision and self.frame.same_view(latest))
            and self.revision == desktop.control_revision
            and self.service == desktop.service
            and self.scope == desktop.shortcut_scope
            and self.controls == workspace_controls(desktop.controls)
        )


def reviewable(desktop: Desktop, frame: Frame | None) -> bool:
    """Check foreground pixels and reject incomplete scans and dialogs."""
    return bool(
        frame
        and frame.foreground
        and frame.image
        and not frame.controls_incomplete
        and desktop.modal_active is not True
    )
