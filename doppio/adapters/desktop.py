"""Native desktop boundary. Only acknowledged proposals can advance the controller."""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import replace
from typing import Literal

from ..core.candidates import workspace_controls
from ..core.ports import Emit, Metric
from ..core.workflows.waiting import ConditionMonitor
from ..domain.actions import APPROVAL_OPS, Approval, WaitCondition
from ..domain.context import ControlBinding, DispatchTiming, Frame, WaitScan
from ..domain.decisions import (
    BoardNotPosted,
    ButtonNotPosted,
    FieldNotPosted,
    InputRefused,
    MissingTarget,
    Rejected,
    SheetClosed,
    UnconfirmedInsertion,
    UnverifiedReaction,
    ViewNotPosted,
)
from ..domain.events import Controls, Observation, Receipt, WindowEntry
from ..metrics import NAMES

_TYPING_SETTLE_SECONDS = 0.8
_REFUSALS = {
    "repaint": "The target area is still changing.",
    "held": "Release the mouse button or modifier keys to continue.",
    "obscured": "The intended control is covered.",
    "foreground": "The task window needs to be in front.",
    "background": "The button is unavailable in the background.",
    "target": "The requested control or window changed.",
    "permission": "Desktop control or its permissions changed.",
    "expired": "The observation expired before input.",
    "interrupted": "Input was interrupted.",
}
_REVIEW_FAILURES = {
    "Review expired": ("review_expired", "That confirmation expired."),
    "Review authority changed": ("review_revoked", "Desktop control stopped before the action."),
    "Review permission changed": ("review_permission", "Desktop permissions changed before the action."),
    "Review protected input": ("review_protected", "Protected input is active."),
    "Review window changed": ("review_window", "The reviewed window changed."),
    "Review foreground changed": ("review_foreground", "The reviewed window lost focus."),
    "Review image changed": ("review_image", "The reviewed view changed before the action."),
}
_FOCUS_FAILURES = {
    "Text editor inactive": "text_focus_inactive",
    "Text foreground changed": "text_focus_foreground",
    "Text focus changed": "text_focus_changed",
    "Text focus other control": "text_focus_control",
    "Text focus other application": "text_focus_foreign",
}
_TEXT_FAILURES = {
    "Text request unavailable": ("text_request", "Name the exact text in your request."),
    "Text focus unavailable": ("text_focus", "Focus the editor containing the text."),
    "Text focus conflict": (
        "text_focus_conflict",
        "The system and application disagree on the active editor.",
    ),
    **{
        result: ("text_focus_conflict", "Focus the intended editor and try again.")
        for result in _FOCUS_FAILURES
    },
    "Text editor unavailable": ("text_editor", "The focused control isn't an eligible text editor."),
    "Text ownership changed": ("text_owner", "The editor or its document changed."),
    "Style indicator changed": (
        "style_changed",
        "The formatting indicator changed during verification.",
    ),
    "Style state unavailable": (
        "style_unavailable",
        "I couldn't verify a uniform style for the selection.",
    ),
    "Text range unavailable": ("text_range", "I couldn't verify a visible text range in this editor."),
    "Text bounds unavailable": ("text_bounds", "I couldn't verify the position of the requested text."),
    "Text selection unavailable": ("text_selection", "Check the current selection in the editor."),
    "Text readback unavailable": ("text_readback", "I couldn't verify the text in the editor."),
}
_FIELD_METRICS = {
    "Field changed or unavailable": "field_unavailable",
    "Cannot focus the requested field": "field_focus_failed",
    "Field focus interrupted": "field_focus_failed",
    "Check the text selection": "field_selection",
    "Field focus changed. Check for partial input.": "field_focus_failed",
    "Field length unconfirmed. Inspect before continuing.": "field_readback_failed",
}
_RECEIPT_ERRORS = {
    "Editor focus changed before the shortcut": "I couldn't verify the active editor. No shortcut was sent.",
    "Stale target or permission lost": "The window or its permissions changed. Check the active app.",
    "Window changed": "The active window changed before input.",
    "View changed before dispatch": "The view changed during input. Check the target before continuing.",
    "View changed": "The selected control changed before input.",
    "Target changed or expired": "The target changed or the question expired.",
    "Declined or expired": "The action was declined or the question expired.",
    "Typing interrupted": "Typing stopped. Check for partial text before continuing.",
    "Field changed. Check for partial input.": "The field changed. Check for partial input.",
    "Cannot focus the requested field": "The app did not accept focus. Check for partial input.",
    "Field changed or unavailable": "The target field changed. Nothing was typed.",
    "Check the text selection": "Place the caret without selecting any text.",
    "Field focus interrupted": "Focus changed. Check the active field.",
    "Field focus changed. Check for partial input.": "Focus changed. Check for partial input.",
    "Field length unconfirmed. Inspect before continuing.": "Text length did not match. Check for partial input.",
    "No matching recent insertion": "The previous insertion is no longer available for correction.",
    "This editor cannot revise a scoped selection": "This editor cannot safely change just the requested text.",
    "Revision field changed": "The editor or caret changed. No correction made.",
    "Revision unconfirmed. Inspect before continuing.": "The correction could not be verified. Check the editor.",
    "Control activation unconfirmed": "The app did not confirm activation. Check the page.",
    "Cannot verify the visible link": "I couldn't identify a clickable part of that link.",
    "Link changed before dispatch": "The link changed before the click.",
    "Canvas changed before input": "The drawing surface changed before input.",
    "Canvas drag interrupted": "Drawing stopped. Check the canvas for a partial stroke.",
    "Canvas text target unavailable": "The drawing surface changed.",
    "Canvas text tool unavailable": "The Text tool or color could not be verified.",
    "Canvas text editor unavailable": "No empty text editor appeared at that point.",
    "Canvas text readback uncertain": "Check the drawing before trying to enter more text.",
    "Stroke palette unavailable": "The Stroke palette is unavailable.",
    "Stroke selection unavailable": "The Stroke button is unavailable.",
    "Stroke color unverified": "The selected stroke color could not be verified.",
    "Canvas text surface unavailable": "The canvas did not return after the color selection.",
    "Ask me to send this draft separately.": "Ask me to send this draft separately.",
    "Text selection changed before input": "The text selection changed before input.",
    "No selectable text at the double-click point": "I couldn't locate selectable text there. No click was sent.",
    "Text occurs more than once": "That passage appears more than once. Select the intended occurrence.",
    "Exact text unavailable": "Focus the editor and make the full requested passage visible.",
    "Text effect unconfirmed": "Check the selection or style before continuing. Input may have landed.",
    "Text target unavailable before input": "I couldn’t verify the text target. Focus the editor or select the text first.",
    "Invalid double-click point": "The double-click position is unavailable.",
    "Text point obscured": "Another window covers that text. No click was sent.",
    "Text owner unavailable": "I couldn't identify the editor for that text.",
    "Text point protected": "This text control is protected or disabled.",
    "Point outside editor": "That point is outside the text field.",
    "Text window changed": "The window containing the text changed.",
    "Text point is an interactive control": "The point is on a link or button. No click was sent.",
    "Non-text control at the double-click point": "The target is outside selectable text.",
    "Text document changed": "I couldn't verify the current document for that text.",
}


