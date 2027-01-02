"""One committed turn. Policy providers have no input primitive or desktop capability."""

import asyncio
import time
from contextlib import aclosing
from dataclasses import dataclass, replace

from ...domain.actions import (
    Action,
    CanvasText,
    Captions,
    Click,
    CloseWindow,
    CreateFolder,
    Fill,
    Finish,
    Insert,
    Key,
    MoveFolder,
    Open,
    OpenFolder,
    Overlay,
    Plan,
    Play,
    Press,
    Revise,
    Round,
    Scan,
    Search,
    SelectText,
    StyleText,
    Track,
    TypeText,
    Wait,
)
from ...domain.annotations import resolve_overlay
from ...domain.capabilities import EDITOR_KEYS, PARENT_SERVICE, available, editor_command
from ...domain.context import Frame
from ...domain.decisions import (
    DiscoverTarget,
    ExecutionBlocked,
    FieldNotPosted,
    InputRefused,
    InvalidPlan,
    MissingTarget,
    NeedsEvidence,
    PolicyDenied,
    Rejected,
    Uncertain,
    UnchangedView,
    UnclearEdit,
    UnclearGoal,
    UnconfirmedInsertion,
    UnverifiedPointer,
    UnverifiedReaction,
    ViewNotPosted,
)
from ..candidates import range_editor
from ..intent import control_candidate, edit_mark
from ..scope import asks_for_instructions, may_have_more_steps, names_button
from ..workflows.captions import acknowledge_edit, apply_change
from ..workflows.context import Work
from ..workflows.conversation import clarify, converse, guard_question, inspect_view
from ..workflows.delegation import anchors, current_board, delegate, manual_move
from ..workflows.direct_edits import direct_edit, remember_insertion, revision_for
from ..workflows.editing import (
    SelectionView,
    editor_review_frame,
    fields_arrived,
    focus_empty_field,
    insertion_complete,
    refresh_named_entry,
    same_editor,
    verify_named_insertion,
)
from ..workflows.gestures import score_round
from ..workflows.objects import workspace_effect
from ..workflows.sequence import StepStream
from ..workflows.video import scan
from ..workflows.visual_links import current_link, reveal_target, visual_result
from ..workflows.workspace import arrange, bind_reference
from .navigation import (
    current_press,
    landing_button,
    landing_frame,
    launch_destination,
    launch_only,
    needs_follow_up,
    open_editor,
    open_result,
    result_page,
)
from .outcomes import TurnGoal, observe_change
from .shortcuts import DirectChoices
from .windows import InputRecovery, WindowRoute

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


def can_search_window(work: Work, frame: Frame | None) -> bool:
    return bool(
        work.bound_target
        and frame
        and frame.target == work.bound_target
        and frame.foreground
        and frame.app == "com.google.Chrome"
        and work.settings.window_search
        and "chrome" in work.settings.applications
    )


def verify(action: Action, allowed: set[str], work: Work, frame: Frame | None) -> None:
    if work.bound_target and (
        not frame
        or frame.target != work.bound_target
        or isinstance(action, Open)
        or isinstance(action, Search)
        and not can_search_window(work, frame)
    ):
        raise ExecutionBlocked("The action is outside the requested window.")
    if frame and not frame.foreground and isinstance(action, Overlay):
        raise ExecutionBlocked("Bring the window forward for annotations.")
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
    # Navigation can retire launch authority without retiring the current
    # page's evidence. A press ID must still resolve to a reviewed label.
    if "open" in allowed or (frame and frame.foreground and "press" in allowed):
        state["controls"] = work.desktop.controls
        if work.desktop.service:
            state["active_service"] = work.desktop.service
    if "open" in allowed:
        apps = work.settings.applications
        state["applications"] = sorted(apps)
        if labels := work.settings.labels():
            state["application_labels"] = labels
        if "chrome" in apps:
            state["default_browser"] = "chrome"
    if (
        work.settings.continuous
        and source in {"speech", "typed"}
        and work.desktop.service
        and frame
        and frame.foreground
        and frame.app == "com.google.Chrome"
        and "scroll" in allowed
    ):
        state["routine_scroll_limit"] = 12
    if (
        frame
        and frame.foreground
        and not frame.desktop
        and frame.app not in {"com.google.Chrome", "com.apple.Safari"}
        and "click" in allowed
        and not work.desktop.editor
        and not work.desktop.shortcut_scope
        and not any(c["role"].endswith("Field") for c in work.desktop.controls)
    ):
        state["native_item_scope"] = True
    if work.objective:
        state["navigation_scope"] = work.objective
    if frame and (viewport := getattr(work.desktop, "viewport", None)):
        state["viewport"] = viewport
    if "open_folder" in allowed:
        state["recent_creation"] = work.state.creation is not None
    state.update(work.state.references(frame))
    state.update(work.state.task_context(frame))
    if source in {"speech", "typed"}:
        if work.state.amendments:
            state.update(work.state.goal_context())
        reference = work.state.reference_for(frame, work.desktop.windows)
        if work.state.reference and not reference:
            raise ExecutionBlocked("The reference expired or the destination changed.")
        state.update(reference)
    if "search" in allowed:
        state.update(work.state.search_context(frame))
    if work.bound_target:
        state["window_bound"] = True
        state["controls"] = work.desktop.controls
        if work.desktop.service:
            state["active_service"] = work.desktop.service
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


async def direct_press(work: Work, text: str, source: str) -> bool:
    original = work.desktop.frame
    if (
        not original
        or not work.desktop.controls
        or len(text) >= 120
        or work.state.clarification
        or work.settings.continuous
        or original.app == "com.google.Chrome"
    ):
        return False
    allowed = available(original.app, not work.settings.control, work.settings.assisted, source)
    if "press" not in allowed:
        return False
    nomination = await control_candidate(work.models, text, work.desktop.controls)
    work.ui.check_current()
    if not nomination:
        return False
    key, scope = nomination
    action = Press(op="press", id=key)
    verify(action, allowed, work, original)
    if not original.same_view(work.desktop.frame):
        raise ExecutionBlocked("The requested control changed.")
    initial = Plan(alternatives=[action])
    initial._goal = "gesture" if scope == "single" else "outcome"
    await plan_steps(work, text, source, guide=False, initial=initial)
    return True


