"""Session-local observation state, independent of desktop dispatch and model calls."""

import asyncio
import time
from collections import deque
from dataclasses import replace

from ..domain.context import ControlBinding, Frame
from ..domain.decisions import Rejected
from ..domain.events import Controls, Observation, WindowEntry
from ..domain.perception import (
    ChangeKind,
    ModalState,
    ScanStatus,
    SceneChange,
    SceneCondition,
    SceneControl,
    SceneDelta,
    SceneDiff,
    SceneRevision,
    SceneSnapshot,
    SceneWindow,
    scene_diff,
)


class PerceptionService:
    """One event-loop writer. Each notification wakes all readers of that revision."""

    HISTORY_LIMIT = 64

    def __init__(self):
        self._scan = ScanStatus.PENDING
        self._scan_revision = 0
        self._environment = 0
        self._snapshot: SceneSnapshot | None = None
        self._scene_windows: tuple[SceneWindow, ...] = ()
        self._scene_controls: tuple[SceneControl, ...] = ()
        self._generation = object()
        self._started = time.monotonic()
        self._serial = 0
        self._history: deque[SceneChange] = deque(maxlen=self.HISTORY_LIMIT)
        self._updated = asyncio.Event()
        self._changed = asyncio.Event()
        self._last_modal: bool | None = None
        self._stable_since = 0.0
        self.frame: Frame | None = None
        self._windows: tuple[WindowEntry, ...] = ()
        self._controls: list[dict] = []
        self.service: str | None = None
        self.shortcut_scope: str | None = None
        self.editor = False
        self.image_seq = -1
        self._labels_seq = -1
        self._retired_through = -1
        self.surface_seq = -1
        self.last_change: tuple[int, int | None] = (-1, None)
        self.changed_at = 0.0
        self.control_revision = 0
        self._inventory: tuple | None = None
        self._invalidated = asyncio.Event()
        self.dialog_ready = False
        self.modal_active = False

    @property
    def controls(self) -> list[dict]:
        # Legacy workflow projections are mutable. Do not expose the inventory.
        return [item.copy() for item in self._controls]

    @property
    def windows(self) -> tuple[WindowEntry, ...]:
        return tuple(w.model_copy() for w in self._windows)

    @property
    def generation(self) -> object:
        return self._generation

    @property
    def image_revision(self) -> int:
        """Sequence of the most recent distinct paint, excluding heartbeats."""
        return self.last_change[0]

    @property
    def invalidated(self) -> asyncio.Event:
        """Watch one evidence revision without consuming any frame or scan."""
        if self._invalidated.is_set():
            self._invalidated = asyncio.Event()
        return self._invalidated

    def _invalidate_inventory(self) -> None:
        self._invalidated.set()
        self.control_revision += 1
        self._inventory = None
        self.dialog_ready = False

    def snapshot(self) -> SceneSnapshot | None:
        if self.frame is None:
            return None
        if self._snapshot is not None:
            return self._snapshot
        modal = ModalState.UNKNOWN
        if self.modal_active:
            modal = ModalState.PRESENT
        elif self._scan is ScanStatus.COMPLETE:
            modal = ModalState.ABSENT
        self._snapshot = SceneSnapshot(
            self.frame,
            SceneRevision(
                self._generation,
                self._serial,
                self.image_revision,
                self.control_revision,
                self._scan_revision,
                self._environment,
            ),
            self._scene_windows,
            self._scene_controls,
            self.service,
            self.editor,
            self.shortcut_scope,
            modal,
            self._scan,
        )
        return self._snapshot

    def _coverage(self, status: ScanStatus, kinds: set[ChangeKind]) -> None:
        if status is self._scan:
            return
        self._scan = status
        self._scan_revision += 1
        kinds.add(
            {
                ScanStatus.PENDING: ChangeKind.SCAN_PENDING,
                ScanStatus.PARTIAL: ChangeKind.SCAN_PARTIAL,
                ScanStatus.INCOMPLETE: ChangeKind.SCAN_INCOMPLETE,
                ScanStatus.COMPLETE: ChangeKind.SCAN_COMPLETED,
            }[status]
        )

    def changes_since(self, before: SceneSnapshot | SceneRevision) -> SceneDelta:
        revision = before if isinstance(before, SceneRevision) else before.revision
        if revision.generation is not self._generation:
            return SceneDelta(
                (SceneChange(0, -1, self._started, frozenset({ChangeKind.OBSERVATION_REVOKED})),), False
            )
        changes = tuple(change for change in self._history if change.serial > revision.serial)
        return SceneDelta(changes, self._serial - revision.serial == len(changes))

    def _notify_change(self) -> None:
        self._changed.set()
        self._changed = asyncio.Event()

    def _publish(self, kinds: set[ChangeKind]) -> None:
        self._snapshot = None
        if kinds:
            self._notify_change()
            self._serial += 1
            self._environment += 1
            self._stable_since = time.monotonic()
            self._history.append(
                SceneChange(self._serial, self.frame.seq, self._stable_since, frozenset(kinds))
            )
        # Swap the event even on a heartbeat. A heartbeat can prove liveness
        # for a receipt, but cannot advance scene history or restart quiet time.
        self._updated.set()
        self._updated = asyncio.Event()

    async def wait_for(
        self, condition: SceneCondition, *, deadline: float, after: SceneSnapshot | None = None
    ) -> SceneSnapshot:
        """Wait for a current level, optionally requiring newer evidence.

        No heartbeat advances a condition. An intervening surface switch,
        even one already reversed, ends the wait.
        """
        origin = after or self.snapshot()
        async with asyncio.timeout_at(deadline):
            while True:
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                if origin and origin.revision.generation is not self._generation:
                    raise Rejected("Observation revoked.")
                current = self.snapshot()
                if current is None:
                    await self.wait_update()
                    continue
                if origin is None:
                    origin = current
                if (
                    current.frame.surface_seq != origin.frame.surface_seq
                    or not origin.frame.same_surface(current.frame)
                ):
                    raise Rejected("Window changed during observation.")
                if condition.matches(current) and (
                    after is None
                    or not condition.matches(after)
                    or current.revision.scan > after.revision.scan
                    or current.revision.controls > after.revision.controls
                ):
                    return current
                await self.wait_for_change(current, deadline=deadline)

    async def wait_update(self, budget: float | None = None) -> None:
        generation = self._generation
        try:
            async with asyncio.timeout(budget):
                await self._updated.wait()
        except TimeoutError:
            pass
        if generation is not self._generation:
            raise Rejected("Observation revoked.")

    async def wait_for_change(self, before: SceneSnapshot, *, deadline: float) -> SceneSnapshot:
        async with asyncio.timeout_at(deadline):
            while True:
                if before.revision.generation is not self._generation:
                    raise Rejected("Observation revoked.")
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                if self._serial > before.revision.serial:
                    scene = self.snapshot()
                    assert scene is not None
                    return scene
                await self._changed.wait()

    async def wait_until_stable(self, *, quiet: float, deadline: float) -> SceneSnapshot:
        """Wait for a quiet usable image. Stability cannot establish a task result."""
        generation = self._generation
        async with asyncio.timeout_at(deadline):
            while True:
                if asyncio.get_running_loop().time() >= deadline:
                    raise TimeoutError
                remaining = None
                if self.frame and self.frame.image:
                    remaining = self._stable_since + quiet - time.monotonic()
                    if remaining <= 0:
                        scene = self.snapshot()
                        assert scene is not None
                        return scene
                try:
                    async with asyncio.timeout(remaining):
                        await self._changed.wait()
                except TimeoutError:
                    pass
                if generation is not self._generation:
                    raise Rejected("Observation revoked.")

    def revoke(self) -> None:
        self._generation = object()
        self._started = time.monotonic()
        self._serial = 0
        self._history.clear()
        self._notify_change()
        self._invalidated.set()
        self._publish(set())

    def retire_controls(self) -> None:
        self._invalidate_inventory()
        self._clear_controls()
        if self.frame:
            self._retired_through = self.frame.seq
            self.frame = replace(
                self.frame,
                bindings=(),
                control_revision=None,
                tab_origin=None,
                modal_unresolved=bool(self._last_modal or self.frame.modal_unresolved),
            )
            kinds = {ChangeKind.CONTROLS_CHANGED}
            self._coverage(ScanStatus.PENDING, kinds)
            self._publish(kinds)

    def _clear_controls(self) -> None:
        self._labels_seq = -1
        self.dialog_ready = False
        self.modal_active = False
        self._controls = []
        self._scene_controls = ()
        self.shortcut_scope = None
        self.service = None
        self.editor = False

    def reset(self) -> None:
        self.revoke()
        self._invalidate_inventory()
        self.frame = None
        self._windows = ()
        self._scene_windows = ()
        self._scan = ScanStatus.PENDING
        self._scan_revision = 0
        self.image_seq = self.surface_seq = self._retired_through = -1
        self.last_change = (-1, None)
        self._clear_controls()
        self._last_modal = None
        self.changed_at = self._stable_since = 0.0

    def observe(self, msg: Observation) -> None:
        prior = self.frame
        if prior and msg.seq <= prior.seq:
            return
        transition = None
        if msg.rebound_from:
            if (
                not prior
                or msg.rebound_from != prior.target
                or msg.app != prior.app
                or sum(w.key == msg.target and w.front == msg.foreground for w in msg.windows) != 1
                or sum(w.front for w in msg.windows) != 1
            ):
                raise ValueError("Task transition does not match the previous window")
            transition = (msg.binding_turn, msg.rebound_from, prior.surface_seq)
        same = prior is not None and (
            prior.window,
            prior.app,
            prior.target,
            prior.foreground,
            prior.desktop_unavailable,
        ) == (
            msg.window,
            msg.app,
            msg.target,
            msg.foreground,
            msg.desktop_unavailable,
        )
        if not same and not (msg.image or msg.desktop_unavailable):
            raise ValueError("Missing first image for this surface")
        kinds = set()
        if not same:
            kinds.add(ChangeKind.SURFACE_CHANGED)
        if prior and prior.foreground != msg.foreground:
            kinds.add(ChangeKind.FOREGROUND_CHANGED)
        if self._windows != tuple(msg.windows):
            kinds.add(ChangeKind.WINDOWS_CHANGED)
        if not same or msg.desktop_unavailable:
            self._last_modal = None
            self._invalidate_inventory()
        if msg.desktop_unavailable:
            # A display filter may be unavailable on an otherwise clear
            # Finder desktop. Never reuse old screen evidence in that state.
            self.image_seq = -1
            if not same:
                self.surface_seq = msg.seq
            self.last_change = (-1, None)
            self._clear_controls()
            image, captured = "", None
        elif msg.image:
            image, captured = msg.image, msg.captured_at_ns
            self._clear_controls()
            self.image_seq = msg.seq
            if not same:
                self.surface_seq = msg.seq
            if not same or prior.image != image:
                self._invalidated.set()
                kinds.add(ChangeKind.IMAGE_CHANGED)
                self.last_change = msg.seq, captured
                self.changed_at = time.monotonic()
        else:
            # Only the latest image is retained. Its original sequence and capture time
            # survive any number of heartbeat publications, even before the action receipt.
            image, captured = prior.image, prior.captured_at_ns
        if msg.image or msg.desktop_unavailable:
            self._coverage(ScanStatus.PENDING, kinds)
        if ChangeKind.WINDOWS_CHANGED in kinds:
            self._scene_windows = tuple(SceneWindow(w.key, w.name, w.front) for w in msg.windows)
            self._windows = tuple(w.model_copy() for w in msg.windows)
        self.frame = Frame(
            msg.seq,
            msg.window,
            msg.app,
            image,
            time.monotonic(),
            captured,
            msg.target,
            msg.foreground,
            msg.desktop,
            msg.desktop_unavailable,
            self.surface_seq,
            controls_incomplete=bool(same and prior.controls_incomplete),
            incomplete_seq=prior.incomplete_seq if same else -1,
            bindings=prior.bindings if same and not msg.image else (),
            tab_origin=prior.tab_origin if same and not msg.image else None,
            control_revision=prior.control_revision if same and not msg.image else None,
            transition=prior.transition if same else transition,
            modal_unresolved=bool(same and (prior.modal_unresolved or (msg.image and self._last_modal))),
        )
        self._publish(kinds)

    def labels(self, msg: Controls) -> bool:
        """Return true only when a new incomplete scan retired the inventory."""
        frame = self.frame
        if not frame or frame.desktop or frame.window != msg.window:
            return False
        # A scan already in flight at takeover or launch cannot restore
        # discarded controls, even when its pixels and window still match.
        if self._retired_through >= 0 and (msg.seq is None or msg.seq <= self._retired_through):
            return False
        if msg.seq is None:
            # A legacy unsequenced record cannot restore a retired binding.
            if self._labels_seq >= 0 or frame.controls_incomplete:
                return False
        elif not max(self.image_seq, self._labels_seq) <= msg.seq <= frame.seq:
            return False
        elif msg.incomplete:
            if frame.controls_incomplete and msg.seq == frame.incomplete_seq:
                return False
            # Retire pending reviews even if the next scan rediscovers
            # exactly the same controls on unchanged pixels.
            self._invalidate_inventory()
            self._clear_controls()
            self._labels_seq = msg.seq
            self.frame = replace(
                frame,
                controls_incomplete=True,
                incomplete_seq=msg.seq,
                bindings=(),
                tab_origin=None,
                control_revision=None,
            )
            kinds = {ChangeKind.SCAN_INCOMPLETE, ChangeKind.CONTROLS_CHANGED}
            self._coverage(ScanStatus.INCOMPLETE, kinds)
            self._publish(kinds)
            return True
        else:
            if frame.controls_incomplete and (msg.partial or msg.seq <= frame.incomplete_seq):
                return False
            self._labels_seq = msg.seq
        kinds = set()
        complete = msg.seq is not None and not msg.partial
        self._coverage(ScanStatus.COMPLETE if complete else ScanStatus.PARTIAL, kinds)
        modal = any(item.modal for item in msg.items)
        if modal and not self._last_modal:
            kinds.add(ChangeKind.MODAL_APPEARED)
        elif complete and not modal and self._last_modal:
            kinds.add(ChangeKind.MODAL_DISMISSED)
        if modal or complete:
            self._last_modal = modal
        self.modal_active = modal
        self._controls = [
            item.model_dump(exclude_none=True)
            for item in msg.items
            if item.enabled is not False and (not modal or item.modal)
        ]
        self._scene_controls = tuple(SceneControl(**item) for item in self._controls)
        self.shortcut_scope = (
            msg.shortcut_scope if frame.foreground and not modal and msg.seq is not None else None
        )
        self.service = msg.service if frame.app == "com.google.Chrome" else None
        self.editor = bool(self.service and self.service != "other" and msg.editor)
        inventory = (
            self.service,
            self.editor,
            self.shortcut_scope,
            modal,
            complete,
            # An explicit enabled flag can change dialog readiness. Preserve
            # that distinction while ignoring traversal order.
            tuple(sorted(self._scene_controls, key=lambda item: item.id)),
        )
        if self._inventory != inventory:
            kinds.add(ChangeKind.CONTROLS_CHANGED)
            self._invalidated.set()
            self._inventory = inventory
            self.control_revision += 1
        self.frame = replace(
            frame,
            controls_incomplete=frame.controls_incomplete and not complete,
            modal_unresolved=not complete and not modal,
            control_revision=self.control_revision if complete and not modal else None,
            tab_origin=next((c["id"] for c in self._controls if c.get("tab_origin")), None)
            if complete and not modal
            else None,
            bindings=tuple(
                ControlBinding(c["id"], c["role"], c["label"], self.service, self.editor)
                for c in self._controls
                if msg.seq is not None and not modal
            ),
        )
        self.dialog_ready = bool(
            msg.seq is not None
            and frame.foreground
            and modal
            and any(c["role"] == "AXButton" and c.get("enabled") is True for c in self._controls)
        )
        self._publish(kinds)
        return False


