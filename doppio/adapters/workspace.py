"""Native desktop boundary. Only acknowledged proposals can advance the controller."""

import asyncio
import time
import uuid
from collections.abc import Callable
from dataclasses import replace

from ..core.ports import Emit, Metric
from ..domain.actions import APPROVAL_OPS, Approval
from ..domain.context import DispatchTiming, Frame
from ..domain.decisions import (
    BoardNotPosted,
    ExecutionBlocked,
    FieldNotPosted,
    InputRefused,
    MissingTarget,
    Rejected,
    UnchangedView,
    UnconfirmedInsertion,
    UnverifiedReaction,
    ViewNotPosted,
)
from ..domain.events import Controls, Observation
from ..metrics import NAMES, WINDOW_FAILURES
from .desktop import (
    _FIELD_METRICS,
    _FOCUS_FAILURES,
    _REFUSALS,
    _REVIEW_FAILURES,
    _TEXT_FAILURES,
    _TYPING_SETTLE_SECONDS,
)
from .desktop import _RECEIPT_ERRORS as _NATIVE_ERRORS
from .desktop import NativeDesktop as DesktopTransport

_CLICK_PATHS = {
    "Control clicked. Check the result.": "click_button",
    "Link clicked. Verify the resulting page.": "click_link",
    "Text field focused. No text entered.": "click_field",
    "Canvas input posted. Check the result.": "click_canvas",
    "Item double-click posted.": "click_item",
    "dispatched": "click_pointer",
}
_RECEIPT_ERRORS = _NATIVE_ERRORS | {
    "Desktop name occupied": "An item already uses that name on the Desktop. Nothing was replaced.",
    "Desktop folder unavailable": "Desktop access is unavailable. Check Files and Folders permissions.",
    "Desktop creation failed": "Could not create the Desktop folder.",
    "Desktop creation unconfirmed": "Check the Desktop before trying another creation.",
    "Window pointer unavailable": "This Mac could not address the selected window directly.",
    "Drag interrupted": "Drag stopped. Check for partial changes.",
}


