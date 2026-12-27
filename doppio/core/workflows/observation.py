"""Short-lived bindings for a decision on an already shared desktop."""

import asyncio
from collections.abc import Coroutine

from ..evidence import Observation as Observation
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