async def execute(
    work: Work,
    text: str,
    source: str,
    intent: str,
    route: WindowRoute | None = None,
    *,
    direct: DirectChoices | None = None,
) -> None:
    """Route from live intent. Unaddressed and quoted input never enters planning."""
    if intent == "chat":
        await converse(work, text, source)
        return
    if intent == "clarify":
        await clarify(work, text, source, "missing_detail")
        return
    try:
        if intent in {
            "navigate",
            "command",
            "reference",
            "activate",
            "arrange",
            "launch",
            "follow",
        } and source in {"speech", "typed"}:
            previous = work.state.reference if intent == "reference" else None
            work.state.begin_task(text, amend=work.state.continuing or bool(work.state.clarification))
        if direct and direct.objective and source in {"speech", "typed"} and work.settings.control:
            work = replace(work, objective=direct.objective)
            if work.objective.endswith(("_file", "_folder")) and work.settings.file_control:
                if not direct.frame.same_surface(work.desktop.frame):
                    raise ExecutionBlocked("The workspace changed.")
                await workspace_effect(work, text, work.objective)
                return
        if intent == "reference":
            work = await bind_reference(work, route, text, source)
            if previous and previous[2] > time.monotonic() and previous[:2] == work.state.reference[:2]:
                work.state.prior_visual_reference = previous[3]
                work.desktop.metric("reference_reused", 1)
            route = None
            direct = None
            intent = "command"
        elif intent == "arrange":
            await arrange(work, route, text, source)
            return
        elif intent == "activate":
            if not route or route.choice in {"none", "ask", "desktop", ""}:
                raise MissingTarget("Select an existing window.")
            await route.bind(work, "command")
            if (
                not work.desktop.frame
                or not work.desktop.frame.foreground
                or work.desktop.frame.target != work.state.task_window
            ):
                raise ExecutionBlocked("The requested window is not foreground.")
            work.desktop.metric("window_activated", 1)
            work.state.close_question()
            return
        if route:
            intent = await route.bind(work, intent)
            if route.choice == "desktop":
                if intent == "inspect":
                    raise ExecutionBlocked("The Desktop is not currently shared.")
                work = replace(work, desktop_target=True)
                direct = None
            elif route.choice not in {"", "ask", "none"} and intent == "command":
                work = replace(
                    work,
                    visibility=route.visibility,
                    bound_target=work.state.task_window if route.constrained else None,
                )
            if route.refreshed or not route.frame.same_surface(work.desktop.frame):
                direct = None
            if route.foreground_task and intent == "command":
                if (
                    not route.frame.same_surface(work.desktop.frame)
                    or work.desktop.frame.surface_seq > route.frame.seq
                    or route.choice == "desktop"
                ):
                    raise ExecutionBlocked("The delegated surface changed.")
                intent = route.foreground_task
        if intent == "inspect":
            await inspect_view(work, text, source)
            return
        frame = work.desktop.frame
        if work.settings.tab_control and frame and frame.foreground and frame.app == "com.google.Chrome":
            if work.objective in {"previous_tab", "close_tab", "save_image"}:
                await workspace_effect(work, text, work.objective)
                return
            if work.objective in {"current_search", "new_search", "explore"} and frame.target:
                work = replace(work, bound_target=frame.target)
                intent = "command" if work.objective == "explore" else "navigate"
                direct = None
        if work.objective == "explore" and work.bound_target and work.settings.tab_control:
            proposed = await reveal_target(work, text)
            if proposed:
                await plan_steps(work, text, source, guide=False, initial=proposed)
                return
        if (
            work.objective == "close_window"
            and work.settings.window_close
            and frame
            and frame.foreground
            and not frame.desktop
        ):
            await plan_steps(
                work,
                text,
                source,
                guide=False,
                initial=Plan(alternatives=[CloseWindow(op="close_window")]),
            )
            return
        await _execute(work, text, source, intent, direct)
    except PolicyDenied:
        work.state.close_question()
        raise
    except (ExecutionBlocked, InputRefused, NeedsEvidence):
        # Missing host evidence is not a missing user instruction. Do not leave
        # a stale answer pending for the next, unrelated task.
        work.desktop.metric("execution_blocked", 1)
        work.state.close_question()
        raise
    except (UnverifiedReaction, MissingTarget) as problem:
        if (
            (not work.settings.continuous and not route)
            or source not in {"speech", "typed"}
            or intent in {"ignore", "content", "stop", "cancel"}
            or work.state.delegation
        ):
            raise
        # No resumption of the plan that generated the uncertain effect.
        # The only permitted response is a reviewed, local follow-up question.
        work.ui.check_current()
        work.desktop.metric(
            "effect_unknown" if isinstance(problem, UnverifiedReaction) else "goal_blocked", 1
        )
        verification = "missing_target"
        if intent in {"up", "down", "left", "right"}:
            verification = "missing_game"
        elif route and route.choice == "ask":
            work.desktop.metric("window_ambiguous", 1)
            verification = "ambiguous_window"
        if isinstance(problem, UnverifiedReaction):
            verification = "unconfirmed_input"
            if work.state.spans and work.state.spans[-1]["turn"] == work.ui.turn:
                work.state.spans[-1]["unconfirmed_operation"] = True
            if work.state.history:
                work.state.history[-1]["unconfirmed_operation"] = True
                if isinstance(problem, UnchangedView) and work.state.history[-1]["action"]["op"] in {
                    "click",
                    "press",
                }:
                    # Another task detail cannot establish control focus. Do not
                    # leave a question that invites resuming the unverified click.
                    work.desktop.metric("execution_blocked", 1)
                    work.state.close_question()
                    raise ExecutionBlocked(str(problem)) from None
        await clarify(work, text, source, verification, distinction=route.distinction if route else "")


async def _execute(
    work: Work, text: str, source: str, intent: str, direct: DirectChoices | None = None
) -> None:
    work.ui.check_current()
    if intent == "ignore":
        return
    if intent == "stop":
        work.ui.emit("pause", message="Stopped")
        work.ui.shutdown()
        return
    if intent == "cancel":
        work.state.forget_task()
        work.state.close_question()
        work.state.task_window = None
        work.state.destination = ""
        work.state.delegation = ""
        work.state.memory = ""
        work.ui.emit("release")
        return
    if source != "proactive":
        work.state.spans.append({"source": source, "text": text, "turn": work.ui.turn})
    if (
        source in {"speech", "typed"}
        and intent != "content"
        and (intent == "guide" or asks_for_instructions(text))
    ):
        work.state.delegation = ""
        await plan_steps(work, text, source, guide=True)
        return
    if intent in ("left", "right", "up", "down"):
        await manual_move(work, intent, source)
        return
    if intent == "follow":
        work.state.delegation = ""
        candidate = await current_link(work, text, source)
        if candidate is None and work.settings.tab_control and work.desktop.service == "other":
            candidate = await reveal_target(work, text)
        await plan_steps(work, text, source, guide=not work.settings.control, initial=candidate)
        return
    if intent == "delegate" and source in {"speech", "typed"} and work.settings.control:
        await delegate(
            work,
            Play(op="play", autonomous=True),
            work.desktop.frame,
            routine=work.settings.continuous,
            request=text,
        )
        return
    if intent == "content":
        if not work.state.memory:
            return
        source = "content"
    elif intent not in {"command", "navigate", "clarify", "launch"}:
        if work.state.caption is not None and not work.state.marks:
            await acknowledge_edit(work, text, source, intent)
            return
        if len(work.state.marks) == 1 and work.state.caption is None:
            work.ui.overlay(edit_mark(intent, next(iter(work.state.marks.values()))))
            return
    if source != "proactive":
        work.state.delegation = ""
    guide = not work.settings.control or source == "proactive"
    if intent == "launch" and may_have_more_steps(text):
        # A coarse route must not lose a second instruction. Resolve the
        # destination without pixels, then inspect it for remaining work.
        intent = "navigate"
    if (
        direct
        and not guide
        and work.settings.continuous
        and source in {"typed", "speech"}
        and not work.state.clarification
    ):
        if intent == "launch":
            if isinstance(direct.action, Open):
                work.desktop.metric("direct_launch", 1)
                await launch_destination(work, text, direct.action, direct.frame)
                return
            # The shortcut was attempted in the intent call. Never ask the
            # same questions a second time or upload the current document.
            work.desktop.metric("direct_launch_fallback", 1)
            intent = "resolve_launch"
        elif (
            intent == "command"
            and direct.table
            and isinstance(direct.action, (Fill, Insert, Key, SelectText))
        ):
            action = direct.action
            tool = isinstance(action, Key)
            ready = await direct.for_review(work.desktop) if not tool or work.visual_decisions else None
            work.ui.check_current()
            if ready:
                work.desktop.metric("table_candidate", 1)
                candidate = Plan(alternatives=[action])
                if tool:
                    candidate._goal = "outcome" if direct.outcome else "gesture"
                await plan_steps(work, text, source, guide=False, initial=candidate, table=ready)
                return
            work.desktop.metric("table_stale", 1)
        elif intent == "command" and isinstance(direct.action, Press):
            # This vote used only the user's label, never screen coordinates
            # or pixels. An animation can invalidate the scan while Jev works.
            # Rebind only to the same document-scoped ID on the newest frame.
            if direct.frame.app == "com.google.Chrome" and not work.desktop.controls:
                await work.desktop.visible_controls(budget=0.4)
                work.ui.check_current()
            frame = work.desktop.frame
            if (
                direct.frame.same_surface(frame)
                and (direct.frame.same_view(frame) or frame.app == "com.google.Chrome")
                and frame.foreground
                and direct.button in work.desktop.controls
                and sum(
                    c["role"] == "AXButton" and names_button(text, c["label"])
                    for c in work.desktop.controls
                )
                == 1
            ):
                action = direct.action
                verify(action, available(frame.app, False, work.settings.assisted, source), work, frame)
                work.ui.check_current()
                work.desktop.metric("direct_button", 1)
                candidate = Plan(alternatives=[action])
                candidate._goal = "outcome" if direct.outcome else "gesture"
                # The explicit one-gesture shortcut has already been scoped.
                # Dialog effects and outcomes require independent visual review.
                if not direct.outcome and not direct.button.get("modal"):
                    candidate._routine = candidate.alternatives[0]
                await plan_steps(work, text, source, guide=False, initial=candidate)
                return
            work.desktop.metric("direct_button_fallback", 1)
    if (
        not guide
        and work.settings.continuous
        and intent in {"launch", "navigate"}
        and work.desktop.frame
        and work.desktop.frame.app == "com.google.Chrome"
    ):
        await work.desktop.visible_controls()
    if intent == "launch" and not guide and source in {"typed", "speech"}:
        try:
            if await launch_only(work, text):
                return
        except Uncertain:
            # The fast path has no accepted target. The committed command can
            # still be resolved by a fresh, independently reviewed plan. Do
            # not submit a search or allow actions outside the registry here.
            intent = "resolve_launch"
        else:
            intent = "navigate"
    if (
        not guide
        and not work.desktop_target
        and source in {"typed", "speech"}
        and await direct_press(work, text, source)
    ):
        return
    await plan_steps(
        work, text, source, guide, intent=intent, table=direct if direct and direct.table else None
    )


