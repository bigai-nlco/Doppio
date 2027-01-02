"""Shared action scoping and observation data for native execution."""

import time
from dataclasses import dataclass

from ...domain.actions import Action, CanvasText, Fill, Insert, Open, Overlay, Press, Revise, Search
from ...domain.annotations import resolve_overlay
from ...domain.capabilities import EDITOR_KEYS
from ...domain.context import Frame
from ...domain.decisions import MissingTarget, Rejected
from .context import Work
from .direct_edits import revision_for

RECENT_OPERATIONS = 6


@dataclass(slots=True)
class Progress:
    previous: tuple[str, dict] | None = None
    repeats: int = 0

    def check(self, image: str, data: dict) -> None:
        if (
            data["op"] in {"type", "fill", "insert", "revise"}
            and self.previous
            and self.previous[1] == data
        ):
            raise Rejected("Text input was already dispatched. Check the field before repeating it.")
        if self.previous == (image, data):
            self.repeats += 1
            if self.repeats >= 2 or data["op"] in ("compose", "clock"):
                raise Rejected("No visible progress. Inspect before retrying.")
        else:
            self.repeats = 0
        self.previous = (image, data)


def verify(action: Action, allowed: set[str], work: Work, frame: Frame | None) -> None:
    if frame and not frame.foreground and isinstance(action, Overlay):
        raise MissingTarget("Bring the window forward for annotations.")
    if action.op not in allowed:
        raise Rejected("Operation unavailable for this view or mode")
    if isinstance(action, CanvasText) and (
        not frame
        or not frame.foreground
        or not frame.image
        or frame.app != "com.google.Chrome"
        or work.desktop.service != "excalidraw"
        or not work.settings.continuous
    ):
        raise Rejected("The drawing surface changed.")
    if isinstance(action, Overlay):
        resolve_overlay(work.state.marks, action)
    if isinstance(action, Search) and "chrome" not in work.settings.applications:
        raise Rejected("Chrome is unavailable")
    if frame and not frame.same_surface(work.desktop.frame):
        raise Rejected("Surface changed during inference. Please retry.")
    if isinstance(action, Open) and action.target not in work.settings.applications:
        raise Rejected("Application unavailable")
    if isinstance(action, Press) and sum(c["id"] == action.id for c in work.desktop.controls) != 1:
        raise Rejected("Control changed")
    if isinstance(action, Revise) and revision_for(work, frame) != {
        "id": action.id,
        "before": action.before,
    }:
        raise Rejected("The prior insertion is no longer available.")
    if isinstance(action, (Fill, Insert)):
        role = "AXEmptyField" if isinstance(action, Fill) else "AXInsertField"
        if any(
            sum(c["id"] == entry.id and c["role"] == role for c in work.desktop.controls) != 1
            for entry in (action.fields if isinstance(action, Fill) else [action])
        ):
            raise Rejected("Field changed. No text was dispatched.")


def snapshot(work: Work, text: str, source: str, frame: Frame | None, allowed: set[str]) -> dict:
    state = {
        "available_ops": sorted(allowed),
        "microphone_listening": work.ui.listening,
        "current_request": text,
        "source": source,
        "recent_user_spans": list(work.state.spans)[-6:],
        "preferences": [work.instructions, work.settings.instructions],
        "memory": work.state.memory,
        "recent_operations": list(work.state.history)[-RECENT_OPERATIONS:],
        "marks": list(work.state.marks.values()),
        "app": frame.app if frame and not frame.desktop else None,
        "assisted_enabled": work.settings.assisted,
        "time": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }
    if work.state.screen_answer and (referent := work.state.screen_answer.resolve(frame)):
        state["screen_answer"] = referent
    subject = work.state.subject
    if (
        frame
        and frame.target
        and subject
        and time.monotonic() < subject.expires
        and frame.target == work.state.task_window == subject.resolve(work.desktop.windows)
    ):
        state["selected_window"] = subject.entry.name
    if frame and frame.desktop:
        state["empty_desktop"] = True
        if frame.desktop_unavailable:
            state["no_screen_image"] = True
    if (
        work.settings.continuous
        and source in {"speech", "typed"}
        and (allowed & {"open", "click", "key", "type", "press", "select_text", "style_text"})
    ):
        state["continuous"] = True
    if "open" in allowed:
        apps = work.settings.applications
        state.update(applications=sorted(apps), controls=work.desktop.controls)
        if "chrome" in apps:
            state["default_browser"] = "chrome"
        if work.desktop.service:
            state["active_service"] = work.desktop.service
            if (
                state.get("continuous")
                and frame
                and frame.foreground
                and frame.app == "com.google.Chrome"
                and "scroll" in allowed
            ):
                state["routine_scroll_limit"] = 12
    if frame and not frame.foreground:
        state.update(
            background=True, controls=work.desktop.controls, continuous=work.settings.continuous
        )
    elif frame and "key" in allowed and work.desktop.shortcut_scope in EDITOR_KEYS:
        state["shortcut_scope"] = work.desktop.shortcut_scope
    if work.state.clarification and source in {"speech", "typed"}:
        state["pending_question"] = work.state.clarification
    if work.state.destination and "open" in allowed:
        state["last_requested_destination"] = work.state.destination
    if "captions" in allowed:
        state["assistant_captions"] = work.state.captions.describe()
        defaults = work.state.captions.reset_style().describe()
        if state["assistant_captions"] != defaults:
            state["caption_reset_result"] = defaults
    return state