class NativeDesktop:
    """One latest observation and up to one unacknowledged input per work item."""

    def __init__(
        self,
        emit: Emit,
        metric: Metric,
        ensure_current: Callable[[], None],
        permitted: Callable[[], bool],
        before_input: Callable[[], Awaitable[None]] | None = None,
    ):
        self.emit = emit
        self.metric = metric
        self.ensure_current = ensure_current
        self.permitted = permitted
        self.before_input = before_input
        self.frame: Frame | None = None
        self.windows: tuple[WindowEntry, ...] = ()
        self.controls: list[dict] = []
        self.service: str | None = None
        self.shortcut_scope: str | None = None
        self.editor = False
        self._labels_ready = asyncio.Event()
        self._controls_changed = asyncio.Event()
        self._route_ready = asyncio.Event()
        self.image_seq = -1
        self._labels_seq = -1
        self.changed = asyncio.Event()
        self.pending: dict[str, asyncio.Future[tuple[Receipt, int]]] = {}
        self._timing: DispatchTiming | None = None
        self._sheet_return: tuple[str, int] | None = None
        self._turn_input: Literal["idle", "sent", "read_only"] = "idle"
        self._previous_post_ns: int | None = None
        self._attempt = 0
        self._settling = False
        self._surface_seq = -1
        self.previous_image_revision = -1
        self._last_change: tuple[int, int | None] = (-1, None)
        self._changed_at = 0.0
        self.control_revision = 0
        # Retain only a generation counter between paints. The new frame
        # cannot route or dispatch until the host independently rebinds it.
        self._document: tuple[str, int] | None = None
        self._inventory: tuple | None = None
        self._invalidated = asyncio.Event()
        self._dialog_ready = False
        self.modal_active = False

    @property
    def image_revision(self) -> int:
        """Sequence of the most recent distinct paint, excluding heartbeats."""
        return self._last_change[0]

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
        self._dialog_ready = False

    def retire_sheet(self, press: str, parent: str) -> bool:
        """Retire all input evidence before accepting a new foreground image."""
        timing = self._timing
        before = timing.button_frame if timing else None
        live = self.frame
        if not (
            self._settling
            and timing
            and timing.button_id == press
            and timing.posted_at_ns
            and before
            and before.target
            and before.foreground
            and before.wait_scan
            and before.wait_scan.modal
            and not before.controls_incomplete
            and live
            and before.same_surface(live)
            and live.surface_seq <= before.seq
            and not live.controls_incomplete
            and live.incomplete_seq == before.incomplete_seq
            and parent != before.target
            and self.permitted()
            and sum(w.key == parent and not w.front for w in self.windows) == 1
        ):
            return False
        self.reset()
        self._sheet_return = (parent, live.seq)
        self._turn_input = "read_only"
        self.changed.set()
        return True

    def revoke(self) -> None:
        self._turn_input = "idle"
        self._sheet_return = None
        self._invalidated.set()
        self._timing = None
        self._previous_post_ns = None
        self._settling = False
        self.changed.set()
        self._controls_changed.set()
        for future in self.pending.values():
            future.cancel()
        self.pending.clear()

    def _clear_controls(self) -> None:
        self._labels_seq = -1
        self._dialog_ready = False
        self.modal_active = False
        self.controls = []
        self.shortcut_scope = None
        self.service = None
        self.editor = False
        self._labels_ready.clear()
        self._route_ready.clear()

    def reset(self) -> None:
        self._document = None
        self.revoke()
        self._invalidate_inventory()
        self.frame = None
        self.windows = ()
        self.image_seq = self._surface_seq = -1
        self._last_change = (-1, None)
        self._clear_controls()
        self.changed.clear()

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
                or sum(w.key == msg.target and w.front == msg.foreground for w in msg.directory) != 1
                or sum(w.front for w in msg.directory) != 1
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
        if not same or msg.desktop_unavailable:
            self._document = None
            self._invalidate_inventory()
        if msg.desktop_unavailable:
            # A display filter may be unavailable on an otherwise clear
            # Finder desktop. Never reuse old screen evidence in that state.
            self.image_seq = -1
            if not same:
                self._surface_seq = msg.seq
            self._last_change = (-1, None)
            self._clear_controls()
            image, captured = "", None
        elif msg.image:
            image, captured = msg.image, msg.captured_at_ns
            was_editable = self.editor or any(c["role"].endswith("Field") for c in self.controls)
            self._clear_controls()
            self.image_seq = msg.seq
            if not same:
                self._surface_seq = msg.seq
            if not same or prior.image != image:
                self._invalidated.set()
                # Heartbeats and byte-identical images do not advance the paint history.
                self.previous_image_revision = self.image_revision if same else -1
                self._last_change = msg.seq, captured
                changed_at = time.monotonic()
                if same and was_editable and self._changed_at:
                    self.metric("field_repaint_ms", (changed_at - self._changed_at) * 1000)
                self._changed_at = changed_at
        elif same and not prior.desktop_unavailable:
            # Only the latest image is retained. Its original sequence and capture time
            # survive any number of heartbeat publications, even before the action receipt.
            image, captured = prior.image, prior.captured_at_ns
        else:
            self._clear_controls()
            raise ValueError("Missing first image for this surface")
        self.windows = tuple(msg.directory)
        if not same:
            self._controls_changed.set()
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
            self._surface_seq,
            controls_incomplete=bool(same and prior.controls_incomplete),
            incomplete_seq=prior.incomplete_seq if same else -1,
            document_focus=prior.document_focus if same and not msg.image else None,
            bindings=prior.bindings if same and not msg.image else (),
            control_revision=prior.control_revision if same and not msg.image else None,
            tab_origin=prior.tab_origin if same and not msg.image else None,
            wait_scan=prior.wait_scan
            if same and not msg.image and not msg.desktop_unavailable
            else None,
            transition=prior.transition if same else transition,
        )
        self.changed.set()

    async def target_window(self, key: str, *, present: bool) -> Frame:
        """Bind one approved window and wait for an exact, fresh capture acknowledgement."""
        if self.before_input:
            await self.before_input()
        self.ensure_current()
        origin = self.frame
        if (
            not origin
            or not origin.target
            or self._turn_input == "read_only"
            or self.awaiting_evidence
            or sum(item.key == key for item in self.windows) != 1
            or time.monotonic() - origin.received > 2
        ):
            raise MissingTarget("The requested window is no longer available.")
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = future
        start = time.monotonic()
        try:
            self.emit(
                "target_window", id=token, key=key, present=present, window=origin.window, seq=origin.seq
            )
            async with asyncio.timeout(4):
                receipt, _ = await future
                self.ensure_current()
                if receipt.result == "User active":
                    raise MissingTarget("The foreground is in use.")
                if receipt.result != "ok":
                    raise MissingTarget("Cannot access that window. Please check the target.")
                while True:
                    self.ensure_current()
                    current = self.frame
                    if (
                        current
                        and self.image_seq > origin.seq
                        and current.target == key
                        and (not present or current.foreground)
                    ):
                        self.metric(
                            "window_present_ms" if present else "window_bind_ms",
                            (time.monotonic() - start) * 1000,
                        )
                        return current
                    if (
                        current
                        and current.seq > origin.seq
                        and current.target not in (key, origin.target)
                    ):
                        raise MissingTarget("A different window appeared.")
                    self.changed.clear()
                    await self.changed.wait()
        except TimeoutError:
            raise MissingTarget("The selected window did not become ready.") from None
        finally:
            self.pending.pop(token, None)

    def _focus(self, frame: Frame, msg: Controls) -> tuple[str, int] | None:
        if not msg.document_focus or not frame.foreground or frame.app == "com.google.Chrome":
            self._document = None
        elif not self._document or self._document[0] != msg.document_focus:
            self._document = (msg.document_focus, msg.seq)
        return self._document

    def labels(self, msg: Controls) -> None:
        frame = self.frame
        if not self.permitted() or not frame or frame.desktop or frame.window != msg.window:
            return
        if msg.seq is None:
            # A legacy unsequenced record cannot restore a retired binding.
            if self._labels_seq >= 0 or frame.controls_incomplete:
                return
        elif not max(self.image_seq, self._labels_seq) <= msg.seq <= frame.seq:
            return
        elif msg.incomplete or (
            msg.static_sheet
            and (not frame.foreground or not frame.target or frame.app == "com.google.Chrome")
        ):
            # Retire pending reviews even if the next scan rediscovers
            # exactly the same controls on unchanged pixels.
            self._invalidate_inventory()
            self._clear_controls()
            self._labels_seq = msg.seq
            focus = self._focus(frame, msg)
            self.frame = replace(
                frame,
                document_focus=focus,
                controls_incomplete=True,
                incomplete_seq=msg.seq,
                bindings=(),
                control_revision=None,
                tab_origin=None,
                wait_scan=None,
            )
            if focus:
                # Routing can use the independent focus probe. A caller
                # waiting for a complete field inventory must keep waiting.
                self._route_ready.set()
            self._controls_changed.set()
            self.changed.set()
            self.metric("scan_incomplete", 1)
            return
        else:
            if frame.controls_incomplete and msg.seq == self._labels_seq:
                return
            self._labels_seq = msg.seq
        # Match the host's readOnlyTurn. A result can precede its receipt or
        # outlive its pixels, but a later turn can see the same sheet at rest.
        if msg.static_sheet and self._turn_input == "sent":
            self._turn_input = "read_only"
        modal = msg.static_sheet or any(item.modal for item in msg.items)
        self.modal_active = modal
        self.controls = [
            item.model_dump(exclude_none=True)
            for item in msg.items
            if item.enabled is not False and (not modal or item.modal)
        ]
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
            msg.static_sheet,
            workspace_controls(self.controls),
        )
        if self._inventory != inventory:
            self._invalidated.set()
            self._inventory = inventory
            self.control_revision += 1
        sequenced = msg.seq is not None and not modal
        # Keep modal evidence available to a later wait, never to form dispatch.
        bindings = tuple(
            ControlBinding(c["id"], c["role"], c["label"], self.service, self.editor)
            for c in self.controls
            if msg.seq is not None
        )
        origin = next((c["id"] for c in self.controls if c.get("tab_origin")), None)
        self.frame = replace(
            frame,
            controls_incomplete=False,
            document_focus=self._focus(frame, msg),
            bindings=bindings if sequenced else (),
            control_revision=self.control_revision if sequenced else None,
            tab_origin=origin if sequenced else None,
            wait_scan=WaitScan(modal, bindings, origin, static_sheet=msg.static_sheet)
            if msg.seq is not None
            else None,
        )
        self._dialog_ready = bool(
            msg.seq is not None
            and frame.foreground
            and modal
            and any(c["role"] == "AXButton" and c.get("enabled") is True for c in self.controls)
        )
        self._route_ready.set()
        self._controls_changed.set()
        self.changed.set()
        # A repaint can confirm the editor route without yielding any
        # field IDs. Let a pending edit wait for the next complete scan.
        if self.editor and not self.controls:
            self._labels_ready.clear()
        else:
            self._labels_ready.set()

    async def visible_controls(
        self,
        budget: float = 0.45,
        *,
        route_only: bool = False,
        web_document: bool = False,
        after_buttons: set[str] | None = None,
        quiet: float = 0,
    ) -> None:
        """Give parallel AX discovery a chance to catch up with a changed image."""
        if after_buttons is not None and self.frame:
            origin = self.frame
            # A modal AX scan can precede the end of an opening animation.
            # Spend only the remaining quiet interval within the scan budget.
            # A heartbeat or another identical scan never restarts that clock.
            try:
                async with asyncio.timeout(budget):
                    while origin.same_surface(self.frame):
                        self.ensure_current()
                        if any(
                            c["role"] == "AXButton" and c["id"] not in after_buttons
                            for c in self.controls
                        ):
                            remaining = self._changed_at + quiet - time.monotonic()
                            if remaining <= 0:
                                break
                            await asyncio.sleep(remaining)
                            continue
                        self._controls_changed.clear()
                        await self._controls_changed.wait()
            except TimeoutError:
                self.metric("goal_scan_timeout", 1)
                if quiet and time.monotonic() < self._changed_at + quiet:
                    self.ensure_current()
                    self.metric("goal_unsettled", 1)
                    raise UnverifiedReaction("The result is still changing.") from None
            self.ensure_current()
            return
        ready = self._route_ready if route_only else self._labels_ready
        if self.frame and (not ready.is_set() or quiet or web_document and not self.service):
            started = time.monotonic()
            try:
                async with asyncio.timeout(budget):
                    while self.frame:
                        self.ensure_current()
                        # A repaint can yield a button-only projection without
                        # a document identity. It cannot resolve a paging target.
                        if web_document and not self.service and not self.modal_active:
                            self._controls_changed.clear()
                            await self._controls_changed.wait()
                            continue
                        if not ready.is_set():
                            await ready.wait()
                            continue
                        # A late scan and the last repaint share a single budget.
                        # A heartbeat does not extend the quiet interval.
                        remaining = self._changed_at + quiet - time.monotonic()
                        if remaining <= 0 or any(c.get("modal") for c in self.controls):
                            break
                        await asyncio.sleep(remaining)
            except TimeoutError:
                self.metric("scan_timeout", 1)
                if quiet and time.monotonic() < self._changed_at + quiet:
                    self.ensure_current()
                    self.metric("goal_unsettled", 1)
                    raise UnverifiedReaction("The result is still changing.") from None
            self.metric("scan_wait_ms", (time.monotonic() - started) * 1000)
        self.ensure_current()

    def receive(self, msg: Receipt) -> None:
        future = self.pending.get(msg.id)
        if future and not future.done():
            # A frame can arrive after this callback but before dispatch() resumes.
            future.set_result((msg, self.frame.seq if self.frame else -1))

    async def wait_until(self, before: Frame, condition: WaitCondition, ms: int) -> bool:
        """One budget for the entire observation, including local image work."""
        monitor = ConditionMonitor(condition)

        def current():
            self.ensure_current()
            frame = self.frame
            if (
                not self.permitted()
                or not frame
                or not frame.foreground
                or not before.same_surface(frame)
                or frame.surface_seq > before.seq
            ):
                raise Rejected("Window changed during observation.")
            return frame

        try:
            async with asyncio.timeout(ms / 1000):
                while True:
                    frame = current()
                    self.changed.clear()
                    if await monitor.ready(before, frame):
                        if current() is frame:
                            return True
                        continue
                    if current() is frame:
                        await self.changed.wait()
        except TimeoutError:
            current()
            return False

    async def next_frame(self, after: int, window: str | None = None) -> Frame:
        async with asyncio.timeout(4):
            while not self.frame or self.frame.seq <= after:
                self.changed.clear()
                await self.changed.wait()
            if window and self.frame.window != window:
                raise Rejected("Window changed. Control released.")
            return self.frame

    def edit_evidence(self, before: Frame, pending: UnconfirmedInsertion) -> Frame | None:
        """A live post-receipt observation and changed pixels since the named edit."""
        self.ensure_current()
        current = self.frame
        if (
            self.permitted()
            and current
            and current.foreground
            and before.same_surface(current)
            and current.seq > pending.receipt_seq
            and self._surface_seq <= pending.sent_seq < self._last_change[0]
            and current.image != before.image
        ):
            return current
        return None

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
    ) -> Frame:
        """Wait for evidence from this dispatch. Never replay a timed-out input."""
        self.ensure_current()
        timing = self._timing
        if timing is None:
            raise Rejected("No current dispatch to verify.")
        start = time.monotonic()
        self._settling = True
        try:
            if (
                timing.posted_at_ns is not None
                and before.captured_at_ns is not None
                and timing.posted_at_ns < before.captured_at_ns
            ):
                raise Rejected("Inconsistent screen and input times. Inspect before continuing.")
            # Pacing is a user preference. Frames arriving before or during it count.
            if pace:
                await asyncio.sleep(pace)
            async with asyncio.timeout(response_budget):
                while True:
                    self.ensure_current()
                    current = self.frame
                    if self._sheet_return:
                        raise SheetClosed(*self._sheet_return)
                    if self._timing is not timing or not self.permitted() or not current:
                        raise Rejected("Control released while waiting for the screen.")
                    if not destinations and (
                        self._surface_seq > timing.sent_seq or not before.same_surface(current)
                    ):
                        raise UnverifiedReaction("Window changed. Control released.")
                    # Focus can change without changing any pixels. Only an explicit
                    # native readback on a left click permits this path. Require
                    # another live frame and retain the ordinary ownership fence.
                    if timing.focus_verified and not destinations and current.seq > timing.receipt_seq:
                        self.metric("focus_verified", 1)
                        return current
                    # An exact range that was already selected posted no input.
                    # A heartbeat can validate liveness only on the identical view
                    # for that same editor. Never count it as a visual change.
                    if (
                        timing.selection_unchanged
                        and not require_change
                        and not destinations
                        and current.seq > timing.receipt_seq
                        and before.same_view(current)
                    ):
                        return current
                    # A client may repeat the whole JPEG instead of sending an empty heartbeat.
                    if (
                        (not destinations or current.app in destinations)
                        and timing.shows_after(self.image_seq, current.captured_at_ns)
                        and (
                            not require_change
                            or (timing.shows_after(*self._last_change) and current.image != before.image)
                        )
                    ):
                        # A transition can paint its first frame before a
                        # dialog or result has settled. Heartbeats never
                        # restart this interval or move the response deadline.
                        remaining = self._changed_at + quiet - time.monotonic()
                        if remaining > 0:
                            if watch_dialog and self._dialog_ready:
                                # A fresh modal is an intermediate state. The
                                # continuation still needs its own visual review.
                                self.metric("dialog_ready", 1)
                            else:
                                if watch_dialog:
                                    self._controls_changed.clear()
                                    try:
                                        async with asyncio.timeout(remaining):
                                            await self._controls_changed.wait()
                                    except TimeoutError:
                                        pass
                                else:
                                    await asyncio.sleep(remaining)
                                continue
                        if current.image != before.image:
                            self.metric("observed_change", 1)
                        return current
                    # Single event loop. Register without yielding between the scan and wait.
                    self.changed.clear()
                    await self.changed.wait()
        except TimeoutError:
            self.metric("settle_timeout", 1)
            if not self.frame or self.frame.seq <= timing.sent_seq:
                self.metric("settle_no_frames", 1)
                raise UnverifiedReaction(
                    "The screen stream stalled. Check window sharing before continuing."
                ) from None
            if self.image_seq <= timing.sent_seq or self.frame.image == before.image:
                self.metric("settle_unchanged", 1)
                raise UnverifiedReaction(
                    "The view stayed unchanged after input. Check the active page before continuing."
                ) from None
            self.metric("settle_wrong_view", 1)
            if timing.posted_at_ns is not None:
                if current.captured_at_ns is None or self._last_change[1] is None:
                    self.metric("settle_missing_clock", 1)
                elif self._last_change[1] <= timing.posted_at_ns:
                    self.metric("settle_early_frame", 1)
            raise UnverifiedReaction("No verified screen reaction. Inspect before continuing.") from None
        finally:
            # Revocation may already have advanced the metric sink to a new turn.
            if self._timing is timing:
                self._timing = None
                self._settling = False
                self.metric("settle_ms", (time.monotonic() - start) * 1000)

    @property
    def dispatch_timing(self) -> DispatchTiming | None:
        return self._timing

    @property
    def timed_input(self) -> bool:
        return self._timing is not None and self._timing.posted_at_ns is not None

    @property
    def awaiting_evidence(self) -> bool:
        return bool(self.pending) or self._settling

    @staticmethod
    def _same_control(action: dict, reviewed: Frame, current: Frame) -> bool:
        if action["op"] == "fill" and len(action.get("fields", ())) == 1:
            key, roles = action["fields"][0]["id"], {"AXEmptyField"}
        elif action["op"] == "press":
            key, roles = action.get("id"), {"AXButton", "AXLink", "AXSearchResult"}
        elif action["op"] == "insert":
            key, roles = action.get("id"), {"AXInsertField"}
        else:
            return False
        original = [item for item in reviewed.bindings if item.id == key]
        latest = [item for item in current.bindings if item.id == key]
        return (
            len(original) == 1
            and latest == original
            and original[0].role in roles
            and all(
                sum(
                    b.role == original[0].role and b.label.casefold() == original[0].label.casefold()
                    for b in view.bindings
                )
                == 1
                for view in (reviewed, current)
            )
        )

    async def _reviewed_frame(
        self, reviewed: Frame, current: Frame, *, typing: bool, scoped: dict | None
    ) -> Frame:
        """Unscoped effects still require the exact reviewed image."""
        kind = "typing" if typing else "input"
        start = time.monotonic()
        deadline = min(start + _TYPING_SETTLE_SECONDS, reviewed.received + 12)
        try:
            async with asyncio.timeout(max(0, deadline - start)):
                while not reviewed.same_view(current):
                    if scoped and self._same_control(scoped, reviewed, current):
                        return current
                    self.changed.clear()
                    await self.changed.wait()
                    self.ensure_current()
                    current = self.frame
                    if (
                        self.permitted()
                        and current
                        and current.transition
                        and not reviewed.same_surface(current)
                    ):
                        raise InputRefused("foreground", _REFUSALS["foreground"])
                    if not self.permitted() or not reviewed.same_surface(current):
                        raise Rejected("Input target changed. No input was dispatched.")
        except TimeoutError:
            self.metric(kind + "_view_changed", 1)
            message = "No text was dispatched." if typing else "No input was dispatched."
            raise InputRefused("repaint", "The editing view changed. " + message) from None
        finally:
            self.metric(kind + "_view_wait_ms", (time.monotonic() - start) * 1000)
        return current

    def _check_sheet_input(self, op: str, reviewed: Frame | None) -> None:
        if self._turn_input == "read_only" or (
            op not in {"open", "search"}
            and any(f and f.wait_scan and f.wait_scan.static_sheet for f in (reviewed, self.frame))
        ):
            raise Rejected("This result is read-only.")

    async def dispatch(
        self,
        action: dict,
        frame: Frame | None,
        *,
        routine: bool = False,
        approval: Approval | None = None,
        document: bool = False,
        continue_from: str | None = None,
    ) -> str:
        if self.before_input:
            modal = frame and frame.wait_scan and frame.wait_scan.modal and action["op"] == "press"
            fence = self.invalidated if modal else None
            await self.before_input()
            if fence and fence.is_set():
                raise Rejected("Dialog changed while waiting for input.")
        self.ensure_current()
        current = self.frame
        self._check_sheet_input(action["op"], frame)
        if not self.permitted() or not frame or not current or not frame.same_surface(current):
            raise Rejected("Control requires an approved, current window")
        if approval is not None and (
            approval not in {"purchase", "admin"}
            or routine
            or not frame.foreground
            or action["op"] not in APPROVAL_OPS
        ):
            raise Rejected("Invalid protected action.")
        if frame.desktop and (action["op"] not in {"open", "search"} or self._surface_seq > frame.seq):
            raise Rejected("Open an application before interacting with a window.")
        if not current.foreground and not (
            action["op"] == "press"
            and routine
            and current.target
            and sum(c["id"] == action.get("id") and c["role"] == "AXButton" for c in self.controls) == 1
        ):
            raise Rejected("This action requires a verified foreground window.")
        bind_view = (
            approval is not None
            or action["op"] in {"select_text", "style_text", "send_visible"}
            or routine
            and action["op"]
            in {
                "type",
                "fill",
                "insert",
                "revise",
                "compose",
                "clock",
                "click",
                "press",
                "key",
                "drag",
                "canvas_text",
                "scroll",
            }
        )
        if continue_from is not None:
            previous = self._timing
            if not (
                routine
                and not approval
                and not document
                and current.foreground
                and not self.modal_active
                and previous
                and previous.continuation_id == continue_from
                and (
                    previous.next_input == "type"
                    and action["op"] == "type"
                    or previous.next_input == "tab"
                    and action["op"] == "key"
                    and action["key"] == "tab"
                    and not action.get("modifiers")
                    and not action.get("origin")
                )
            ):
                raise MissingTarget("The field continuation is no longer current.")
        elif document:
            # Only the finite, native editor route binds by AX identity. All
            # coordinate, browser and ordinary planner proposals stay pixel-bound.
            if (
                not routine
                or approval is not None
                or action["op"] not in {"type", "select_text", "style_text", "scroll", "key"}
                or action["op"] == "key"
                and action.get("key") not in {"pageup", "pagedown"}
                or not frame.same_document(current)
                or self.modal_active
            ):
                raise MissingTarget("The focused document changed before dispatch.")
        elif action["op"] == "key" and (origin := action.get("origin")):
            # Recheck after the speech fence, even on identical pixels. Only
            # the structured single-gesture review can bind a fresh image.
            if (
                not routine
                or action.get("key") != "tab"
                or action.get("modifiers") not in ([], ["shift"])
                or not current.same_focus(frame, origin)
            ):
                raise Rejected("Field focus changed before navigation.")
        elif bind_view and frame.image != current.image:
            current = await self._reviewed_frame(
                frame,
                current,
                typing=action["op"] == "type",
                scoped=action if routine and not approval else None,
            )
            # Speech may have started during the repaint wait.
            if self.before_input:
                # A new scan can retire the target without changing any pixels.
                invalidated = self.invalidated
                await self.before_input()
                self.ensure_current()
                if invalidated.is_set() or not self.permitted() or not current.same_view(self.frame):
                    raise Rejected("Input target changed. No input was dispatched.")
            # A terminal scan can arrive during the repaint or speech wait.
            self._check_sheet_input(action["op"], frame)
        if (bind_view or action["op"] == "type") and self._surface_seq > frame.seq:
            raise Rejected("Input target changed. No input was dispatched.")
        if action["op"] in {"press", "fill", "insert"} and (
            frame.controls_incomplete
            or current.controls_incomplete
            or frame.incomplete_seq != current.incomplete_seq
        ):
            raise Rejected("Control discovery is incomplete. Wait for a fresh scan.")
        if self.awaiting_evidence:
            raise Rejected("Another proposal is outstanding")
        self._timing = None
        if action["op"] in ("move", "hit") and current.image == frame.image:
            frame = current
        sent = time.monotonic()
        if sent - frame.received > 12:
            raise Rejected("Observation expired. Please retry.")
        if bind_view and frame.image != current.image:
            self.metric("input_revalidated", 1)
        if bind_view and not (action["op"] == "insert" and frame.image != current.image):
            # Keep the original 12s deadline even if a later frame is a byte-for-byte match.
            # A repainted insertion uses the original Mac snapshot for its local caret proof.
            frame = current
        button_frame = None
        if (
            action["op"] == "press"
            and routine
            and current.foreground
            and current.target
            and any(
                c["id"] == action["id"] and c["role"] == "AXButton" and not c.get("window_action")
                for c in self.controls
            )
        ):
            button_frame = current
        self._attempt += 1
        if action["op"] in {"fill", "insert"} and self._changed_at:
            self.metric("field_view_age_ms", (sent - self._changed_at) * 1000)
        self.metric("dispatch_attempt", self._attempt)
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = future
        try:
            if action["op"] in {"open", "search"}:
                self.metric("active_service", int(self.service is not None))
                self._clear_controls()
            elif action["op"] == "press":
                self.metric(
                    "in_place_button",
                    int(any(c["id"] == action["id"] and c["role"] == "AXButton" for c in self.controls)),
                )
            name = "proposal_" + action["op"]
            self.metric(name if name in NAMES else "proposal_other", 1)
            if action["op"] not in {"move", "hit", "photo", "sample"}:
                self.metric("routine_proposal" if routine else "review_proposal", 1)
            self._turn_input = "sent"
            self.emit(
                "action",
                id=token,
                action=action,
                window=frame.window,
                seq=frame.seq,
                **({"routine": True} if routine else {}),
                **({"document_focus": frame.document_focus[0]} if document else {}),
                **({"continue_from": continue_from} if continue_from else {}),
                **({"approval": approval} if approval else {}),
            )
            async with asyncio.timeout(39):
                receipt, receipt_seq = await future
        finally:
            self.pending.pop(token, None)
        # A revocation may have arrived in the same event-loop tick as the receipt.
        self.ensure_current()
        self.metric("dispatch_ms", (time.monotonic() - sent) * 1000)
        if receipt.result != "ok":
            # Legacy hosts lack typed preflight reasons. Classify known results
            # without assigning delivery state or inferring permission to retry.
            if action["op"] in {"fill", "insert"} and not receipt.reason:
                category = {
                    "View changed before dispatch": "field_review_changed",
                    "Stale target or permission lost": "field_target_lost",
                    "View changed": "field_view_changed",
                    "Window changed": "field_window_changed",
                    "Field changed. Check for partial input.": "field_write_changed",
                }.get(receipt.result)
                if category:
                    self.metric(category, 1)
            if receipt.reason:
                self.metric("input_" + receipt.reason, 1)
                self.metric("delivery_" + receipt.delivery, 1)
                if (
                    receipt.completed_fields
                    and action["op"] == "fill"
                    and receipt.completed_fields < len(action["fields"])
                ):
                    raise Rejected(
                        f"Verified {receipt.completed_fields} of {len(action['fields'])} fields. "
                        "Check the remaining fields before continuing."
                    )
                if receipt.delivery != "none":
                    raise UnverifiedReaction(
                        "Input may have started. Check for partial changes before continuing."
                    )
                if document:
                    raise MissingTarget("The editor no longer owns the input.")
                raise InputRefused(receipt.reason, _REFUSALS[receipt.reason])
            if failure := _REVIEW_FAILURES.get(receipt.result) or _TEXT_FAILURES.get(receipt.result):
                signal, message = failure
                self.metric(signal, 1)
                if detail := _FOCUS_FAILURES.get(receipt.result):
                    self.metric(detail, 1)
                if receipt.result in _TEXT_FAILURES:
                    self.metric("text_unavailable", 1)
                    self.metric("receipt_failed", 1)
                else:
                    self.metric("receipt_stale", 1)
                if document:
                    raise MissingTarget("The document target could not be verified.")
                raise Rejected(message)
            if receipt.result == "Text target unavailable before input" and receipt.posted_at_ns is None:
                self.metric("binding_failed", 1)
                raise ViewNotPosted(_RECEIPT_ERRORS[receipt.result])
            # The native gate emits this exact result before posting any input.
            # A missing timestamp, an AX error or a generic stale receipt alone
            # cannot prove non-delivery.
            if (
                action["op"] == "press"
                and routine
                and approval is None
                and current.foreground
                and receipt.result == "View changed before dispatch"
                and receipt.posted_at_ns is None
            ):
                self.metric("receipt_stale", 1)
                self.metric("button_preflight", 1)
                raise ButtonNotPosted(_RECEIPT_ERRORS[receipt.result])
            if receipt.result in {"Exact text unavailable", "Text occurs more than once"}:
                self.metric(
                    "text_ambiguous"
                    if receipt.result == "Text occurs more than once"
                    else "text_unavailable",
                    1,
                )
                self.metric("receipt_failed", 1)
                if document:
                    raise MissingTarget("The passage could not be uniquely verified.")
                raise Rejected(_RECEIPT_ERRORS[receipt.result])
            if receipt.result in {
                "Text effect unconfirmed",
                "Control activation unconfirmed",
                "Window changed",
                "View changed",
                "View changed before dispatch",
                "Typing interrupted",
            }:
                self.metric("receipt_failed", 1)
                raise UnverifiedReaction(_RECEIPT_ERRORS[receipt.result])
            if receipt.result == "Editor focus changed before the shortcut":
                self.metric("editor_focus_unavailable", 1)
            named = action["op"] == "insert" or (
                action["op"] == "fill" and len(action.get("fields", ())) == 1
            )
            # Older hosts have a dedicated pre-focus lookup failure. Their generic
            # view-change error could follow a focus click and cannot be replayed.
            if (
                named
                and routine
                and current.app == "com.google.Chrome"
                and current.foreground
                and receipt.posted_at_ns is None
                and receipt.result == "Field changed or unavailable"
            ):
                self.metric("receipt_stale", 1)
                self.metric("field_unavailable", 1)
                raise FieldNotPosted(_RECEIPT_ERRORS[receipt.result])
            if (
                action["op"] == "move"
                and receipt.result == "Expired permission or changed board"
                and receipt.posted_at_ns is None
            ):
                self.metric("manual_not_posted", 1)
                raise BoardNotPosted("Board changed before the key was sent.")
            if name := _FIELD_METRICS.get(receipt.result):
                self.metric(name, 1)
                if (
                    name == "field_readback_failed"
                    and routine
                    and action["op"] == "insert"
                    and current.app == "com.google.Chrome"
                    and current.foreground
                ):
                    # Only this fixed native result establishes that every chunk
                    # was posted with focus maintained. Never treat it as success.
                    raise UnconfirmedInsertion(current.seq, receipt_seq)
                if name == "field_readback_failed":
                    raise UnverifiedReaction("Field readback was inconclusive.")
            if receipt.result == "Declined or expired":
                self.metric("receipt_declined", 1)
            elif any(word in receipt.result.lower() for word in ("stale", "changed", "expired")):
                self.metric("receipt_stale", 1)
            else:
                self.metric("receipt_failed", 1)
            # Never expose application, document or provider strings from an unexpected receipt.
            raise Rejected(
                _RECEIPT_ERRORS.get(
                    receipt.result,
                    "Desktop declined or interrupted the operation. Inspect before retrying.",
                )
            )
        self.metric("receipt_ok", 1)
        # Both times are from the native input clock. Never bridge an untimed adapter.
        previous, self._previous_post_ns = self._previous_post_ns, receipt.posted_at_ns
        if previous is not None and receipt.posted_at_ns is not None and receipt.posted_at_ns > previous:
            self.metric("input_gap_ms", (receipt.posted_at_ns - previous) / 1_000_000)
        if action["op"] == "select_text" and receipt.info == "Exact selection verified.":
            self.metric("text_selected", 1)
        if action["op"] == "style_text" and receipt.info in {"Style verified.", "Style already set."}:
            self.metric("style_already" if receipt.info == "Style already set." else "style_verified", 1)
        if receipt.posted_at_ns is not None and current.foreground:
            if action["op"] == "click" and action.get("button") == "double":
                self.metric("double_click_posted", 1)
                if receipt.info == "Nonempty text selection observed. Check the selected words.":
                    self.metric("selection_nonempty", 1)
            elif (
                action["op"] == "key"
                and action.get("modifiers") == ["cmd"]
                and action.get("key") in {"b", "i", "u"}
                and receipt.info == "Style shortcut posted to a nonempty selection. Verify the result."
            ):
                self.metric("style_shortcut_posted", 1)
        focus = (
            receipt.focus_verified is True
            and receipt.posted_at_ns is not None
            and current.foreground
            and current.app == "com.google.Chrome"
            and action["op"] == "click"
            and action.get("button") == "left"
        )
        selection_unchanged = (
            current.foreground
            and action["op"] == "select_text"
            and receipt.info == "Exact selection verified."
            and receipt.posted_at_ns is None
        )
        next_input = None
        if routine and not document and current.foreground and receipt.next_input:
            if action["op"] == "type" and receipt.next_input == "tab":
                next_input = "tab"
            elif receipt.next_input == "type" and (
                action["op"] == "click"
                and action.get("button") == "left"
                and receipt.focus_verified
                or action["op"] == "key"
                and action.get("key") == "tab"
                and not action.get("modifiers")
            ):
                next_input = "type"
        self._timing = DispatchTiming(
            current.seq,
            receipt_seq,
            receipt.posted_at_ns,
            focus,
            selection_unchanged,
            next_input,
            token if next_input else None,
            button_frame=button_frame,
            button_id=token if button_frame else None,
        )
        return receipt.info[:1200]