async def plan_steps(
    work: Work,
    text: str,
    source: str,
    guide: bool,
    *,
    intent="command",
    initial: Plan | None = None,
    table: DirectChoices | None = None,
) -> None:
    async with aclosing(StepStream(work)) as stream:
        await _steps(work, text, source, guide, intent, initial, table, stream)


async def _steps(
    work: Work,
    text: str,
    source: str,
    guide: bool,
    intent: str,
    initial: Plan | None,
    table: DirectChoices | None,
    stream: StepStream,
):
    enter_created = False
    proactive = source == "proactive"
    progress = Progress()
    opened_views: set[str] = set()
    navigation_progress = ""
    activated_labels: list[str] = []
    refreshed: set[str] = set()
    reinspected = False
    corrected_format = False
    repair_next = False
    corrections = 0
    expired_plan = False
    label_posted = False
    consecutive_waits = 0
    waited_view = None
    wait_result = None
    observed_input: Frame | None = None
    goal = TurnGoal(initial._goal if initial else None)
    recovery = InputRecovery()
    preflight: tuple[Frame, Action] | None = None
    selected: SelectText | None = None
    selected_view: SelectionView | None = None
    answered = work.state.clarification if source in {"typed", "speech"} else None

    async def recover(before: Frame | None, reason: str = "") -> bool:
        nonlocal initial, table, observed_input
        current = work.desktop.frame
        if (
            guide
            or not before
            or not current
            or selected
            or preflight
            or goal.approval
            or source not in {"typed", "speech"}
            or not work.settings.continuous
            or not work.visibility
            or before.target != work.state.task_window
            or (not reason and not current.rebound(before, work.ui.turn))
        ):
            return False
        fresh = await recovery.refresh(work, before, reason=reason, until=goal.deadline)
        if goal.surface and (
            not goal.surface.same_surface(fresh) or fresh.surface_seq > goal.surface.seq
        ):
            goal.rebind(fresh, work.desktop.controls)
        initial = table = observed_input = None
        return True

    for step in range(1 if proactive else work.max_steps):
        work.ui.check_current()
        recovery.check()
        frame = work.desktop.frame
        work.desktop.metric("turn_step", step + 1)
        if goal.surface and not goal.surface.same_surface(frame):
            if await recover(goal.surface):
                frame = work.desktop.frame
        goal.check(frame)
        if (
            not guide
            and not work.desktop_target
            and frame
            and (frame.app == "com.google.Chrome" or not frame.foreground or goal.surface or selected)
            and work.settings.continuous
            and (step or intent == "command")
            and source in {"typed", "speech"}
        ):
            if goal.surface and navigation_progress == "activated_button":
                await work.desktop.visible_controls(
                    budget=0.45, after_buttons=goal.previous_buttons | goal.consumed
                )
            elif navigation_progress in {"opened_result", "activated_button"} or (
                frame.foreground and not work.desktop.controls and work.desktop.editor
            ):
                await work.desktop.visible_controls(budget=1.0)
            else:
                await work.desktop.visible_controls()
            work.ui.check_current()
            if not frame.same_surface(work.desktop.frame):
                if not await recover(frame):
                    raise Rejected("Window changed during control discovery.")
            frame = work.desktop.frame
            goal.check(frame)
        if (
            frame
            and not frame.foreground
            and (
                work.visibility == "present"
                or work.visibility == "prefer"
                and not any(c["role"] == "AXButton" for c in work.desktop.controls)
            )
        ):
            if await recover(frame, "background"):
                frame = work.desktop.frame
        image = frame.image if frame else ""
        allowed = available(frame.app if frame else None, guide, work.settings.assisted, source)
        if work.bound_target:
            if not frame or frame.target != work.bound_target:
                raise ExecutionBlocked("The requested window changed.")
            allowed.discard("open")
            if not can_search_window(work, frame) or source not in {"typed", "speech"}:
                allowed.discard("search")
        if (
            not step
            and work.settings.window_close
            and not guide
            and frame
            and frame.foreground
            and not frame.desktop
            and image
            and frame.target
            and source in {"speech", "typed"}
            and "click" in allowed
        ):
            allowed.add("close_window")
        if work.objective == "explore":
            allowed.discard("search")
            allowed.discard("open")
        if frame and frame.desktop:
            allowed &= {"open", "search", "captions", "done", "fail", "ask"}
        if work.desktop_target:
            allowed &= {"done", "fail", "ask"}
            image = ""
        if (
            not step
            and frame
            and frame.foreground
            and (frame.desktop or work.desktop_target)
            and not guide
            and source in {"speech", "typed"}
            and work.settings.desktop_folders
            and not work.settings.file_control
        ):
            allowed.update({"create_folder", "open_folder"})
            if work.settings.folder_transfer:
                allowed.add("move_folder")
        if enter_created:
            if (
                not frame
                or not frame.foreground
                or not (frame.desktop or work.desktop_target)
                or work.state.creation is None
            ):
                raise ExecutionBlocked("The desktop target changed after creation.")
            allowed = {"open_folder", "fail", "ask"}
        if (
            "click" in allowed
            and work.settings.pointer_hover
            and frame
            and frame.foreground
            and image
            and not guide
            and source in {"speech", "typed"}
        ):
            allowed.add("hover")
        if frame and not frame.foreground:
            allowed &= {"ask", "wait", "done", "fail", "captions", "press"}
            if not any(item["role"] == "AXButton" for item in work.desktop.controls):
                allowed.discard("press")
        if "chrome" not in work.settings.applications:
            allowed.discard("search")
        if not step and not guide:
            work.desktop.metric(
                "search_unavailable"
                if "search" not in allowed
                else "search_scoped"
                if work.bound_target
                else "search_global",
                1,
            )
        if "type" in allowed and source in {"speech", "typed"}:
            if (
                not label_posted
                and work.settings.continuous
                and frame
                and image
                and frame.foreground
                and frame.app == "com.google.Chrome"
                and work.desktop.service == "excalidraw"
            ):
                allowed.add("canvas_text")
            roles = [c["role"] for c in work.desktop.controls]
            if frame:
                work.desktop.metric("observe_seq", frame.seq)
            work.desktop.metric("control_count_links", roles.count("AXLink"))
            work.desktop.metric("control_count_results", roles.count("AXSearchResult"))
            work.desktop.metric("controls_count", len(roles))
            work.desktop.metric("controls_empty_fields", roles.count("AXEmptyField"))
            work.desktop.metric("controls_insert_fields", roles.count("AXInsertField"))
            work.desktop.metric("controls_focused_fields", roles.count("AXFocusedField"))
            field_roles = set(roles)
            if "AXEmptyField" in field_roles:
                allowed.add("fill")
            if "AXInsertField" in field_roles and frame and frame.app == "com.google.Chrome":
                allowed.add("insert")
                if not step and intent == "command" and revision_for(work, frame):
                    allowed.add("revise")
        if preflight:
            original, gesture = preflight
            if not original.same_surface(frame) or time.monotonic() - original.received >= 12:
                raise ExecutionBlocked("Text target verification expired.")
            allowed &= {gesture.op, "ask", "fail"}
        if selected:
            if not selected_view:
                raise ExecutionBlocked("The selection is unavailable.")
            selected_view.check(work, frame)
            allowed = {"style_text"}
        state = snapshot(work, text, source, frame, allowed)
        if (
            work.settings.key_sequences
            and state.get("native_item_scope")
            and "key" in allowed
            and source in {"speech", "typed"}
            and not guide
            and frame
            and frame.app != "com.apple.finder"
        ):
            allowed.add("keys")
            state["available_ops"] = sorted(allowed)
        if work.desktop_target:
            state = {
                "available_ops": sorted(allowed),
                "source": source,
                "current_request": text,
                "desktop_target": True,
                "no_screen_image": True,
                "continuous": work.settings.continuous and not guide,
                "recent_creation": work.state.creation is not None,
                **work.state.references(None),
                **({"pending_question": answered} if answered else {}),
            }
        if enter_created:
            state.update(enter_created=True, continuous=True)
        if selected:
            state.update(verified_literal=selected.text, requested_style=selected.then.model_dump())
        else:
            goal.constrain(state, allowed)
        # Heartbeats alone do not count as progress. Reset on new content or a
        # different binding, even when a navigation stage has already expired.
        view = (frame.scope(), frame.document, frame.image, frame.bindings) if frame else None
        if view != waited_view:
            consecutive_waits = 0
        if consecutive_waits >= 2 and state.get("continuous") and not guide:
            state["consecutive_waits"] = consecutive_waits
        if wait_result:
            state["wait_result"] = wait_result
            wait_result = None
        # Rolling history cannot tell the planner how far into this turn it is.
        # Keep short requests and the length of the history unchanged.
        if step >= RECENT_OPERATIONS and state.get("continuous") and not guide:
            state["turn_steps_left"] = work.max_steps - step
        if reinspected:
            state["reinspected"] = True
        if navigation_progress:
            state["navigation_progress"] = navigation_progress
            if navigation_progress == "activated_button" and activated_labels:
                state["activated_labels"] = list(activated_labels)
            if navigation_progress in {"searched", "opened_result"}:
                # The click already happened. Neither loading nor absent AX
                # labels can authorize another search or launch to verify it.
                allowed -= {"search", "open"}
                if navigation_progress == "opened_result" and any(
                    item["role"] == "AXSearchResult" for item in work.desktop.controls
                ):
                    allowed &= {"wait", "ask", "fail"}
                state["available_ops"] = sorted(allowed)
            navigation_progress = ""
        if "revise" in allowed:
            state["revisable"] = revision_for(work, frame)
        if answered:
            state["pending_question"] = answered
        if (
            not step
            and intent in {"navigate", "resolve_launch"}
            and (
                "open" in allowed
                or "search" in allowed
                and work.objective in {"new_search", "current_search"}
            )
        ):
            # The launch step is independent of the foreground document. Do
            # not upload its pixels or controls for an unrelated voice request.
            allowed &= {"search", "open", "ask", "done"}
            if intent == "resolve_launch":
                allowed = {"open", "ask"}
            state = {
                k: state[k]
                for k in (
                    "source",
                    "current_request",
                    "navigation_scope",
                    "window_bound",
                    "applications",
                    "application_labels",
                    "continuous",
                    "preferences",
                    "pending_question",
                    "last_requested_destination",
                    "task_goal",
                    "amendments",
                    "active_service",
                )
                if k in state
            }
            if intent == "navigate":
                state.update(work.state.search_context(frame))
            state.update(available_ops=sorted(allowed), navigation_only=True)
            if intent == "resolve_launch":
                state["resolve_launch"] = True
                state["applications"] = sorted(work.settings.launch_options(text))
            image = ""
        if (
            not initial
            and not guide
            and work.settings.tab_control
            and frame
            and frame.foreground
            and frame.app == "com.google.Chrome"
            and "press" in allowed
            and state.get("navigation_progress") == "searched"
            and not work.desktop.controls
            and getattr(work.desktop, "viewport", {}).get("below")
        ):
            await stream.aclose()
            initial = await reveal_target(work, text, search=True)
            if not frame.same_view(work.desktop.frame):
                frame = work.desktop.frame
                image = frame.image
                state = snapshot(work, text, source, frame, allowed)
                state["navigation_progress"] = "searched"
        quick = initial if initial and isinstance(initial.alternatives[0], (Fill, Insert)) else None
        if table and not step:
            if not initial:
                work.desktop.metric("table_fallback", 1)
            elif not table.current(work.desktop):
                raise ExecutionBlocked("The workspace changed before review.")
        if (
            not table
            and not initial
            and not step
            and intent == "command"
            and allowed.intersection({"fill", "insert"})
        ):
            quick = await direct_edit(work, state)
            work.ui.check_current()
        if stream.lookup:
            state["application_lookup"] = True
            allowed -= {"search", "open"}
            state["available_ops"] = sorted(allowed)
        if stream.reply:
            state["readback_required"] = True
        try:
            queued = await stream.resume(state, frame)
        except InvalidPlan:
            # Only an acknowledged prefix with an observed landing can enter
            # resume. Retire the tail, never reinterpret it as another first action.
            if (
                corrected_format
                or corrections >= 3
                or step + 1 >= work.max_steps
                or not frame
                or not frame.foreground
                or not frame.image
                or not state.get("navigation_progress")
            ):
                work.desktop.metric("correction_skipped_evidence", 1)
                raise
            await stream.aclose()
            corrections += 1
            corrected_format = repair_next = reinspected = True
            navigation_progress = state["navigation_progress"]
            work.desktop.metric("correction_refresh", 1)
            continue
        except NeedsEvidence:
            # The prefix is already in history. Do not issue its input twice.
            if reinspected or step + 1 >= work.max_steps:
                raise
            navigation_progress = state.get("navigation_progress", "")
            reinspected = True
            continue
        continuation = None
        phase = state.get("navigation_progress")
        if not queued and not stream.reply and phase and not state.get("reinspected"):
            try:
                continuation = await landing_button(work, state, goal)
            except MissingTarget:
                # The choice had no effect. A disappearing control is a reason
                # to inspect the latest image with Terra, not a user ambiguity.
                work.ui.check_current()
                if not frame or not frame.same_surface(work.desktop.frame) or step + 1 >= work.max_steps:
                    raise
                navigation_progress = phase
                reinspected = True
                work.desktop.metric("evidence_refreshed", 1)
                continue
        if continuation == "stop":
            work.state.memory = ""
            return
        if (
            not continuation
            and not queued
            and not stream.reply
            and goal.surface
            and phase not in {"opened_result", "focused_input"}
            and not selected
            and await goal.complete(work, state, frame)
        ):
            work.state.memory = ""
            return
        link = None
        if not queued and frame and not guide and state.get("navigation_progress") == "searched":
            link = await visual_result(work, state, frame)
            work.ui.check_current()
            if link:
                work.desktop.metric("search_visual_link", 1)
        plan = (
            Plan(alternatives=[selected.then])
            if selected
            else initial or quick or queued or continuation or link
        )
        if plan and plan._goal:
            goal.scope = goal.scope or plan._goal
        refreshed_editor = None
        if not plan:
            mode = "guide" if guide else "mac"
            if not repair_next:
                try:
                    plan = await stream.start(state, image, mode)
                except InvalidPlan:
                    work.ui.check_current()
                    if (
                        corrected_format
                        or corrections >= 3
                        or proactive
                        or (not guide and not state.get("continuous"))
                    ):
                        work.desktop.metric("correction_skipped_limit", 1)
                        raise
                    if not (
                        image
                        or guide
                        or state.get("navigation_only")
                        or state.get("desktop_target")
                        or state.get("empty_desktop")
                    ):
                        work.desktop.metric("correction_skipped_evidence", 1)
                        raise
                    current = work.desktop.frame
                    if (not frame and (not guide or current is not None)) or (
                        frame
                        and (
                            not frame.same_surface(current)
                            or current.surface_seq > frame.seq
                            or time.monotonic() - frame.received >= 6
                            or (
                                frame.document
                                and current.document
                                and frame.document != current.document
                            )
                        )
                    ):
                        work.desktop.metric("correction_skipped_binding", 1)
                        raise
                    await stream.aclose()
                    corrected_format = True
                    corrections += 1
                    if image and frame and not frame.same_view(current):
                        if step + 1 >= work.max_steps or preflight or selected or table and initial:
                            work.desktop.metric("correction_skipped_evidence", 1)
                            raise
                        # Reconstruct the next proposal from the latest observation, including
                        # its own controls. No authority from the rejected proposal survives.
                        work.desktop.metric("correction_refresh", 1)
                        navigation_progress = state.get("navigation_progress", "")
                        repair_next = True
                        reinspected = True
                        continue
                    repair_next = True
            if repair_next:
                repair_next = False
                work.desktop.metric("plan_correction", 1)
                async with asyncio.timeout(4):
                    plan = await work.models.reason(
                        state | {"correct_plan_format": True}, image, mode=mode, effort="none"
                    )
                work.ui.check_current()
                current = work.desktop.frame
                # A blinking caret can change during correction itself. Only a
                # return to the exact reviewed view may enter ordinary review.
                if (
                    frame
                    and image
                    and frame.foreground
                    and not frame.desktop
                    and len(plan.alternatives) == 1
                    and plan.alternatives[0].op == "type"
                    and frame.same_surface(current)
                    and not frame.same_view(current)
                    and frame.surface_seq == current.surface_seq
                ):
                    try:
                        async with asyncio.timeout(0.65):
                            while not frame.same_view(current):
                                current = await work.desktop.next_frame(current.seq, frame.window)
                                work.ui.check_current()
                                if (
                                    not frame.same_surface(current)
                                    or current.surface_seq != frame.surface_seq
                                    or (current.document and current.document != frame.document)
                                ):
                                    raise ExecutionBlocked("Text target changed during correction.")
                            if frame.bindings or frame.document:
                                await work.desktop.visible_controls(budget=0.12)
                                work.ui.check_current()
                            current = work.desktop.frame
                            if (
                                not frame.same_view(current)
                                or current.surface_seq != frame.surface_seq
                                or current.document != frame.document
                                or current.bindings != frame.bindings
                            ):
                                raise ExecutionBlocked("Text evidence changed during correction.")
                            work.desktop.metric("correction_view_restored", 1)
                    except TimeoutError:
                        work.desktop.metric("correction_stale", 1)
                        raise Rejected("The text view changed before correction.") from None
                if (not frame and current is not None) or (
                    frame
                    and (
                        not frame.same_surface(current)
                        or current.surface_seq > frame.seq
                        or (
                            image
                            and not frame.same_view(current)
                            and not (
                                frame.same_browser_document(current)
                                and frame.bindings
                                and frame.bindings == current.bindings
                                and len(plan.alternatives) == 1
                                and isinstance(plan.alternatives[0], Press)
                            )
                        )
                    )
                ):
                    work.desktop.metric("correction_stale", 1)
                    raise Rejected("The view changed before the corrected step was ready.") from None
            if (
                not expired_plan
                and frame
                and image
                and not guide
                and not proactive
                and not goal.approval
                and not selected
                and not preflight
                and state.get("continuous")
                and step + 1 < work.max_steps
                and time.monotonic() - frame.received >= 12
                and frame.same_surface(work.desktop.frame)
                and work.desktop.frame.surface_seq <= frame.seq < work.desktop.frame.seq
                and plan.alternatives[0].op
                in {"press", "click", "scroll", "fill", "insert", "key", "type"}
            ):
                # Discard the whole expired response before any review. No
                # authority or coordinates survive into the new observation.
                await stream.aclose()
                expired_plan = True
                work.desktop.metric("expired_plan_reobserve", 1)
                navigation_progress = state.get("navigation_progress", "")
                reinspected = True
                continue
            # Planning can span several paints. Retain only a scoped verb or
            # literal, never a vote or a point, and review the current view once.
            work.ui.check_current()
            if not step and not guide and not reinspected and frame and image:
                refreshed_editor = await editor_review_frame(work, state, frame, plan)
                if refreshed_editor:
                    frame, image = refreshed_editor, refreshed_editor.image
                    state = state | {"controls": work.desktop.controls}
                    plan = Plan(alternatives=plan.alternatives, more=plan.more)
                    work.desktop.metric("editor_plan_refreshed", 1)
        work.ui.check_current()
        if frame and not frame.same_surface(work.desktop.frame) and await recover(frame):
            navigation_progress = state.get("navigation_progress", "")
            continue
        if state.get("resolve_launch") and (
            len(plan.alternatives) != 1
            or plan.alternatives[0].op not in allowed
            or plan.more
            or (isinstance(plan.alternatives[0], Open) and plan.alternatives[0].target == "photobooth")
        ):
            raise Rejected("Please specify the app or view to open.")
        if state.get("navigation_only") and plan.alternatives[0].op == "done":
            continue
        if proactive and (not frame or not frame.same_view(work.desktop.frame)):
            return
        if (
            not step
            and not guide
            and not reinspected
            and frame
            and step + 1 < work.max_steps
            and fields_arrived(work, state, plan, frame)
        ):
            # No proposal has been reviewed, announced or dispatched. Plan from
            # the new evidence once, without carrying the old point forward.
            reinspected = True
            work.desktop.metric("evidence_refreshed", 1)
            continue
        if stream.reply:
            state["readback_required"] = True
            if plan.alternatives[0].op == "done" and not plan.say.strip():
                raise ExecutionBlocked("The requested answer could not be verified.")
        if (
            observed_input
            and not goal.surface
            and observed_input.same_view(frame)
            and plan._reasoned
            and not plan.say
            and not plan.more
            and len(plan.alternatives) == 1
            and plan.alternatives[0].op == "done"
            and not guide
            and not proactive
            and state.get("continuous")
            and image
            and frame.same_view(work.desktop.frame)
        ):
            # The planner has inspected a fresh post-input image. A silent
            # terminal step has no speech, authority or further action to vet.
            work.state.memory = plan.memory
            work.desktop.metric("silent_finish", 1)
            return
        observed_input = None
        reviewed_table = table if initial is plan else None
        preselected = initial is plan and plan._routine is plan.alternatives[0]
        initial = None
        if (
            not goal.scope
            and not guide
            and source in {"typed", "speech"}
            and not state.get("background")
            and not phase
        ):
            state["assess_goal"] = True
        try:
            if preselected:
                action = plan.alternatives[0]
            else:
                action = await stream.review(
                    plan, state | {"literal_edit": True} if quick is plan else state, image
                )
        except InvalidPlan as error:
            # The prefix passed review, but the rest of its stream failed
            # before we could issue anything. Reconstruct one proposal from a
            # fresh snapshot and review it independently. Never repair a veto.
            work.ui.check_current()
            current = work.desktop.frame
            if (
                not stream.failed_before_input(plan, error)
                or corrected_format
                or corrections >= 3
                or proactive
                or step + 1 >= work.max_steps
                or not frame
                or not frame.foreground
                or not frame.image
                or not frame.same_view(current)
                or current.surface_seq > frame.seq
                or frame.document != current.document
                or time.monotonic() - frame.received >= 6
                or preflight
                or selected
                or table
            ):
                raise
            await stream.aclose()
            corrections += 1
            corrected_format = repair_next = reinspected = True
            navigation_progress = state.get("navigation_progress", "")
            work.desktop.metric("correction_refresh", 1)
            continue
        except DiscoverTarget:
            # A question can withdraw itself, never supply an action or approval.
            # Obtain a fresh typed plan, then review it independently. The host
            # owns lookup and can still reject ambiguity without opening anything.
            work.ui.check_current()
            if (
                step
                or not frame
                or not frame.same_surface(work.desktop.frame)
                or "open_folder" not in allowed
            ):
                raise
            state = state | {"available_ops": ["open_folder", "fail"], "lookup_before_asking": True}
            plan = await work.models.reason(state, "", mode="mac", effort=work.settings.effort)
            work.ui.check_current()
            if not isinstance(plan.alternatives[0], OpenFolder):
                raise MissingTarget("Which desktop directory should I open?") from None
            action = await work.models.select(plan, state, "")
        except NeedsEvidence:
            # This branch is exclusively pre-dispatch. Never repeat an input
            # or reuse a selection, authorization or reply from the old view.
            work.ui.check_current()
            if not frame or reinspected or step + 1 >= work.max_steps:
                raise
            current = work.desktop.frame
            if not frame.same_surface(current) or frame.same_view(current):
                raise
            reinspected = True
            navigation_progress = state.get("navigation_progress", "")
            work.desktop.metric("evidence_refreshed", 1)
            continue
        except UnclearGoal:
            work.desktop.metric("goal_scope_missing", 1)
            raise
        except MissingTarget:
            work.desktop.metric("goal_target_missing", 1)
            raise
        except PolicyDenied:
            work.desktop.metric("goal_denied", 1)
            raise
        except UnverifiedPointer:
            # No annotation has been shown. On a how-to turn the explanation
            # can survive a missed pointer, never an explicit safety refusal.
            if not guide or source not in {"speech", "typed"} or not asks_for_instructions(text):
                raise
            work.ui.check_current()
            allowed = {"ask", "done"}
            state = {
                k: state[k]
                for k in ("source", "app", "current_request", "pending_question")
                if k in state
            }
            state.update(available_ops=sorted(allowed), explanation_only=True)
            plan = await work.models.reason(state, image, mode="guide", effort=work.settings.effort)
            work.ui.check_current()
            if (
                plan.more
                or not plan.say
                or len(plan.alternatives) != 1
                or plan.alternatives[0].op not in allowed
            ):
                raise Rejected("Please clarify the control you want help with.") from None
            action = await work.models.select(plan, state, image)
        except UnclearEdit:
            if quick is not plan:
                raise
            work.ui.check_current()
            work.desktop.metric("direct_edit_fallback", 1)
            reviewed_table = None
            plan = await work.models.reason(state, image, mode="mac", effort=work.settings.effort)
            work.ui.check_current()
            action = await work.models.select(plan, state, image)
        except Uncertain:
            if "ask" not in allowed or any(a.op == "ask" for a in plan.alternatives):
                raise
            # The rejected proposal is never retried. Only a question can
            # leave this branch, even if a provider returns a different verb.
            work.ui.check_current()
            await clarify(work, text, source, "uncertain_step")
            return
        work.ui.check_current()
        if proactive and (not frame or not frame.same_view(work.desktop.frame)):
            return
        stage = state.get("navigation_progress")
        if (
            frame
            and not frame.same_surface(work.desktop.frame)
            and not plan._approval
            and await recover(frame)
        ):
            navigation_progress = stage or ""
            continue
        goal.check_replay(action)
        scope = state.get("shortcut_scope")
        if frame and editor_command(scope, action):
            if (
                not step
                and not reinspected
                and work.max_steps > 1
                and not guide
                and work.visual_decisions
                and frame.foreground
                and work.settings.continuous
                and not plan.say
                and plan._routine is action
                and not plan._approval
                and (goal.scope or plan._goal) in {"gesture", "outcome"}
                and frame.same_surface(work.desktop.frame)
                and not frame.same_view(work.desktop.frame)
                and time.monotonic() - frame.received < 12
            ):
                # No proposal has crossed the adapter. Retain only the requested
                # tool, recheck the workspace and require a new visual decision.
                await work.desktop.visible_controls(budget=0.35)
                work.ui.check_current()
                if (
                    work.desktop.frame
                    and work.desktop.frame.continues(frame)
                    and same_editor(work.desktop, state, action)
                ):
                    initial = Plan(alternatives=[action])
                    initial._goal = goal.scope or plan._goal
                    table = None
                    reinspected = True
                    work.desktop.metric("workspace_refreshed", 1)
                    continue
            if work.desktop.shortcut_scope != scope or not frame.same_view(work.desktop.frame):
                raise ExecutionBlocked("The active editor changed before dispatch.")
        if refreshed_editor and isinstance(action, (Key, SelectText)):
            current = work.desktop.frame
            if (
                not refreshed_editor.same_surface(current)
                or current.surface_seq > refreshed_editor.seq
                or time.monotonic() - refreshed_editor.received >= 12
                or not same_editor(work.desktop, state, action)
            ):
                raise ExecutionBlocked("The refreshed editor changed during review.")
        if frame and isinstance(action, Press) and not work.desktop.controls:
            await work.desktop.visible_controls(budget=0.6)
            work.ui.check_current()
        if (
            frame
            and isinstance(action, Press)
            and plan._routine is action
            and goal.scope != "outcome"
            and plan._goal != "outcome"
            and not plan.say
            and not guide
        ):
            frame = await current_press(work, frame, action, state)
        if (
            frame
            and stage in {"searched", "launched", "opened_result", "activated_button"}
            and isinstance(action, (Click, Press))
            and (
                not frame.same_view(work.desktop.frame)
                or (
                    isinstance(action, Press)
                    and not any(c["id"] == action.id for c in work.desktop.controls)
                )
            )
            and stage not in refreshed
            and step + 1 < work.max_steps
        ):
            # Nothing was posted. Re-ground AND re-review once on the new
            # pixels. Do not carry a point, authorization or reply forward.
            if not frame.same_surface(work.desktop.frame):
                raise ExecutionBlocked("The navigation window changed.")
            goal.restrict(plan._approval)
            refreshed.add(stage)
            navigation_progress = stage
            work.desktop.metric("navigation_refreshed", 1)
            continue
        if (
            work.settings.tab_control
            and stage == "opened_result"
            and action.op in {"click", "press"}
            and not stream.reply
            and (
                not stream.has_next(plan)
                or isinstance(action, Press)
                and any(
                    c["id"] == action.id and c["role"] == "AXButton" for c in state.get("controls", ())
                )
            )
            and not stream.lookup
            and goal.scope in {None, "sequence"}
            and plan._goal != "gesture"
            and not goal.attempted
        ):
            # Once a route has landed, verify the requested in-page result as its
            # own goal. An earlier navigation cannot prove a later button effect.
            goal.scope = "outcome"
        if action.op == "keys" and plan._goal == "outcome":
            # Even inside a longer stream, the final edit now needs proof.
            goal.scope = "outcome"
        goal.review(plan, action, frame, work.desktop)
        if isinstance(action, Search):
            if plan._search_goal == "lookup":
                stream.lookup = True
                stream.reply = True
                work.desktop.metric("lookup_pending", 1)
            elif plan._search_goal == "answer":
                stream.reply = True
            elif plan._search_goal in {"destination", "stop"}:
                stream.reply = False
        if (
            (stream.has_next(plan) or stream.reply)
            and (
                action.op in {"press", "scroll", "click"}
                or (stream.lookup and action.op in {"fill", "type", "insert", "key"})
            )
            and plan._routine is action
            and not plan._approval
            and goal.scope != "gesture"
        ):
            plan.more = True
        if (
            stream.reply
            and action.op == "done"
            and (
                not frame
                or not image
                or not frame.same_view(work.desktop.frame)
                or work.desktop.frame.surface_seq > frame.seq
            )
        ):
            raise ExecutionBlocked("The view changed during readback.")
        if link and plan is link and not frame.same_view(work.desktop.frame):
            raise ExecutionBlocked("The search result moved before review finished.")
        if isinstance(action, (SelectText, StyleText)):
            # Dispatch can await a blinking caret, but only the identical reviewed
            # pixels on this uninterrupted surface may reach the native gate.
            if not frame or not frame.same_surface(work.desktop.frame):
                raise ExecutionBlocked("The editor changed before review completed.")
            if isinstance(action, SelectText):
                if action.text not in text or (action.then and step + 1 >= work.max_steps):
                    raise ExecutionBlocked("Exact text requires a verifiable request.")
                plan.more = action.then is not None
            elif not selected or selected.then != action:
                raise ExecutionBlocked("The exact selection is no longer available.")
        if action.op in allowed and isinstance(action, (Fill, Insert, Revise)):
            await work.desktop.visible_controls()
            work.ui.check_current()
            if (
                frame
                and not frame.same_surface(work.desktop.frame)
                and not plan._approval
                and await recover(frame)
            ):
                navigation_progress = stage or ""
                continue
        if reviewed_table and not reviewed_table.current(work.desktop):
            if (
                isinstance(action, SelectText)
                and not step
                and not reinspected
                and not plan.say
                and not plan._approval
                and plan._routine is action
                and work.max_steps >= (3 if action.then else 2)
                and not frame.same_view(work.desktop.frame)
            ):
                # A caret repaint during the first review must never carry
                # forward that vote. Review the same literal and operation
                # again only if the original editor can still be identified.
                refreshed_table = await reviewed_table.for_review(work.desktop)
                work.ui.check_current()
                if refreshed_table:
                    table = refreshed_table
                    initial = Plan(alternatives=[action])
                    reinspected = True
                    continue
            work.desktop.metric("table_stale", 1)
            raise ExecutionBlocked("The workspace changed during review.")
        if preflight:
            original, gesture = preflight
            if (
                not original.same_surface(work.desktop.frame)
                or time.monotonic() - original.received >= 12
            ):
                raise ExecutionBlocked("Text target verification expired.")
            if action.op not in {"ask", "fail"} and not (
                isinstance(gesture, Click)
                and isinstance(action, Click)
                and action.button == gesture.button
                or isinstance(gesture, Key)
                and action == gesture
            ):
                raise ExecutionBlocked("The requested gesture could not be verified.")
        recovery.check()
        verify(action, allowed, work, frame)
        if frame and not frame.foreground and isinstance(action, Press) and plan._routine is not action:
            raise ExecutionBlocked("This control requires a foreground window.")
        if quick is plan and isinstance(action, (Fill, Insert, Revise)):
            work.desktop.metric("direct_edit_dispatch", 1)
        if action.op == "ask":
            guard_question(work, plan.say)
            work.desktop.metric("clarify_planner", 1)
        elif action.op == "fail":
            work.desktop.metric("planner_failed", 1)
        if isinstance(action, Captions):
            progress.check("", action.model_dump(exclude_none=True))
        if plan.say:
            surface = work.state.captions
            if isinstance(action, Captions):
                surface = surface.change(action, plan.say)
            silent = surface.text_only or (isinstance(action, Overlay) and action.silent)
            work.ui.reply(plan.say, spoken=work.settings.voice and not proactive and not silent)
        # The approved text and the caption are published in the same event-loop
        # turn. TTS may lag on a batch API. Never make the display wait for it.
        if isinstance(action, Captions):
            apply_change(work, action, plan.say)
        elif plan.say and work.state.captions.enabled and not proactive:
            marks = work.state.caption_reply(plan.say)
            if not isinstance(action, Overlay):
                work.ui.emit("overlay", marks=marks)
        if not proactive:
            work.state.memory = plan.memory
            if action.op == "ask":
                work.state.ask(text, plan.say, answered)
                work.ui.emit("question")
            else:
                work.state.close_question()
        consecutive_waits = consecutive_waits + 1 if isinstance(action, Wait) else 0
        match action:
            case Finish():
                if action.op == "done" and stream.reply and plan.say and image:
                    work.state.remember_reading(frame, text, plan.say)
                    work.desktop.metric("view_answered", 1)
                return
            case Captions():
                if plan.more:
                    continue
                return
            case Overlay():
                work.ui.overlay(action)
                if guide:
                    return
            case Wait():
                if view is not None and consecutive_waits >= 3:
                    work.desktop.metric("navigation_stalled", 1)
                    raise ExecutionBlocked("Navigation did not progress. No further input was sent.")
                waited_view = view
                if goal.surface:
                    work.desktop.metric("goal_wait", 1)
                if stage in {"searched", "launched", "opened_result", "activated_button"}:
                    navigation_progress = stage
                if action.until is None:
                    await asyncio.sleep(action.ms / 1000)
                elif not frame or not frame.foreground or guide or proactive:
                    raise Rejected("A conditional wait needs a shared foreground window.")
                else:
                    started = time.monotonic()
                    ready = await work.desktop.wait_until(frame, action.until, action.ms)
                    work.ui.check_current()
                    wait_result = "observed" if ready else "timeout"
                    work.desktop.metric("condition_" + wait_result, 1)
                    work.desktop.metric("condition_wait_ms", (time.monotonic() - started) * 1000)
            case Play() | Track():
                if (
                    isinstance(action, Play)
                    and not action.autonomous
                    and plan._routine is action
                    and frame
                ):
                    frame = await current_board(work, frame, anchors(state.get("controls", [])))
                await delegate(
                    work,
                    action,
                    frame,
                    routine=work.settings.continuous and plan._routine is action,
                    request=text if source in {"speech", "typed"} else "",
                )
                return
            case Scan():
                await scan(
                    work, action, frame, routine=work.settings.continuous and plan._routine is action
                )
                continue
            case Round():
                await score_round(work, action, frame)
                return
            case _:
                goal.restrict(plan._approval)
                approval = goal.approval
                routine = work.settings.continuous and plan._routine is action and not approval
                if isinstance(action, CloseWindow) and (
                    not routine or step or not work.settings.window_close
                ):
                    raise Rejected("Closing requires a reviewed foreground request.")
                if isinstance(action, (CreateFolder, OpenFolder, MoveFolder)) and (
                    not routine
                    or not frame
                    or not (frame.desktop or work.desktop_target)
                    or (
                        step
                        and not (
                            enter_created
                            and isinstance(action, OpenFolder)
                            and action.selection == "last_created"
                        )
                    )
                    or not work.settings.desktop_folders
                    or not frame.foreground
                    or action.name not in text
                    or isinstance(action, MoveFolder)
                    and (not work.settings.folder_transfer or action.destination not in text)
                ):
                    raise Rejected("A desktop folder requires a verified current request.")
                if goal.scope == "outcome" and not routine:
                    work.desktop.metric("goal_review", 1)
                if isinstance(action, CanvasText):
                    if not routine or label_posted:
                        raise Rejected("Unverified drawing label.")
                    label_posted = True
                check_remaining = (
                    routine
                    and isinstance(action, Open)
                    and not step
                    and not state.get("resolve_launch")
                    and not plan.more
                )
                if isinstance(action, Open) and action.target in PARENT_SERVICE:
                    if not routine or not frame:
                        raise ExecutionBlocked("Please open the requested page first.")
                    if action.target in opened_views:
                        raise ExecutionBlocked(
                            "Please check the existing editor before opening another."
                        )
                    await open_editor(work, text, action, frame)
                    opened_views.add(action.target)
                    if check_remaining:
                        plan.more = await needs_follow_up(work, text, action)
                    if plan.more:
                        navigation_progress = "opened_editor"
                        continue
                    return
                data = action.model_dump()
                if isinstance(action, Search) and work.bound_target:
                    if not routine or not can_search_window(work, frame):
                        raise ExecutionBlocked("A reviewed foreground browser search is required.")
                    data["op"] = (
                        "search_current" if work.objective == "current_search" else "search_window"
                    )
                stream.check(plan)
                # A prior visual relation is evidence for at most one subsequent
                # effect. Even an uncertain receipt consumes it.
                goal.previous_change = work.state.last_change
                work.state.last_change = None
                if isinstance(action, CreateFolder):
                    # The native gate invalidates the old creation before mkdir.
                    work.state.creation = None
                proposed = replace(progress)
                proposed.check(frame.image if frame else "", data)
                work.state.insertion = None
                try:
                    try:
                        stream.dispatching(plan)
                        if approval:
                            info = await work.desktop.dispatch(data, frame, approval=approval)
                        elif routine:
                            info = await work.desktop.dispatch(data, frame, routine=True)
                        else:
                            info = await work.desktop.dispatch(data, frame)
                    except ViewNotPosted as refused:
                        work.ui.check_current()
                        if isinstance(refused, InputRefused):
                            if (
                                routine
                                and not reinspected
                                and step + 1 < work.max_steps
                                and refused.reason
                                in {"foreground", "background", "repaint", "held", "obscured"}
                                and action.op
                                in {
                                    "hover",
                                    "click",
                                    "press",
                                    "scroll",
                                    "drag",
                                    "key",
                                    "type",
                                    "fill",
                                    "insert",
                                }
                                and await recover(frame, refused.reason)
                            ):
                                navigation_progress = stage or ""
                                continue
                            raise
                        if (
                            isinstance(action, Click)
                            and action.button == "double"
                            or (
                                action.op == "key"
                                and data.get("key") in {"b", "i", "u"}
                                and data.get("modifiers") == ["cmd"]
                            )
                        ):
                            if not frame or reinspected or plan.say or step + 1 >= work.max_steps:
                                raise
                            # Only an explicit native preflight refusal can enter here.
                            if (
                                not frame.same_surface(work.desktop.frame)
                                or time.monotonic() - frame.received >= 12
                            ):
                                raise
                            preflight = (frame, action)
                            reinspected = True
                            work.desktop.metric("evidence_refreshed", 1)
                            await work.desktop.visible_controls(budget=0.35)
                            continue
                        if (
                            not routine
                            or not frame
                            or plan.say
                            or step + 1 >= work.max_steps
                            or not isinstance(action, (Fill, Insert))
                        ):
                            raise
                        if isinstance(refused, FieldNotPosted) and isinstance(action, Fill):
                            if plan.more or step + 2 >= work.max_steps:
                                raise
                            await focus_empty_field(work, state, action, frame)
                            return
                        frame = await refresh_named_entry(work, state, action, frame, more=plan.more)
                        info = await work.desktop.dispatch(data, frame, routine=True)
                except UnconfirmedInsertion as pending:
                    # The writer has already posted all input. This branch is
                    # terminal, even if the proposed plan had additional steps.
                    if not routine or not isinstance(action, Insert) or not frame:
                        raise
                    record = {"action": data, "receipt": "Text attempted. Do not repeat."}
                    work.state.history.append(record)
                    if not plan.more and await verify_named_insertion(
                        work, state, action, frame, pending
                    ):
                        record["receipt"] = "Inserted text verified on screen. Nothing submitted."
                        work.desktop.metric("field_visible_match", 1)
                        work.ui.emit("status", message="Text verified on screen")
                        return
                    work.desktop.metric("field_unconfirmed", 1)
                    raise UnverifiedReaction(str(pending)) from None
                except UnverifiedReaction:
                    work.state.history.append({"action": data, "unconfirmed_operation": True})
                    raise
                progress = proposed
                if recovery.deadline is not None:
                    work.desktop.metric("recovery_dispatched", 1)
                    recovery = InputRecovery()
                preflight = None
                stream.received(plan)
                if action.op == "keys" and plan._goal == "outcome" and stream.has_next(plan):
                    await stream.aclose()
                    work.desktop.metric("stream_discard", 1)
                repair_next = corrected_format = False
                remember_insertion(work, frame, action, info)
                record = {"action": data, "receipt": info or "dispatched, verify on screen"}
                was_result = isinstance(action, Press) and any(
                    (c["role"] == "AXSearchResult" or stage == "searched" and c["role"] == "AXLink")
                    and c["id"] == action.id
                    for c in state.get("controls", ())
                )
                if isinstance(action, Press):
                    activated = next(
                        (c for c in state.get("controls", ()) if c["id"] == action.id), None
                    )
                    if activated:
                        record["activated_control"] = {
                            "role": activated["role"],
                            "label": activated["label"],
                        }
                if was_result or (stage == "searched" and isinstance(action, (Click, Press))):
                    record["stage"] = "opening a search result"
                work.state.history.append(record)
                work.state.remember_step(frame, text, action.op)
                if isinstance(action, CloseWindow):
                    if info != "Verified window closed.":
                        raise UnverifiedReaction("Check whether the window closed.")
                    work.state.task_window = None
                    work.state.destination = ""
                    work.desktop.metric("window_close_verified", 1)
                    work.ui.emit("status", message="Window closed and verified")
                    return
                if isinstance(action, MoveFolder):
                    work.state.creation = None
                    if info != "Verified desktop folder move.":
                        raise UnverifiedReaction("Check the destination directory before continuing.")
                    work.desktop.metric("folder_move_verified", 1)
                    work.ui.emit("status", message="Desktop folder move verified")
                    return
                if isinstance(action, OpenFolder):
                    if info != "Verified Finder desktop directory.":
                        raise UnverifiedReaction("Check the Finder directory before continuing.")
                    work.desktop.metric("folder_open_verified", 1)
                    work.ui.emit("status", message="Finder directory verified")
                    return
                if isinstance(action, CreateFolder):
                    if info != "Verified new desktop folder.":
                        raise UnverifiedReaction("Check the Desktop before continuing.")
                    work.state.creation = action.name
                    work.desktop.metric("folder_verified", 1)
                    work.ui.emit("status", message="Desktop folder created and verified")
                    if plan._enter_created:
                        enter_created = True
                        stream.advance(plan, frame, frame)
                        continue
                    return
                if isinstance(action, SelectText):
                    if info != "Exact selection verified.":
                        raise UnverifiedReaction("Could not verify the exact selection.")
                    if not action.then:
                        return
                    selected = action
                    after = await work.desktop.settle(frame, require_change=False)
                    work.ui.check_current()
                    if not frame.same_surface(after):
                        raise ExecutionBlocked("The editor changed.")
                    selected_view = SelectionView(after, range_editor(state.get("controls", ())))
                    continue
                if isinstance(action, StyleText):
                    if info not in {"Style verified.", "Style already set."}:
                        raise UnverifiedReaction("Check the formatting before continuing.")
                    work.desktop.metric("goal_done", 1)
                    return
                if action.op in {"send", "send_visible"}:
                    return
                goal.issued(action, work.desktop, state.get("controls", []))
                if isinstance(action, (Open, Search)):
                    if work.bound_target and (
                        info != "Verified search page in the requested window."
                        or not work.desktop.timed_input
                    ):
                        raise UnverifiedReaction("The requested search page could not be verified.")
                    work.state.destination = ""
                    if check_remaining:
                        plan.more = await needs_follow_up(work, text, action)
                    if plan.more or work.desktop.timed_input:
                        current = await landing_frame(
                            work, action, frame, work.settings.pace if plan.more else 0
                        )
                        if not frame or not frame.same_surface(current):
                            work.state.remember_step(current, text, action.op)
                        if plan.more and isinstance(action, Search):
                            if stream.has_next(plan) and (
                                plan._search_goal != "destination" or stream.single_link
                            ):
                                stream.advance(plan, frame, current, landing=not work.bound_target)
                                followed = False
                            else:
                                followed = await open_result(
                                    work, text, source, action, current, answer_required=stream.reply
                                )
                            if followed == "verified":
                                work.state.memory = ""
                                return
                            navigation_progress = "opened_result" if followed else "searched"
                    if isinstance(action, Open):
                        work.state.destination = action.target
                        if plan.more:
                            navigation_progress = "launched"
                elif plan is link or (was_result and plan.more):
                    landed = await work.desktop.settle(frame, response_budget=8)
                    current = await result_page(
                        work, landed, origin=state.get("controls", []), request=text
                    )
                    work.ui.check_current()
                    goal.observed(frame, current)
                    stream.advance(plan, frame, current)
                    work.state.task_window = current.target
                    navigation_progress = "opened_result"
                elif plan.more:
                    if action.op in {"compose", "clock", "video", "fill", "insert", "canvas_text"}:
                        # These adapters have their own readbacks, not a native input timestamp.
                        after = work.desktop.frame
                        await asyncio.sleep(work.settings.pace)
                        await work.desktop.next_frame(after.seq, frame.window)
                        continue
                    focused = (
                        isinstance(action, Click)
                        and getattr(work.desktop, "focused_input", False) is True
                    )
                    current = await work.desktop.settle(
                        frame, pace=work.settings.pace, quiet=0.12 if goal.scope == "outcome" else 0
                    )
                    work.ui.check_current()
                    goal.observed(frame, current, focused=focused)
                    if not focused:
                        change = await observe_change(frame, current, action.op)
                        work.ui.check_current()
                        work.state.last_change = change
                    if focused and stream.has_next(plan):
                        # Discard any speculative tail on a focus-only receipt.
                        await stream.aclose()
                        work.desktop.metric("stream_replanned", 1)
                    else:
                        stream.advance(plan, frame, current)
                    if goal.surface and isinstance(action, Click) and not state.get("background"):
                        activated_labels.clear()
                        if focused:
                            work.desktop.metric("focus_progress", 1)
                            navigation_progress = "focused_input"
                        elif frame.app == "com.google.Chrome":
                            navigation_progress = "activated_button"
                    if (
                        (routine or goal.surface)
                        and isinstance(action, Press)
                        and not state.get("background")
                    ):
                        for c in state.get("controls", ()):
                            if c["id"] == action.id and c["role"] == "AXButton":
                                if stage != "activated_button":
                                    activated_labels.clear()
                                activated_labels.append(c["label"])
                                navigation_progress = "activated_button"
                                break
                    if (
                        routine
                        and current
                        and frame.same_surface(current)
                        and not frame.same_view(current)
                    ):
                        observed_input = current
                    if (
                        step == 0
                        and isinstance(action, TypeText)
                        and plan._routine is action
                        and frame
                        and await insertion_complete(work, state, action, frame, current)
                    ):
                        work.state.memory = ""
                        work.desktop.metric("silent_finish", 1)
                        return
                elif work.desktop.timed_input and (
                    action.op in {"click", "press", "drag", "scroll", "type", "keys"}
                    or data.get("key") == "enter"
                ):
                    # A visible reaction is useful even on a final click. It cannot prove delivery.
                    current = await work.desktop.settle(frame)
                    change = await observe_change(frame, current, action.op)
                    work.ui.check_current()
                    work.state.last_change = change
        if not plan.more:
            return
    if not proactive:
        work.desktop.metric("turn_step_limit", 1)
        work.ui.emit("status", message="Step limit reached. Inspect before continuing.")