class NativeDesktop(DesktopTransport):
    """One latest observation and up to one unacknowledged input per work item."""

    def __init__(
        self,
        emit: Emit,
        metric: Metric,
        ensure_current: Callable[[], None],
        permitted: Callable[[], bool],
    ):
        super().__init__(emit, metric, ensure_current, permitted)
        self.viewport: dict[str, bool] = {}
        self.receipts = 0
        self._frames = self._images = self._changes = 0
        self._window_scan: tuple[str, int, float] | None = None
        self.running = asyncio.Event()
        self.running.set()

    @property
    def controls_seq(self) -> int | None:
        return self._labels_seq if self._labels_seq >= 0 else None

    def revoke(self) -> None:
        self.running.set()
        self._window_scan = None
        super().revoke()

    def _clear_controls(self) -> None:
        super()._clear_controls()
        self.viewport = {}

    def observe(self, msg: Observation) -> None:
        prior = self.frame
        super().observe(msg)
        if self.frame is prior:
            return
        if self.pending or self._timing is not None:
            self._frames += 1
            self._images += bool(msg.image)
            self._changes += bool(msg.image and (not prior or prior.image != msg.image))
        if not prior or not prior.same_surface(self.frame):
            self._window_scan = None

    async def target_window(self, key: str, *, present: bool) -> Frame:
        """Bind one approved window and wait for an exact, fresh capture acknowledgement."""
        await self.running.wait()
        self.ensure_current()
        origin = self.frame
        if (
            not origin
            or not origin.target
            or self.awaiting_evidence
            or sum(item.key == key for item in self.windows) != 1
            or time.monotonic() - origin.received > 2
        ):
            raise ExecutionBlocked("The requested window is no longer available.")
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = future
        start = time.monotonic()
        try:
            self.metric("window_request", int(present))
            self.emit(
                "target_window", id=token, key=key, present=present, window=origin.window, seq=origin.seq
            )
            async with asyncio.timeout(4):
                receipt, _ = await future
                self.ensure_current()
                received = time.monotonic()
                self.metric("window_receipt_ms", (received - start) * 1000)
                if receipt.result != "ok":
                    detail = "operator_busy" if receipt.result == "User active" else receipt.info
                    self.metric("window_" + (detail if detail in WINDOW_FAILURES else "other"), 1)
                    self.metric("window_refused", 1)
                if receipt.result == "User active":
                    raise Rejected(
                        "Finish using the other app, then ask me to bring the task window forward."
                    )
                if receipt.result != "ok":
                    raise ExecutionBlocked("Cannot access that window. Please check the target.")
                while True:
                    self.ensure_current()
                    current = self.frame
                    if (
                        current
                        and self.image_seq > origin.seq
                        and current.target == key
                        and (not present or current.foreground)
                    ):
                        self.metric("window_verified", 1)
                        self.metric("window_first_frame_ms", (time.monotonic() - received) * 1000)
                        self.metric(
                            "window_present_ms" if present else "window_bind_ms",
                            (time.monotonic() - start) * 1000,
                        )
                        if self.controls_seq is not None and self.controls_seq >= self.image_seq:
                            self.metric("window_controls_ms", (time.monotonic() - start) * 1000)
                        else:
                            self._window_scan = (key, current.surface_seq, start)
                        return current
                    if (
                        current
                        and current.seq > origin.seq
                        and current.target not in (key, origin.target)
                    ):
                        raise ExecutionBlocked("A different window appeared.")
                    self.changed.clear()
                    await self.changed.wait()
        except TimeoutError:
            self.metric("window_timeout", 1)
            raise ExecutionBlocked("The selected window did not become ready.") from None
        finally:
            self.pending.pop(token, None)

    def labels(self, msg: Controls) -> None:
        frame = self.frame
        super().labels(msg)
        if self.frame is frame:
            self.metric("scan_retired", 1)
            return
        if self.frame.controls_incomplete:
            return
        self.metric("scan_published", 1)
        if self._window_scan and msg.seq is not None:
            key, generation, started = self._window_scan
            self._window_scan = None
            if key == self.frame.target and generation == self.frame.surface_seq:
                self.metric("window_controls_ms", (time.monotonic() - started) * 1000)
        self.viewport = {
            name: getattr(msg, name) for name in ("above", "below") if getattr(msg, name) is not None
        }

    async def visible_controls(
        self,
        budget: float = 0.45,
        *,
        route_only: bool = False,
        after_buttons: set[str] | None = None,
        quiet: float = 0,
    ) -> None:
        """Give parallel AX discovery a chance to catch up with a changed image."""
        if after_buttons is not None and self.frame:
            origin = self.frame
            # A first scan can describe the parent before the prompt appears.
            # Do not clear the ordinary readiness flag for other consumers.
            try:
                async with asyncio.timeout(budget):
                    while origin.same_surface(self.frame) and not any(
                        c["role"] == "AXButton" and c["id"] not in after_buttons for c in self.controls
                    ):
                        self.ensure_current()
                        self._controls_changed.clear()
                        await self._controls_changed.wait()
            except TimeoutError:
                self.metric("goal_scan_timeout", 1)
            self.ensure_current()
            return
        ready = self._route_ready if route_only else self._labels_ready
        if self.frame and (not ready.is_set() or quiet):
            started = time.monotonic()
            try:
                async with asyncio.timeout(budget):
                    while self.frame:
                        self.ensure_current()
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
                if self._window_scan:
                    self.metric("window_controls_missing", 1)
                    self._window_scan = None
                if quiet and time.monotonic() < self._changed_at + quiet:
                    self.ensure_current()
                    self.metric("goal_unsettled", 1)
                    raise UnverifiedReaction("The result is still changing.") from None
            self.metric("scan_wait_ms", (time.monotonic() - started) * 1000)
        self.ensure_current()

    async def next_observation(self, previous: Frame) -> Frame:
        """A control scan can replace a frame without incrementing its sequence."""
        async with asyncio.timeout(4):
            while self.frame is previous:
                self.ensure_current()
                self.changed.clear()
                await self.changed.wait()
            if not self.frame:
                raise Rejected("Window changed. Control released.")
            return self.frame

    async def settle(
        self,
        before: Frame,
        *,
        pace: float = 0,
        response_budget: float = 1.5,
        quiet: float = 0,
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
                    if self._timing is not timing or not self.permitted() or not current:
                        raise Rejected("Control released while waiting for the screen.")
                    if not destinations and (
                        self._surface_seq > timing.sent_seq or not before.same_surface(current)
                    ):
                        raise Rejected("Window changed. Control released.")
                    # The browser can finish verifying a change after its first
                    # paint. Join that paint to a post-receipt document scan.
                    # Never release a navigation on an unchanged screenshot.
                    if timing.browser_effect and not destinations and current.foreground:
                        scanned = (current.scan_start or 0) > timing.receipt_seq
                        changed = (
                            timing.shows_after(*self._last_change) and current.image != before.image
                        )
                        navigation = timing.browser_effect in {"route", "navigation", "popup"}
                        if (
                            scanned
                            and current.document
                            and (
                                (navigation and changed and current.document != before.document)
                                or (
                                    not navigation
                                    and before.same_browser_document(current)
                                    and (
                                        changed
                                        or timing.browser_effect in {"checked", "expanded", "selected"}
                                    )
                                )
                            )
                        ):
                            self.metric("browser_scan_verified", 1)
                            return replace(current, browser_effect=timing.browser_effect)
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
                        (not destinations or (current.foreground and current.app in destinations))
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
                            await asyncio.sleep(remaining)
                            continue
                        if current.image != before.image:
                            self.metric("observed_change", 1)
                        self.metric(
                            "verification_observed"
                            if current.image != before.image
                            else "verification_unchanged",
                            1,
                        )
                        return (
                            replace(current, browser_effect=timing.browser_effect)
                            if timing.browser_effect
                            else current
                        )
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
                raise UnchangedView(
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
                if self.frame and (elapsed := timing.elapsed_ms(self.frame)) is not None:
                    self.metric("capture_after_input_ms", elapsed)
                self.metric("settle_frames", self._frames)
                self.metric("settle_images", self._images)
                self.metric("settle_changes", self._changes)
                self._timing = None
                self._settling = False
                self.metric("settle_ms", (time.monotonic() - start) * 1000)

    @property
    def focused_input(self) -> bool:
        return self._timing is not None and self._timing.focus_verified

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
        if len(original) == 1 and original[0].role in {"AXLink", "AXSearchResult"}:
            if (reviewed.document or current.document) and not reviewed.same_browser_document(current):
                return False

            # A surviving ID can have a different rank after a list inserts a row.
            def links(view):
                return [b for b in view.bindings if b.role in {"AXLink", "AXSearchResult"}]

            if (
                links(reviewed) != links(current)
                or sum(b.label.casefold() == original[0].label.casefold() for b in links(current)) != 1
            ):
                return False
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
                        self.metric("input_revalidated", 1)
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

    async def dispatch(
        self,
        action: dict,
        frame: Frame | None,
        *,
        routine: bool = False,
        approval: Approval | None = None,
    ) -> str:
        await self.running.wait()
        self.ensure_current()
        current = self.frame
        if not self.permitted() or not frame or not current or not frame.same_surface(current):
            raise Rejected("Control requires an approved, current window")
        reviewed = frame
        if approval is not None and (
            approval not in {"purchase", "admin"}
            or routine
            or not frame.foreground
            or action["op"] not in APPROVAL_OPS
        ):
            raise Rejected("Invalid protected action.")
        if action["op"] in {"close_window", "place_window"} and (
            not routine
            or not frame.foreground
            or not frame.image
            or not frame.target
            or frame.desktop
            or self._surface_seq > frame.seq
        ):
            raise Rejected("Window operations require a verified foreground window.")
        if action["op"] == "hover" and (
            not routine or not frame.foreground or not frame.image or current.image != frame.image
        ):
            raise Rejected("Pointer movement requires a verified foreground view.")
        if action["op"] in {"create_folder", "open_folder", "move_folder"} and (
            not routine or action.get("target") != "desktop" or self._surface_seq > frame.seq
        ):
            raise Rejected("A verified desktop folder request is required.")
        if action["op"] in {"file", "keys"} and (
            not routine or not frame.foreground or self._surface_seq > frame.seq
        ):
            raise Rejected("A current reviewed workspace is required.")
        if action["op"] in {"search_window", "search_current", "browser_tab", "save_image"} and (
            not routine
            or frame.app != "com.google.Chrome"
            or not frame.target
            or not frame.foreground
            or self._surface_seq > frame.seq
        ):
            raise Rejected("The requested Chrome window is unavailable.")
        if frame.desktop and (
            action["op"] not in {"open", "search", "file", "create_folder", "open_folder", "move_folder"}
            or self._surface_seq > frame.seq
        ):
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
                "hover",
                "click",
                "press",
                "key",
                "keys",
                "drag",
                "canvas_text",
                "scroll",
            }
        )
        if (
            action["op"] in {"press", "save_image"}
            and frame
            and frame.document
            and current.document
            and not frame.same_browser_document(current)
        ):
            raise Rejected("The document changed during review.")
        if bind_view and frame.image != current.image:
            current = await self._reviewed_frame(
                frame,
                current,
                typing=action["op"] == "type",
                scoped=action if routine and not approval else None,
            )
        if not self.running.is_set():
            await self.running.wait()
            self.ensure_current()
            if (
                not self.permitted()
                or not current.same_view(self.frame)
                or self._surface_seq > current.seq
            ):
                raise Rejected("The reviewed view changed while paused.")
        if (bind_view or action["op"] == "type") and self._surface_seq > frame.seq:
            raise Rejected("Input target changed. No input was dispatched.")
        if self.awaiting_evidence:
            raise Rejected("Another proposal is outstanding")
        self._timing = None
        if action["op"] in ("move", "hit") and current.image == frame.image:
            frame = current
        sent = time.monotonic()
        if sent - frame.received > 12:
            raise Rejected("Observation expired. Please retry.")
        if bind_view and not (action["op"] == "insert" and frame.image != current.image):
            # Keep the original 12s deadline even if a later frame is a byte-for-byte match.
            # A repainted insertion uses the original Mac snapshot for its local caret proof.
            frame = current
        self._attempt += 1
        self.metric("dispatch_review_seq", reviewed.seq)
        self.metric("dispatch_attempt", self._attempt)
        self.metric("dispatch_frame_seq", frame.seq)
        self.metric("dispatch_image_seq", self.image_seq)
        if self.controls_seq is not None:
            self.metric("controls_seq", self.controls_seq)
        self.metric("dispatch_age_ms", max(0, (sent - reviewed.received) * 1000))
        if reviewed.image != current.image:
            self.metric("dispatch_repaint", 1)
        self._frames = self._images = self._changes = 0
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = future
        try:
            if action["op"] in {"open", "search", "search_window", "search_current"}:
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
            self.emit(
                "action",
                id=token,
                action=action,
                window=frame.window,
                seq=frame.seq,
                **({"routine": True} if routine else {}),
                **({"approval": approval} if approval else {}),
            )
            self.metric("dispatch_sent", 1)
            async with asyncio.timeout(39):
                receipt, receipt_seq = await future
        except TimeoutError:
            self.metric("receipt_timeout", 1)
            self.metric("delivery_unknown", 1)
            raise
        finally:
            self.pending.pop(token, None)
        # A revocation may have arrived in the same event-loop tick as the receipt.
        self.ensure_current()
        self.metric("dispatch_ms", (time.monotonic() - sent) * 1000)
        if receipt.result != "ok":
            self.metric("receipt_refused", 1)
            if action["op"] == "search_window" and receipt.info in {
                "tab",
                "address",
                "readback",
                "results",
            }:
                self.metric("window_search_stop_" + receipt.info, 1)
            if action["op"] == "open_folder" and receipt.result == "Desktop folder unresolved":
                raise MissingTarget("Specify one desktop folder name.")
            if action["op"] == "create_folder":
                self.metric(
                    "folder_collision"
                    if receipt.result == "Desktop name occupied"
                    else "folder_refused",
                    1,
                )
            if receipt.reason:
                if receipt.info in {"link_document", "link_hit", "link_identity", "link_unavailable"}:
                    self.metric(receipt.info, 1)
                self.metric("input_" + receipt.reason, 1)
                self.metric("delivery_" + receipt.delivery, 1)
                if receipt.foreground_cause:
                    self.metric("foreground_" + receipt.foreground_cause, 1)
                if receipt.completed_fields:
                    self.metric("receipt_completed_fields", receipt.completed_fields)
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
                raise Rejected(message)
            if receipt.result == "Text target unavailable before input" and receipt.posted_at_ns is None:
                self.metric("binding_failed", 1)
                raise ViewNotPosted(_RECEIPT_ERRORS[receipt.result])
            if receipt.result in {"Exact text unavailable", "Text occurs more than once"}:
                self.metric(
                    "text_ambiguous"
                    if receipt.result == "Text occurs more than once"
                    else "text_unavailable",
                    1,
                )
                self.metric("receipt_failed", 1)
                raise Rejected(_RECEIPT_ERRORS[receipt.result])
            if receipt.result == "Text effect unconfirmed":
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
        if action["op"] == "hover" and receipt.posted_at_ns is None:
            self.metric("receipt_no_timestamp", 1)
            raise UnverifiedReaction("Pointer movement could not be verified.")
        self.receipts += 1
        self.metric("receipt_ok", 1)
        if action["op"] == "click":
            self.metric(_CLICK_PATHS.get(receipt.info, "click_unknown"), 1)
            self.metric("click_browser", int(current.app == "com.google.Chrome"))
        self.metric("receipt_posted" if receipt.posted_at_ns is not None else "receipt_no_timestamp", 1)
        if action["op"] in {"fill", "insert", "revise"}:
            if receipt.info in {
                "Verified filled text. Nothing submitted.",
                "Verified inserted text. Nothing submitted.",
                "Verified inserted range. Nothing submitted.",
                "Verified revised range. Nothing submitted.",
            }:
                self.metric("field_readback_verified", 1)
            else:
                self.metric("field_readback_unconfirmed", 1)
        if action["op"] == "open":
            self.metric("launch_requested", 1)
        if action["op"] == "select_text" and receipt.info == "Exact selection verified.":
            self.metric("text_selected", 1)
        if action["op"] == "style_text" and receipt.info in {"Style verified.", "Style already set."}:
            self.metric("style_already" if receipt.info == "Style already set." else "style_verified", 1)
        if receipt.posted_at_ns is not None and current.foreground:
            if action["op"] in {"hover", "drag", "scroll"}:
                self.metric("pointer_" + action["op"], 1)
            elif action["op"] == "click" and action.get("button") in {
                "left",
                "double",
                "right",
                "option",
            }:
                self.metric("pointer_" + action["button"], 1)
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
        if focus:
            self.metric("receipt_focus_verified", 1)
        selection_unchanged = (
            current.foreground
            and action["op"] == "select_text"
            and receipt.info == "Exact selection verified."
            and receipt.posted_at_ns is None
        )
        effect = receipt.browser_effect
        if effect:
            op = action["op"]
            click = op == "press" or (op == "click" and action.get("button") == "left")
            if not (
                current.foreground
                and current.app == "com.google.Chrome"
                and (
                    op == "scroll"
                    if effect == "scroll"
                    else op in {"type", "fill"}
                    if effect == "value"
                    else click
                )
            ):
                raise UnverifiedReaction("Browser receipt does not match the dispatched input.")
            self.metric("browser_effect_" + effect, 1)
        self._timing = DispatchTiming(
            current.seq,
            receipt_seq,
            receipt.posted_at_ns,
            focus,
            selection_unchanged,
            browser_effect=effect,
        )
        return receipt.info[:1200]
