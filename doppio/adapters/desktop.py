"""Native desktop boundary. Only acknowledged proposals can advance the controller."""

import asyncio
import time
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass

from ..core.evidence import same_control
from ..core.ports import Emit, Metric, Perception
from ..domain.actions import APPROVAL_OPS, Approval
from ..domain.context import DispatchTiming, Frame
from ..domain.decisions import (
    BoardNotPosted,
    ButtonNotPosted,
    FieldNotPosted,
    InputRefused,
    MissingTarget,
    Rejected,
    UnconfirmedInsertion,
    UnverifiedReaction,
    ViewNotPosted,
)
from ..domain.events import Controls, Observation, Receipt, WindowEntry
from ..domain.perception import HintsReady, NewButton
from ..metrics import NAMES
from ..services.perception import PerceptionService, PerceptionView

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


@dataclass(frozen=True, slots=True)
class _Pending:
    future: asyncio.Future[tuple[Receipt, int]]
    text: bool = False
    button: bool = False
    field: bool = False
    board: bool = False

    def preflight(self, receipt: Receipt) -> type[Rejected] | None:
        """Use the same dispatch-time evidence for recovery and the task journal."""
        if receipt.delivery == "none":
            return InputRefused
        if receipt.posted_at_ns is not None or receipt.delivery is not None:
            return None
        # Legacy results are specific to the original operation. A generic view
        # change on a field, for example, could follow a focus click.
        if self.text and receipt.result == "Text target unavailable before input":
            return ViewNotPosted
        if self.button and receipt.result == "View changed before dispatch":
            return ButtonNotPosted
        if self.field and receipt.result == "Field changed or unavailable":
            return FieldNotPosted
        if self.board and receipt.result == "Expired permission or changed board":
            return BoardNotPosted
        return None


