"""Read-only conditions for a single wait. A match can only wake the planner."""

import asyncio
import time
from dataclasses import dataclass

from ...domain.actions import ControlCondition, RegionCondition, TransitionCondition, WaitCondition
from ...domain.context import Frame, WaitScan
from ..perception import region_sample


@dataclass(slots=True, repr=False)
class ConditionMonitor:
    condition: WaitCondition
    initial: bool | str | None = None
    sample: tuple[tuple[int, int], bytes] | None = None
    last_image: str = ""
    moved: float | None = None
    movement_seq: int = -1

    async def ready(self, before: Frame, frame: Frame) -> bool:
        condition = self.condition
        if isinstance(condition, RegionCondition):
            return await self._region(condition, before, frame)
        # A transition may already have happened while the planner was running.
        # Use the original scan only to seed the comparison, never as a live match.
        if self.initial is None and before.wait_scan and condition.kind != "control_available":
            self._scan(condition, before.wait_scan)
        return self._scan(condition, frame.wait_scan) if frame.wait_scan else False

    def _scan(self, condition: ControlCondition | TransitionCondition, scan: WaitScan) -> bool:
        if isinstance(condition, ControlCondition):
            matches = any(c.role == condition.role and c.label == condition.label for c in scan.bindings)
            if condition.kind == "control_available":
                return matches
            # A sheet can hide the parent menu without removing a control.
            if self.initial is None and matches:
                self.initial = scan.modal
            return self.initial is scan.modal and not matches
        if condition.kind == "modal_changed":
            if self.initial is None:
                self.initial = scan.modal
            return self.initial != scan.modal
        focused = [c.id for c in scan.bindings if c.role == "AXFocusedField" or c.id == scan.tab_origin]
        if len(focused) != 1:
            return False
        if self.initial is None:
            self.initial = focused[0]
        return self.initial != focused[0]

    async def _region(self, condition: RegionCondition, before: Frame, frame: Frame) -> bool:
        if frame.seq <= before.seq or (
            before.captured_at_ns is not None and not frame.continues(before)
        ):
            return False
        if self.sample is None:
            self.sample = await asyncio.to_thread(region_sample, before.image, condition)
            if self.sample is None:
                return False
            self.last_image = before.image
        if self.last_image != frame.image:
            latest = await asyncio.to_thread(region_sample, frame.image, condition)
            if latest is None or latest[0] != self.sample[0]:
                self.moved = None
                return False
            # Ignore isolated compression noise. Compare to the last significant
            # sample so small incremental changes can accumulate.
            previous, current = self.sample[1], latest[1]
            changed = sum(abs(a - b) >= 16 for a, b in zip(previous, current, strict=True))
            # Once movement is established, even a smaller progress increment
            # postpones the next inspection. Keep isolated pixel noise out.
            threshold = 0.02 if self.moved is None else 0.002
            if changed >= len(current) * threshold:
                if condition.kind == "region_changed":
                    return True
                self.moved = time.monotonic()
                self.movement_seq = frame.seq
                self.sample = latest
            self.last_image = frame.image
        # Require a later observation after movement, even for a constant crop.
        return (
            self.moved is not None
            and frame.seq > self.movement_seq
            and time.monotonic() - self.moved >= 0.1
        )