class PerceptionView:
    """Reader facade. Consumers cannot ingest frames or signal invalidation."""

    __slots__ = ("__source",)

    def __init__(self, source: PerceptionService):
        self.__source = source

    @property
    def generation(self) -> object:
        return self.__source.generation

    @property
    def frame(self) -> Frame | None:
        return self.__source.frame

    @property
    def windows(self) -> tuple[WindowEntry, ...]:
        return self.__source.windows

    @property
    def controls(self) -> list[dict]:
        return self.__source.controls

    @property
    def service(self) -> str | None:
        return self.__source.service

    @property
    def editor(self) -> bool:
        return self.__source.editor

    @property
    def shortcut_scope(self) -> str | None:
        return self.__source.shortcut_scope

    @property
    def modal_active(self) -> bool:
        return self.__source.modal_active

    @property
    def control_revision(self) -> int:
        return self.__source.control_revision

    @property
    def image_revision(self) -> int:
        return self.__source.image_revision

    def snapshot(self) -> SceneSnapshot | None:
        return self.__source.snapshot()

    def changes_since(self, before: SceneSnapshot | SceneRevision) -> SceneDelta:
        return self.__source.changes_since(before)

    def diff(self, before: SceneSnapshot, after: SceneSnapshot) -> SceneDiff:
        return scene_diff(before, after)

    async def wait_for(
        self, condition: SceneCondition, *, deadline: float, after: SceneSnapshot | None = None
    ) -> SceneSnapshot:
        return await self.__source.wait_for(condition, deadline=deadline, after=after)

    async def wait_for_change(self, before: SceneSnapshot, *, deadline: float) -> SceneSnapshot:
        return await self.__source.wait_for_change(before, deadline=deadline)

    async def wait_until_stable(self, *, quiet: float, deadline: float) -> SceneSnapshot:
        return await self.__source.wait_until_stable(quiet=quiet, deadline=deadline)