class NativeDesktop:
    """One latest observation and up to one unacknowledged input per work item."""

    def __init__(
        self,
        emit: Emit,
        metric: Metric,
        ensure_current: Callable[[], None],
        permitted: Callable[[], bool],
        before_input: Callable[[], Awaitable[None]] | None = None,
        *,
        observed: Callable[[], None] | None = None,
        check_action: Callable[[dict, Frame], bool] | None = None,
    ):
        self.emit = emit
        self.metric = metric
        self.ensure_current = ensure_current
        self.permitted = permitted
        self.before_input = before_input
        self.observed = observed
        self.check_action = check_action
        self._scene = PerceptionService()
        self._reader = PerceptionView(self._scene)
        self.pending: dict[str, _Pending] = {}
        self._timing: DispatchTiming | None = None
        self._attempt = 0
        self._settling = False

    @property
    def perception(self) -> Perception:
        return self._reader

    @property
    def generation(self) -> object:
        return self._scene.generation

    @property
    def frame(self) -> Frame | None:
        return self._scene.frame

    @property
    def windows(self) -> tuple[WindowEntry, ...]:
        return self._scene.windows

    @property
    def controls(self) -> list[dict]:
        return self._scene.controls

    @property
    def service(self) -> str | None:
        return self._scene.service

    @property
    def editor(self) -> bool:
        return self._scene.editor

    @property
    def shortcut_scope(self) -> str | None:
        return self._scene.shortcut_scope

    @property
    def modal_active(self) -> bool:
        return self._scene.modal_active

    @property
    def invalidated(self) -> asyncio.Event:
        return self._scene.invalidated

    @property
    def control_revision(self) -> int:
        return self._scene.control_revision

    @property
    def image_revision(self) -> int:
        return self._scene.image_revision

    @property
    def image_seq(self) -> int:
        return self._scene.image_seq

    def _cancel_pending(self) -> None:
        self._timing = None
        self._settling = False
        for pending in self.pending.values():
            pending.future.cancel()
        self.pending.clear()

    def revoke(self) -> None:
        self._scene.revoke()
        self._cancel_pending()

    def retire_controls(self) -> None:
        self._scene.retire_controls()

    def reset(self) -> None:
        self._scene.reset()
        self._cancel_pending()

    def observe(self, msg: Observation) -> None:
        previous = self.frame
        last_change = self._scene.changed_at
        editable = self.editor or any(c["role"].endswith("Field") for c in self.controls)
        self._scene.observe(msg)
        if (
            editable
            and last_change
            and self._scene.changed_at > last_change
            and previous
            and previous.same_surface(self.frame)
        ):
            self.metric("field_repaint_ms", (self._scene.changed_at - last_change) * 1000)

    def labels(self, msg: Controls) -> None:
        if self.permitted() and self._scene.labels(msg):
            self.metric("scan_incomplete", 1)

    async def target_window(self, key: str, *, present: bool) -> Frame:
        """Bind one approved window and wait for an exact, fresh capture acknowledgement."""
        if self.before_input:
            await self.before_input()
        self.ensure_current()
        origin = self.frame
        if (
            not origin
            or not origin.target
            or self.awaiting_evidence
            or sum(item.key == key for item in self.windows) != 1
            or time.monotonic() - origin.received > 2
        ):
            raise MissingTarget("The requested window is no longer available.")
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        self.pending[token] = _Pending(future)
        start = time.monotonic()
        try:
            self.emit(
                "target_window", id=token, key=key, present=present, window=origin.window, seq=origin.seq
            )
            async with asyncio.timeout(4):
                receipt, _ = await future
                self.ensure_current()
                if receipt.result == "User active":
                    raise Rejected(
                        "Finish using the other app, then ask me to bring the task window forward."
                    )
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
                    await self._scene.wait_update()
        except TimeoutError:
            raise MissingTarget("The selected window did not become ready.") from None
        finally:
            self.pending.pop(token, None)

    async def visible_controls(
        self,
        budget: float = 0.45,
        *,
        route_only: bool = False,
        after_buttons: set[str] | None = None,
        quiet: float = 0,
    ) -> None:
        """Give parallel AX discovery a chance to catch up with a changed image."""
        deadline = asyncio.get_running_loop().time() + budget

        buttons = after_buttons is not None
        condition = NewButton(frozenset(after_buttons)) if buttons else HintsReady(route_only)
        scene = self.perception.snapshot()
        if scene and (buttons or quiet or not condition.matches(scene)):
            started = time.monotonic()
            try:
                async with asyncio.timeout_at(deadline):
                    while True:
                        self.ensure_current()
                        ready = await self.perception.wait_for(condition, deadline=deadline)
                        # Keep the existing pixel clock. Scan readiness and quiet
                        # time share a budget and a heartbeat never restarts it.
                        remaining = self._scene.changed_at + quiet - time.monotonic()
                        if remaining <= 0 or (not buttons and any(c.modal for c in ready.controls)):
                            break
                        await self._scene.wait_update(remaining)
                        if (
                            not scene.frame.same_surface(self.frame)
                            or self.frame.surface_seq > scene.frame.seq
                        ):
                            raise Rejected("Window changed during control discovery.")
            except TimeoutError:
                self.metric("goal_scan_timeout" if buttons else "scan_timeout", 1)
                if quiet and time.monotonic() < self._scene.changed_at + quiet:
                    self.ensure_current()
                    self.metric("goal_unsettled", 1)
                    raise UnverifiedReaction("The result is still changing.") from None
            if not buttons:
                self.metric("scan_wait_ms", (time.monotonic() - started) * 1000)
        self.ensure_current()

    def receive(self, msg: Receipt) -> None:
        pending = self.pending.get(msg.id)
        if pending and not pending.future.done():
            # A frame can arrive after this callback but before dispatch() resumes.
            pending.future.set_result((msg, self.frame.seq if self.frame else -1))

    async def next_frame(self, after: int, window: str | None = None) -> Frame:
        async with asyncio.timeout(4):
            while not self.frame or self.frame.seq <= after:
                await self._scene.wait_update()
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
            and self._scene.surface_seq <= pending.sent_seq < self._scene.last_change[0]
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
                    if self._timing is not timing or not self.permitted() or not current:
                        raise Rejected("Control released while waiting for the screen.")
                    if not destinations and (
                        self._scene.surface_seq > timing.sent_seq or not before.same_surface(current)
                    ):
                        raise Rejected("Window changed. Control released.")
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
                            or (
                                timing.shows_after(*self._scene.last_change)
                                and current.image != before.image
                            )
                        )
                    ):
                        # A transition can paint its first frame before a
                        # dialog or result has settled. Heartbeats never
                        # restart this interval or move the response deadline.
                        remaining = self._scene.changed_at + quiet - time.monotonic()
                        if remaining > 0:
                            if watch_dialog and self._scene.dialog_ready:
                                # A fresh modal is an intermediate state. The
                                # continuation still needs its own visual review.
                                self.metric("dialog_ready", 1)
                            else:
                                await self._scene.wait_update(remaining)
                                continue
                        if current.image != before.image:
                            self.metric("observed_change", 1)
                            if self.observed and before.same_surface(current):
                                self.observed()
                        return current
                    # Single event loop. Register without yielding between the scan and wait.
                    await self._scene.wait_update()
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
                if current.captured_at_ns is None or self._scene.last_change[1] is None:
                    self.metric("settle_missing_clock", 1)
                elif self._scene.last_change[1] <= timing.posted_at_ns:
                    self.metric("settle_early_frame", 1)
            raise UnverifiedReaction("No verified screen reaction. Inspect before continuing.") from None
        finally:
            # Revocation may already have advanced the metric sink to a new turn.
            if self._timing is timing:
                self._timing = None
                self._settling = False
                self.metric("settle_ms", (time.monotonic() - start) * 1000)

    @property
    def timed_input(self) -> bool:
        return self._timing is not None and self._timing.posted_at_ns is not None

    @property
    def awaiting_evidence(self) -> bool:
        return bool(self.pending) or self._settling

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
                    if (
                        scoped
                        and scoped["op"] in {"press", "fill", "insert"}
                        and (
                            current.incomplete_seq != reviewed.incomplete_seq
                            or current.controls_incomplete
                        )
                    ):
                        raise Rejected("Control discovery failed during review.")
                    if scoped and same_control(scoped, reviewed, current):
                        return current
                    await self._scene.wait_update()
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
        review_invalidated = self.invalidated
        if self.before_input:
            await self.before_input()
        self.ensure_current()
        current = self.frame
        if not self.permitted() or not frame or not current or not frame.same_surface(current):
            raise Rejected("Control requires an approved, current window")
        if approval is not None and (
            approval not in {"purchase", "admin"}
            or routine
            or not frame.foreground
            or action["op"] not in APPROVAL_OPS
        ):
            raise Rejected("Invalid protected action.")
        if frame.desktop and (
            action["op"] not in {"open", "search"} or self._scene.surface_seq > frame.seq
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
                "click",
                "press",
                "key",
                "drag",
                "canvas_text",
                "scroll",
            }
        )
        if action["op"] == "key" and (origin := action.get("origin")):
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
        # Revalidate after both speech and repaint waits. A transient repaint
        # cannot restore the authority of a reviewed task, even on identical pixels.
        if (
            self.check_action
            and self.check_action(action, self.frame)
            and (
                review_invalidated.is_set()
                or self.modal_active
                or self.frame.review_blocked
                or self.frame.incomplete_seq != frame.incomplete_seq
                or (
                    frame.control_revision is not None
                    and frame.control_revision != self.control_revision
                )
                or self.image_revision > frame.seq
                or self.frame.surface_seq > frame.seq
            )
        ):
            raise Rejected("The view changed before resumed input. Inspect before continuing.")
        if (bind_view or action["op"] == "type") and self._scene.surface_seq > frame.seq:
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
        self._attempt += 1
        if action["op"] in {"fill", "insert"} and self._scene.changed_at:
            self.metric("field_view_age_ms", (sent - self._scene.changed_at) * 1000)
        self.metric("dispatch_attempt", self._attempt)
        token = uuid.uuid4().hex
        future = asyncio.get_running_loop().create_future()
        named = action["op"] == "insert" or (
            action["op"] == "fill" and len(action.get("fields", ())) == 1
        )
        pending = self.pending[token] = _Pending(
            future,
            text=action["op"] in {"drag", "key", "type"}
            or (action["op"] == "click" and action.get("button") == "double"),
            button=action["op"] == "press" and routine and approval is None and current.foreground,
            field=named and routine and current.app == "com.google.Chrome" and current.foreground,
            board=action["op"] == "move",
        )
        try:
            if action["op"] in {"open", "search"}:
                self.metric("active_service", int(self.service is not None))
                self.retire_controls()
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
            async with asyncio.timeout(39):
                receipt, receipt_seq = await future
        finally:
            self.pending.pop(token, None)
        # A revocation may have arrived in the same event-loop tick as the receipt.
        self.ensure_current()
        self.metric("dispatch_ms", (time.monotonic() - sent) * 1000)
        if receipt.result != "ok":
            refusal = pending.preflight(receipt)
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
                if refusal is not InputRefused:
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
            if refusal is ViewNotPosted:
                self.metric("binding_failed", 1)
                raise ViewNotPosted(_RECEIPT_ERRORS[receipt.result])
            if refusal is ButtonNotPosted:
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
                raise Rejected(_RECEIPT_ERRORS[receipt.result])
            if receipt.result == "Text effect unconfirmed":
                self.metric("receipt_failed", 1)
                raise UnverifiedReaction(_RECEIPT_ERRORS[receipt.result])
            if receipt.result == "Editor focus changed before the shortcut":
                self.metric("editor_focus_unavailable", 1)
            if refusal is FieldNotPosted:
                self.metric("receipt_stale", 1)
                self.metric("field_unavailable", 1)
                raise FieldNotPosted(_RECEIPT_ERRORS[receipt.result])
            if refusal is BoardNotPosted:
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
        self.metric("receipt_ok", 1)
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
        self._timing = DispatchTiming(
            current.seq, receipt_seq, receipt.posted_at_ns, focus, selection_unchanged
        )
        return receipt.info[:1200]
