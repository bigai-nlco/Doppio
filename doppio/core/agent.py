"""One committed turn. Policy providers have no input primitive or desktop capability."""

import asyncio
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..domain.actions import (
    Action,
    CanvasText,
    Captions,
    Click,
    Fill,
    Finish,
    Insert,
    Key,
    Open,
    Overlay,
    Plan,
    Play,
    Press,
    RecallPlan,
    Revise,
    Round,
    Scan,
    Search,
    SelectText,
    StyleText,
    Track,
    TypeText,
    Wait,
    WorkflowPlan,
)
from ..domain.annotations import resolve_overlay
from ..domain.capabilities import EDITOR_KEYS, PARENT_SERVICE, available, editor_command
from ..domain.context import Frame
from ..domain.decisions import (
    ButtonNotPosted,
    FieldNotPosted,
    InputRefused,
    InvalidPlan,
    MissingTarget,
    NeedsEvidence,
    PolicyDenied,
    ProviderUnavailable,
    Rejected,
    Uncertain,
    UnclearEdit,
    UnclearGoal,
    UnclearTextEdit,
    UnconfirmedInsertion,
    UnverifiedPointer,
    UnverifiedReaction,
    ViewNotPosted,
    question,
)
from ..domain.tasks import surface as task_surface
from .attention import attend
from .candidates import OperationTable, range_editor
from .evidence import reviewable
from .intent import control_candidate, edit_mark
from .memory import RECENT_OPERATIONS, RecallContext, budget_history, compact_reply, planning_context
from .scope import asks_for_instructions, may_have_more_steps, names_button
from .shortcuts import DirectChoices
from .workflows.captions import acknowledge_edit, apply_change
from .workflows.checklist import check_plan, may_propose_subgoals, review_checklist, reviewed_remainder
from .workflows.context import Work
from .workflows.delegation import anchors, current_board, delegate, manual_move
from .workflows.direct_edits import direct_edit, exact_edit_receipt, remember_insertion, revision_for
from .workflows.editing import (
    SelectionView,
    editor_review_frame,
    fields_arrived,
    focus_empty_field,
    insertion_complete,
    refresh_named_entry,
    same_editor,
    verify_named_insertion,
    wait_for_reviewed_range,
)
from .workflows.gestures import score_round
from .workflows.navigation import (
    current_press,
    landing_button,
    landing_frame,
    launch_destination,
    launch_only,
    needs_follow_up,
    open_editor,
    open_result,
    recheck_button,
    result_page,
)
from .workflows.observation import Observation
from .workflows.outcomes import TurnGoal
from .workflows.stages import review_phases
from .workflows.task_constraints import check_constraint, verify_transition
from .workflows.video import scan
from .workflows.visual_links import visual_result
from .workflows.windows import InputRecovery, WindowRoute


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


def snapshot(
    work: Work, text: str, source: str, frame: Frame | None, allowed: set[str], *, conversation=False
) -> dict:
    state = {
        "available_ops": sorted(allowed),
        "microphone_listening": work.ui.listening,
        "current_request": text,
        "source": source,
        **planning_context(work.state, conversation=conversation),
        "preferences": [work.instructions, work.settings.instructions],
        "marks": list(work.state.marks.values()),
        "app": frame.app if frame and not frame.desktop else None,
        "assisted_enabled": work.settings.assisted,
        "time": time.strftime("%Y-%m-%d %H:%M:%S %Z"),
    }
    if (
        work.attention
        and frame
        and frame is work.desktop.frame
        and work.attention.current(work.desktop.perception)
    ):
        state["scene_attention"] = work.attention.hint()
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
        raise MissingTarget("The requested control changed.")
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
    try:
        if route:
            intent = await route.bind(work, intent)
            if route.choice not in {"", "ask", "none"} and intent == "command":
                work = replace(work, visibility=route.visibility)
                if not route.frame.same_surface(work.desktop.frame):
                    direct = None
        await _execute(work, text, source, intent, direct)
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
        elif isinstance(problem, UnclearTextEdit):
            verification = "unclear_text_edit"
        elif isinstance(problem, UnclearGoal):
            verification = "unclear_goal"
        elif route and route.choice == "ask":
            work.desktop.metric("window_ambiguous", 1)
            verification = "ambiguous_window"
        if isinstance(problem, UnverifiedReaction):
            verification = "unconfirmed_input"
            if work.state.spans and work.state.spans[-1]["turn"] == work.ui.turn:
                work.state.spans[-1]["unconfirmed_operation"] = True
            if work.state.history:
                work.state.history[-1]["unconfirmed_operation"] = True
        await _ask_about_progress(work, text, source, verification)


async def _ask_about_progress(work: Work, text: str, source: str, verification: str) -> None:
    previous = work.state.clarification
    state = {
        "source": source,
        "current_request": text,
        "available_ops": ["ask"],
        "verification": verification,
    }
    if previous:
        state["pending_question"] = previous
    if verification == "unconfirmed_input" and work.state.history:
        # A click on a search result and a later click in the destination
        # are distinct effects. Never describe the latter as already attempted.
        record = work.state.history[-1]
        if record.get("unconfirmed_operation"):
            state["attempted_step"] = record.get("stage") or record["action"]["op"]
    plan = await work.models.reason(state, "", mode="guide", effort=work.settings.effort)
    work.ui.check_current()
    if len(plan.alternatives) != 1 or plan.alternatives[0].op != "ask":
        raise Rejected("Please check what changed before continuing.")
    question = await work.models.select(plan, state, "")
    work.ui.check_current()
    if question.op != "ask":
        raise Rejected("Please check what changed before continuing.")
    work.state.ask(text, plan.say, previous)
    work.ui.reply(plan.say, spoken=work.settings.voice and not work.state.captions.text_only)
    if work.published:
        work.published(plan.say)
    if work.state.captions.enabled:
        work.ui.emit("overlay", marks=work.state.caption_reply(plan.say))
    work.ui.emit("question")


async def _initialize_field(work: Work, text: str, source: str, direct: DirectChoices) -> None:
    """Open one locally registered editor and bind a single edit to newly exposed fields."""
    desktop = work.desktop
    before = direct.frame
    destination = direct.editor_destination
    parent = PARENT_SERVICE.get(destination)
    if (
        not parent
        or destination not in work.settings.applications
        or not before.same_surface(desktop.frame)
        or desktop.service != parent
        or desktop.editor
        or desktop.modal_active
        or work.state.clarification
    ):
        raise MissingTarget("The original page is no longer ready for a new item.")
    previous = {c["label"].strip().casefold() for c in desktop.controls if c["role"].endswith("Field")}
    desktop.metric("form_init", 1)
    await open_editor(work, text, Open(op="open", target=destination), before, initialize=True)
    work.ui.check_current()
    # The opening receipt cannot supply a target for the next effect.
    await desktop.visible_controls(budget=0.65)
    work.ui.check_current()
    frame = desktop.frame
    if (
        not frame
        or not frame.continues(before)
        or frame.same_view(before)
        or desktop.modal_active
        or desktop.service != parent
        or frame.controls_incomplete
    ):
        raise MissingTarget("Check the newly opened editor.")
    new = [
        c
        for c in desktop.controls
        if c["role"].endswith("Field") and c["label"].strip().casefold() not in previous
    ]
    if not desktop.editor and len(new) < 2:
        raise MissingTarget("The new editor has no verifiable fields.")
    table = OperationTable.build(text, frame, new, None)
    if not table or not table.fields:
        raise MissingTarget("The new editor has no eligible fields.")
    desktop.metric("form_verified", 1)
    questions = {}
    table.include(text, {}, questions)
    votes = await work.models.ask(
        {
            "request": text,
            "elements": table.elements(),
            "completed": "A new blank editor is open. Identify the field named in the request and the value to enter.",
        },
        {k: questions[k] for k in ("table_field", "table_literal")},
    )
    work.ui.check_current()
    action = table.field_edit(votes)
    if not isinstance(action, (Fill, Insert)):
        raise MissingTarget("Which field in the new editor should I use?")
    proposal = DirectChoices(frame, {}, None, action=action, table=table, initialize=True)
    ready = await proposal.for_review(desktop)
    work.ui.check_current()
    if not ready or desktop.service != parent:
        raise MissingTarget("The new field changed before review.")
    await plan_steps(work, text, source, guide=False, initial=Plan(alternatives=[action]), table=ready)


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
        work.state.clarification = None
        work.state.task_window = None
        work.state.destination = ""
        work.state.delegation = ""
        work.state.clear_memory()
        work.ui.emit("release")
        return
    if source != "proactive" and intent != "content":
        work.state.remember(work.ui.turn, source, text, task_id=work.task.id if work.task else None)
    if source in {"speech", "typed"} and intent != "content" and asks_for_instructions(text):
        work.state.delegation = ""
        await plan_steps(work, text, source, guide=True)
        return
    if intent in ("left", "right", "up", "down"):
        await manual_move(work, intent, source)
        if work.task:
            work.task.proof = "gesture"
        return
    if intent == "content":
        if not work.state.memory:
            return
        source = "content"
    elif intent not in {"command", "navigate", "clarify", "launch"}:
        if work.state.caption is not None and not work.state.marks:
            await acknowledge_edit(work, text, source, intent)
            if work.task:
                work.task.proof = "guidance"
            return
        if len(work.state.marks) == 1 and work.state.caption is None:
            work.ui.overlay(edit_mark(intent, next(iter(work.state.marks.values()))))
            if work.task:
                work.task.proof = "guidance"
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
        and (not work.state.clarification or direct.new_edit and isinstance(direct.action, SelectText))
    ):
        if direct.initialize and intent == "command":
            await _initialize_field(work, text, source, direct)
            return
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
            and direct.inspect_buttons
            and work.visual_decisions
            and direct.current(work.desktop)
        ):
            # Current labels are shown only in the live, committed visual review.
            options = [
                Press(op="press", id=c["id"]) for c in work.desktop.controls if c["role"] == "AXButton"
            ]
            candidate = Plan(alternatives=options, more=True)
            candidate._goal = "outcome"
            work.desktop.metric("indexed_buttons", 1)
            await plan_steps(work, text, source, guide=False, initial=candidate, table=direct)
            return
        elif (
            intent == "command"
            and direct.table
            and isinstance(direct.action, (Fill, Insert, Key, SelectText))
        ):
            action = direct.action
            tool = isinstance(action, Key)
            if tool and direct.table.traversal:
                # Move the existing browser scan fence ahead of binding. A
                # repaint can arrive just before the instruction vote returns.
                # Do not acquire a second scan budget in plan_steps.
                if (
                    work.settings.continuous
                    and source in {"typed", "speech"}
                    and direct.frame.app == "com.google.Chrome"
                    and direct.frame.same_surface(work.desktop.frame)
                    and (action.origin or direct.table.pending_focus)
                    and not work.desktop.frame.controls_incomplete
                    and work.desktop.frame.control_revision is None
                    and not work.desktop.controls
                ):
                    await work.desktop.visible_controls()
                    work.ui.check_current()
                if direct.focus_revision is not None:
                    direct.bind_pending_focus(work.desktop, text, direct.focus_revision)
                    action = direct.action
            ready = (
                await direct.for_review(work.desktop)
                if not tool or action.origin or work.visual_decisions
                else None
            )
            work.ui.check_current()
            if ready:
                work.desktop.metric("table_candidate", 1)
                if isinstance(action, SelectText):
                    work.desktop.metric("text_plan_nominated", 1)
                    if direct.new_edit:
                        # Keep uncertain prior receipts. This request was
                        # independently classified as a self-contained edit.
                        work.state.clarification = None
                        work.desktop.metric("fresh_edit", 1)
                candidate = Plan(alternatives=[action])
                # One supported command can still describe a result. Only
                # the independent review can classify it as a gesture.
                if tool and direct.table.traversal:
                    work.desktop.metric("navigation_candidate", 1)
                    candidate._goal = "gesture"
                if tool and (direct.outcome or direct.tool_goal):
                    candidate._goal = "outcome" if direct.outcome else direct.tool_goal
                    if direct.tool_goal:
                        work.desktop.metric("tool_goal_combined", 1)
                await plan_steps(work, text, source, guide=False, initial=candidate, table=ready)
                return
            work.desktop.metric("table_stale", 1)
            if direct.table.traversal and isinstance(action, Key):
                raise MissingTarget("The form changed before navigation.")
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
    if not guide and source in {"typed", "speech"} and await direct_press(work, text, source):
        return
    await plan_steps(
        work,
        text,
        source,
        guide,
        intent=intent,
        table=direct if direct and direct.table else None,
        instruction=direct if intent == "command" else None,
    )


async def _confirm_text(work: Work, frame: Frame, operation: str) -> None:
    task = work.task
    if not task:
        return
    if task.checklist or task.plan:
        # Readback verifies the local edit. The checklist still needs post-input evidence.
        after = await work.desktop.settle(frame, require_change=False)
        work.ui.check_current()
        if not frame.same_surface(after) or after.surface_seq > frame.seq:
            raise MissingTarget("The editor changed during verification.")
    task.confirm_text(operation)
    task.proof = "readback"


async def retained_literal(work: Work, literal: str, frame: Frame) -> bool:
    """An older verbatim target needs independent confirmation that it still applies."""
    task = work.task
    if not task or task.bookmark or not task.resumed:
        return False
    spec = task.spec
    revisions = [v for k, v in spec.changes if k == "revision"]
    if not revisions or not any(literal in source for source in (spec.original, *revisions[:-1])):
        return False
    votes = await work.models.ask(
        {"original": spec.original, "revisions": revisions, "literal": literal},
        {
            "literal_scope": question(
                "Apply the user's revisions in order. Is the exact literal still explicitly "
                "requested as a text selection or formatting target? A style-only change "
                "preserves the target. Reject replaced, negated, incidental or ambiguous text.",
                {"active": "Still a requested target", "reject": "Superseded or uncertain"},
            )
        },
    )
    work.ui.check_current()
    return (
        votes.get("literal_scope") == "active"
        and task.spec == spec
        and (current := work.desktop.frame) is not None
        and current.surface_seq <= frame.seq
        and frame.same_view(current)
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
    instruction: DirectChoices | None = None,
    resumed_task: dict | None = None,
    guide_form: str | None = None,
    check_reply: Callable[[], None] | None = None,
    recall: RecallContext | None = None,
) -> bool | None:
    initialized = bool(table and table.initialize)
    traversal = bool(
        table
        and table.table
        and table.table.traversal
        and initial
        and isinstance(initial.alternatives[0], Key)
    )
    proactive = source == "proactive"
    previous_scene = None
    if work.task and guide:
        work.task.guidance_only = True
    progress = Progress()
    continuing_sequence = False
    opened_views: set[str] = set()
    navigation_progress = ""
    activated_labels: list[str] = []
    refreshed: set[str] = set()
    reinspected = False
    corrected_format = False
    label_posted = False
    consecutive_waits = 0
    observed_input: Frame | None = None
    goal = TurnGoal(initial._goal if initial else None)
    recovery = InputRecovery()
    preflight: tuple[Frame, Action] | None = None
    selected: SelectText | None = None
    selected_view: SelectionView | None = None
    answered = work.state.clarification if source in {"typed", "speech"} else None
    # The planner also sees generated labels, prior goals and supplemental facts.
    # Navigation uses only the latest instruction. Earlier literals need separate review.
    effective_request = (resumed_task["revision"] or resumed_task["goal"]) if resumed_task else text

    workflow = workflow_view = None

    def check_memory() -> None:
        work.ui.check_current()
        if workflow and (
            not workflow_view.current(work.desktop)
            or not work.saved_memory
            or work.saved_memory.workflow_options(work.task, workflow_view.frame, text) != workflow
        ):
            raise Rejected("The workflow or shared view changed during planning.")
        if check_reply:
            check_reply()
        if recall:
            recall.check_fresh()
        if work.state.memory_stamp != stamp or (work.task and work.task.spec != spec):
            raise Rejected("The task changed during planning. Please check the latest instructions.")

    async def repair_reply(context: dict) -> Plan:
        nonlocal corrected_format
        check_memory()
        if (
            corrected_format
            or intent != "reply_only"
            or not guide
            or image
            or not context.get("reply_only")
        ):
            raise InvalidPlan("Reply cannot be corrected.")
        corrected_format = True
        work.desktop.metric("reply_format_correction", 1)
        terminal = context | {"correct_reply_format": True}
        terminal.pop("recall_available", None)
        async with asyncio.timeout(5):
            replacement = await work.models.reason(terminal, "", mode="guide", effort="none")
        check_memory()
        if (
            isinstance(replacement, (WorkflowPlan, RecallPlan))
            or replacement.more
            or len(replacement.alternatives) != 1
            or replacement.alternatives[0].op not in {"done", "fail"}
        ):
            raise Rejected("A corrected reply must be terminal.")
        return replacement

    async def recover(before: Frame | None, reason: str = "") -> bool:
        nonlocal initial, table, observed_input
        current = work.desktop.frame
        if (
            guide
            or initialized
            or traversal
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
        workflow = workflow_view = None
        consulted = method = None
        ambiguous_history = False
        work.ui.check_current()
        recovery.check()
        frame = work.desktop.frame
        step_view = frame if resumed_task else None
        work.desktop.metric("turn_step", step + 1)
        if work.task:
            work.task.steps += 1
        if goal.surface and not goal.surface.same_surface(frame):
            if await recover(goal.surface):
                frame = work.desktop.frame
        goal.check(frame)
        if (
            not guide
            and frame
            and not (traversal and not step)
            and (frame.app == "com.google.Chrome" or not frame.foreground or goal.surface or selected)
            and work.settings.continuous
            and (step or intent == "command")
            and source in {"typed", "speech"}
        ):
            try:
                if goal.surface and navigation_progress == "activated_button":
                    # The first transition can expose an unmarked prompt late.
                    # On return we need a current scan, not another new button.
                    if goal.inspect_first(work.desktop.controls):
                        await work.desktop.visible_controls(budget=0.35)
                    else:
                        await work.desktop.visible_controls(
                            budget=0.45, after_buttons=goal.previous_buttons | goal.consumed, quiet=0.12
                        )
                elif navigation_progress in {"opened_result", "activated_button"} or (
                    frame.foreground and not work.desktop.controls and work.desktop.editor
                ):
                    await work.desktop.visible_controls(budget=1.0)
                else:
                    await work.desktop.visible_controls()
            except Rejected:
                # A native rebound may interrupt the AX wait itself. Only the verified
                # transition below can recover it, after discarding the prior review.
                work.ui.check_current()
                if frame.same_surface(work.desktop.frame):
                    raise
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
        # Finish optional image analysis before building the planning snapshot.
        # A scan of these same pixels can complete while the decoder runs.
        prior_scene, previous_scene = previous_scene, None
        attention = None
        if frame and frame.foreground and not frame.desktop and source in {"typed", "speech"}:
            scene = work.desktop.perception.snapshot()
            if scene and scene.frame is frame:
                previous_scene = scene
                if (
                    frame.image
                    and prior_scene
                    and prior_scene.revision != scene.revision
                    and prior_scene.frame.surface_seq == frame.surface_seq
                ):
                    try:
                        attention = await attend(work.desktop.perception, prior_scene, scene)
                    except Rejected:
                        current = work.desktop.perception.snapshot()
                        if (
                            not current
                            or current.revision.generation is not scene.revision.generation
                            or current.revision.paint != scene.revision.paint
                            or current.revision.scan == scene.revision.scan
                            or current.frame.surface_seq != frame.surface_seq
                            or not frame.same_view(current.frame)
                            or current.frame.review_blocked
                            or current.frame.incomplete_seq != frame.incomplete_seq
                            or not current.controls_complete
                        ):
                            raise
                        frame, previous_scene = current.frame, current
                    work.ui.check_current()
        if resumed_task and (
            not step_view
            or not step_view.same_view(frame)
            or frame.surface_seq > step_view.seq
            or frame.incomplete_seq != step_view.incomplete_seq
            or work.desktop.image_revision > step_view.seq
            or not reviewable(work.desktop, frame)
            or not work.task
            or work.task.target != task_surface(frame)
        ):
            raise Rejected("The view changed during resumed planning. Inspect before continuing.")
        image = frame.image if frame else ""
        observation = (
            Observation.capture(work.desktop, frame)
            if (resumed_task or proactive or intent == "screen_reply") and frame
            else None
        )
        allowed = available(frame.app if frame else None, guide, work.settings.assisted, source)
        if frame and frame.desktop:
            allowed &= {"open", "search", "captions", "done", "fail", "ask"}
        if frame and not frame.foreground:
            allowed &= {"ask", "wait", "done", "fail", "captions", "press"}
            if not any(item["role"] == "AXButton" for item in work.desktop.controls):
                allowed.discard("press")
        if "chrome" not in work.settings.applications:
            allowed.discard("search")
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
            field_roles = {c["role"] for c in work.desktop.controls}
            if "AXEmptyField" in field_roles:
                allowed.add("fill")
            if "AXInsertField" in field_roles and frame and frame.app == "com.google.Chrome":
                allowed.add("insert")
                if not step and intent == "command" and revision_for(work, frame):
                    allowed.add("revise")
        if preflight:
            original, gesture = preflight
            if not original.same_surface(frame) or time.monotonic() - original.received >= 12:
                raise MissingTarget("Text target verification expired.")
            allowed &= {gesture.op, "ask", "fail"}
        if selected:
            if not selected_view:
                raise MissingTarget("The selection is unavailable.")
            selected_view.check(work, frame)
            allowed = {"style_text"}
        if resumed_task:
            # A reference to a past goal never supplies fresh consent for a protected effect.
            allowed -= {
                "send",
                "send_visible",
                "round",
                "photo",
                "compose",
                "revise",
                "play",
                "track",
                "clock",
                "video",
                "scan",
            }
            if resumed_task["from_previous_session"]:
                allowed &= {"ask", "fail", "done", "overlay"}
        if work.task and work.task.read_only:
            allowed &= {"scroll", "ask", "done", "fail", "wait"}
        stamp = work.state.memory_stamp
        spec = work.task.spec if work.task else None
        state = snapshot(work, text, source, frame, allowed, conversation=intent == "reply_only")
        if work.task and work.task.read_only:
            state["read_only_document"] = True
        checklist_view = None
        if work.task and work.task.plan and work.task.plan.fragments and frame:
            checklist_view = Observation.capture(work.desktop, frame)
            if work.task.proposals > work.task.last_reviewed and not selected:
                if await review_phases(work, work.task) != "remaining":
                    work.state.clarification = None
                    return
        if (
            work.task
            and work.task.checklist
            and not selected
            and (not goal.surface or (work.task.plan and work.task.plan.needs_history))
        ):
            if await review_checklist(work, work.task) != "remaining":
                work.state.clarification = None
                return
            state["subgoals"] = work.task.checklist.snapshot()
            checklist_view = Observation.capture(work.desktop, frame)
        elif (
            not step
            and not guide
            and not answered
            and source in {"typed", "speech"}
            and intent == "command"
            and may_propose_subgoals(work, frame)
        ):
            state["allow_subgoals"] = True
            checklist_view = Observation.capture(work.desktop, frame)
        if work.task:
            if work.task.changes:
                state["task_spec"] = work.task.spec.context()
            if work.task.plan:
                state["task_plan"] = work.task.plan.context()
        if resumed_task:
            state["resumed_task"] = resumed_task
            # Reviewers which only consume current_request must see the actual scope too.
            assert work.task
            state["current_request"] = (
                f"Paused goal: {work.task.spec.effective_request}\nCurrent instruction: {text}"
            )
            if any(kind == "constraint" for kind, _ in work.task.changes):
                state["current_request"] += (
                    "\nActive task: the wait is over. Continue only the unmet parts of the goal. "
                    "Keep all restrictions on what may change. Leave satisfied controls untouched."
                )
        if answered:
            state["pending_question"] = answered
        if selected:
            state.update(verified_literal=selected.text, requested_style=selected.then.model_dump())
        elif goal.surface:
            goal.resume(state, work.desktop)
            if navigation_progress == "activated_button" and goal.inspect_first(work.desktop.controls):
                if await goal.complete(work, state, frame):
                    check_memory()
                    if work.task:
                        work.task.proof = "visual"
                    work.state.summarize("")
                    return
                await goal.distinguish_step(work, state, frame)
            goal.constrain(state, allowed)
        if (
            consecutive_waits >= 2
            and state.get("continuous")
            and not guide
            and (work.desktop.editor or allowed.intersection({"fill", "insert"}))
        ):
            state["consecutive_waits"] = consecutive_waits
        # Rolling history cannot tell the planner how far into this turn it is.
        # Keep short requests and the length of the history unchanged.
        if step >= RECENT_OPERATIONS and state.get("continuous") and not guide:
            state["turn_steps_left"] = work.max_steps - step
        if reinspected:
            state["reinspected"] = True
        if navigation_progress:
            state["navigation_progress"] = navigation_progress
            if navigation_progress == "activated_button" and activated_labels and not goal.surface:
                state["activated_labels"] = list(activated_labels)
            if navigation_progress == "opened_result":
                # The click already happened. Neither loading nor absent AX
                # labels can authorize another search or launch to verify it.
                allowed -= {"search", "open"}
                if any(item["role"] == "AXSearchResult" for item in work.desktop.controls):
                    allowed &= {"wait", "ask", "fail"}
                state["available_ops"] = sorted(allowed)
            navigation_progress = ""
        if "revise" in allowed:
            state["revisable"] = revision_for(work, frame)
        if intent == "guide":
            allowed &= {"done", "overlay", "fail", "wait"}
            if guide_form == "explain":
                allowed.discard("overlay")
            state.update(available_ops=sorted(allowed), guidance_only=True, guide_form=guide_form)
        if intent in {"reply_only", "screen_reply"}:
            if intent == "reply_only":
                image = ""
            allowed = {"done", "fail"}
            state.update(available_ops=sorted(allowed), reply_only=True)
            if recall and not recall.used:
                state.update(recall.initial(frame))
                if (
                    intent == "reply_only"
                    and "text" in state.get("recall_available", ())
                    and recall.can_orient()
                ):
                    try:
                        async with asyncio.timeout(3):
                            query = await recall.route(work.models, text)
                    except (TimeoutError, ConnectionError, ProviderUnavailable, Uncertain):
                        # Optional source selection grants no authority. Keep the
                        # ordinary read-only planner and its single scoped lookup.
                        query = None
                    check_memory()
                    if query:
                        state, image = await recall.resolve(query, state, image, frame, directed=True)
                if recall.compare:
                    if not observation or not frame or not observation.current(work.desktop):
                        raise Rejected("No current foreground view for comparison.")
                    image = await recall.compare_now(state, frame)
                    check_memory()
                    if not observation.current(work.desktop):
                        raise Rejected("The shared view changed during comparison.")
            if intent == "reply_only":
                for key in ("app", "controls", "marks", "active_service", "foreground_workspace"):
                    state.pop(key, None)
            ambiguous_history = compact_reply(state)
        if not step and intent == "clarify":
            allowed = {"ask"}
            state = {
                k: state[k]
                for k in ("source", "current_request", "memory", "pending_question")
                if k in state
            }
            state.update(available_ops=["ask"], needs_clarification=True)
            image = ""
        elif not step and intent in {"navigate", "resolve_launch"} and "open" in allowed:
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
                    "applications",
                    "continuous",
                    "preferences",
                    "pending_question",
                    "last_requested_destination",
                    "active_service",
                )
                if k in state
            }
            state.update(available_ops=sorted(allowed), navigation_only=True)
            if intent == "resolve_launch":
                state["resolve_launch"] = True
            image = ""
        quick = initial if initial and isinstance(initial.alternatives[0], (Fill, Insert)) else None
        if initialized:
            state["new_editor"] = True
        if traversal:
            state["field_navigation"] = (
                "Verified ordinary focused form field, collapsed caret, no popup or completion."
                if table.table.tab_origin
                else "visual"
            )
        if table and not step:
            if table.inspect_buttons:
                state["indexed_buttons"] = True
            if not initial:
                work.desktop.metric("table_fallback", 1)
            elif not table.current(work.desktop):
                raise MissingTarget("The workspace changed before review.")
        if (
            (not table or not table.table or not table.table.fields)
            and not initial
            and not step
            and intent == "command"
            and allowed.intersection({"fill", "insert"})
        ):
            quick = await direct_edit(work, state)
            work.ui.check_current()
        continuation = None
        phase = state.get("navigation_progress")
        if phase and not state.get("reinspected"):
            prompt = (
                Observation.capture(work.desktop, frame)
                if phase == "activated_button" and goal.surface and frame and state.get("new_buttons")
                else None
            )
            try:
                continuation = await landing_button(work, state, goal)
            except MissingTarget:
                # The choice had no effect. A disappearing control is a reason
                # to inspect the latest evidence before involving the user.
                work.ui.check_current()
                if not frame or not frame.same_surface(work.desktop.frame) or step + 1 >= work.max_steps:
                    raise
                navigation_progress = phase
                work.desktop.metric("evidence_refreshed", 1)
                if prompt:
                    work.desktop.metric("dialog_invalidated", 1)
                    if await goal.refresh_prompt(work, prompt):
                        continue
                reinspected = True
                continue
        if continuation == "stop":
            check_memory()
            work.state.summarize("")
            return
        if (
            not continuation
            and goal.surface
            and not selected
            and await goal.complete(work, state, frame)
        ):
            check_memory()
            if work.task:
                work.task.proof = "visual"
            work.state.summarize("")
            return
        if goal.incomplete and goal.incomplete.same_view(frame):
            # The comparison may have happened after the menu was built.
            allowed.discard("done")
            state["available_ops"] = [op for op in state["available_ops"] if op != "done"]
            state["inconclusive_result"] = True
        link = None
        if frame and not guide and state.get("navigation_progress") == "searched":
            link = await visual_result(work, state, frame)
            work.ui.check_current()
            if link:
                work.desktop.metric("search_visual_link", 1)
        plan = (
            Plan(alternatives=[selected.then]) if selected else initial or quick or continuation or link
        )
        if plan and plan._goal:
            goal.scope = goal.scope or plan._goal
        refreshed_editor = None
        needs_review_frame = not plan or (plan is quick and not initial)
        if (initialized or traversal) and not plan:
            raise MissingTarget("The selected field could not be verified.")
        if not plan:
            if attention and attention.current(work.desktop.perception):
                state["scene_attention"] = attention.hint()
            # Supply only coarse historical phases to the first ordinary planner.
            # The independent reviewer, policy and dispatch still see the original state.
            planner_state = state
            remainder = reviewed_remainder(work, checklist_view) if step and not guide else None
            if remainder:
                planner_state = state | {"reviewed_remainder": remainder}
                if state["task_plan"].get("phases"):
                    # Locations belong to the previous view. Keep the operation and
                    # receipt for context, without inviting replay on another panel.
                    planner_state["recent_operations"] = [
                        entry | {"action": {"op": "click"}}
                        if entry.get("action", {}).get("op") == "click"
                        and not entry.get("unconfirmed_operation")
                        else entry
                        for entry in state.get("recent_operations", ())
                    ]
            if (
                not step
                and not guide
                and source in {"typed", "speech"}
                and intent == "command"
                and not resumed_task
                and not answered
                and not table
                and work.settings.control
                and work.saved_memory
                and work.task
                and frame
                and image
            ):
                workflow = work.saved_memory.workflow_options(
                    work.task, frame, text, track=work.workflow_use
                )
                if workflow:
                    workflow_view = Observation.capture(work.desktop, frame)
                    check_memory()
                    if "exact" in workflow:
                        method = workflow["exact"]
                        planner_state = state | {"prior_workflow": list(method.phases)}
                        work.desktop.metric("workflow_supplied", 1)
                    else:
                        planner_state = state | {"workflow_choices": sorted(workflow)}
            if not guide:
                planner_state = budget_history(planner_state, "plan")
            try:
                plan = await work.models.reason(
                    planner_state, image, mode="guide" if guide else "mac", effort=work.settings.effort
                )
            except InvalidPlan:
                work.ui.check_current()
                if guide and intent == "reply_only" and not image:
                    plan = await repair_reply(state)
                else:
                    # A format failure is not an action refusal. A later step needs a
                    # current independent review of every preceding local input.
                    fresh_task = (
                        not step
                        and work.task is not None
                        and not work.task.resumed
                        and not work.task.proposals
                        and not work.task.question
                        and work.settings.control
                        and not proactive
                    )
                    reviewed_step = (
                        remainder is not None and not proactive and not state.get("continuous")
                    )
                    if (
                        corrected_format
                        or guide
                        or not (state.get("continuous") or fresh_task or reviewed_step)
                        or not image
                        or not frame
                        or not frame.same_view(work.desktop.frame)
                        or time.monotonic() - frame.received >= 6
                    ):
                        raise
                    # One bounded replacement per turn, before selection. Transport
                    # failures, refusals and dispatched operations never enter here.
                    check_memory()
                    if reviewed_step and reviewed_remainder(work, checklist_view) != remainder:
                        raise
                    method = None
                    corrected_format = True
                    work.desktop.metric("plan_correction", 1)
                    async with asyncio.timeout(4):
                        plan = await work.models.reason(
                            (planner_state if reviewed_step else state) | {"correct_plan_format": True},
                            image,
                            mode="mac",
                            effort="none",
                        )
                    check_memory()
                    if not frame.same_view(work.desktop.frame):
                        raise Rejected("The view changed before the corrected step was ready.") from None
                    if reviewed_step:
                        candidate = plan.alternatives[0]
                        if (
                            reviewed_remainder(work, checklist_view) != remainder
                            or len(plan.alternatives) != 1
                            or candidate.op not in {"click", "press", "ask", "fail", "done"}
                            or (isinstance(candidate, Click) and candidate.button != "left")
                        ):
                            raise Rejected("The corrected step requires a fresh review.") from None
                        continuing_sequence = True
            if isinstance(plan, WorkflowPlan):
                check_memory()
                if (
                    not workflow
                    or plan.workflow_query not in planner_state.get("workflow_choices", ())
                    or plan.workflow_query not in workflow
                    or not workflow_view
                ):
                    raise Rejected("Workflow lookup was not offered.")
                # Rebuild the prompt from the original state. The silent lookup never
                # goes to the reviewer, a memory write, fast path or desktop dispatch.
                method = workflow[plan.workflow_query]
                consulted = tuple(method.phases)
                work.desktop.metric("workflow_supplied", 1)
                followup = budget_history(state | {"prior_workflow": list(consulted)}, "plan")
                work.desktop.metric("workflow_lookup", 1)
                async with asyncio.timeout(8):
                    plan = await work.models.reason(
                        followup, image, mode="mac", effort=work.settings.effort
                    )
                check_memory()
                if isinstance(plan, (WorkflowPlan, RecallPlan)):
                    raise Rejected("Only one workflow lookup is allowed.")
        if needs_review_frame:
            # Planning can span several paints. Retain only a scoped verb or
            # literal, never a vote or a point, and review the current view once.
            work.ui.check_current()
            if not step and not guide and not reinspected and frame and image:
                refreshed_editor = await editor_review_frame(work, state, frame, plan)
                if refreshed_editor:
                    frame, image = refreshed_editor, refreshed_editor.image
                    state = state | {"controls": work.desktop.controls}
                    literal = plan is quick
                    plan = Plan(alternatives=plan.alternatives, more=plan.more)
                    if literal:
                        quick = plan
                    work.desktop.metric("editor_plan_refreshed", 1)
        check_memory()
        if (
            recall
            and recall.compare
            and (
                isinstance(plan, RecallPlan)
                or plan.more
                or len(plan.alternatives) != 1
                or plan.alternatives[0].op not in {"done", "fail"}
                or not observation
                or not observation.current(work.desktop)
            )
        ):
            raise Rejected("The comparison requires a current read-only answer.")
        if isinstance(plan, WorkflowPlan):
            raise Rejected("Workflow lookup outside initial planning.")
        if isinstance(plan, RecallPlan):
            if not guide or not recall or intent not in {"reply_only", "screen_reply"}:
                raise Rejected("Recall is available only for questions.")
            state, image = await recall.resolve(plan.recall, state, image, frame)
            check_memory()
            if intent == "screen_reply" and (not observation or not observation.current(work.desktop)):
                raise Rejected("The shared view changed before recall.")
            try:
                plan = await work.models.reason(state, image, mode="guide", effort=work.settings.effort)
            except InvalidPlan:
                plan = await repair_reply(state)
            check_memory()
            if (
                isinstance(plan, (RecallPlan, WorkflowPlan))
                or plan.more
                or len(plan.alternatives) != 1
                or plan.alternatives[0].op not in {"done", "fail"}
            ):
                raise Rejected("Recall requires a single read-only answer.")
            if observation and not observation.current(work.desktop):
                raise Rejected("The shared view changed during recall.")
        if frame and not frame.same_surface(work.desktop.frame) and await recover(frame):
            navigation_progress = state.get("navigation_progress", "")
            continue
        if (
            goal.incomplete
            and len(plan.alternatives) == 1
            and plan.alternatives[0].op == "done"
            and goal.incomplete.same_view(frame)
        ):
            # Completion on this exact view already failed independent
            # verification. Do not review an impossible claim as a reply.
            raise UnverifiedReaction("The requested result is still unverified.")
        if state.get("resolve_launch") and (
            len(plan.alternatives) != 1
            or plan.alternatives[0].op not in allowed
            or plan.more
            or (isinstance(plan.alternatives[0], Open) and plan.alternatives[0].target == "photobooth")
        ):
            raise Rejected("Please specify the app or view to open.")
        if state.get("navigation_only") and plan.alternatives[0].op == "done":
            continue
        if intent == "clarify" and (len(plan.alternatives) != 1 or plan.alternatives[0].op != "ask"):
            raise Rejected("Please clarify the next step.")
        if proactive and (
            not observation
            or not observation.current(work.desktop)
            or (work.attention and not work.attention.current(work.desktop.perception))
        ):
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
        if (
            observed_input
            and not resumed_task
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
            check_memory()
            work.state.summarize(plan.memory)
            if work.task:
                work.task.proof = "visual"
            work.desktop.metric("silent_finish", 1)
            return
        observed_input = None
        reviewed_table = table if initial is plan else None
        preselected = (initial is plan or continuation is plan) and plan._routine is plan.alternatives[0]
        # The first live review explicitly covered literal, direction and
        # style. The host consumes a one-use proof for that exact nested effect.
        if selected and selected_view and selected_view.local_review(work, frame):
            plan._routine = plan.alternatives[0]
            preselected = True
            work.desktop.metric("style_review_local", 1)
        indexed_binding = (
            Observation.capture(work.desktop, frame) if state.get("indexed_buttons") else None
        )
        edit_binding = None
        proposed = plan.alternatives[0]
        button_binding = None
        if (
            isinstance(proposed, Press)
            and not step
            and not plan.say
            and not answered
            and not phase
            and frame
            and frame.foreground
            and frame.same_view(work.desktop.frame)
            and work.visual_decisions
            and len(plan.alternatives) == 1
            and work.desktop.modal_active is not True
            and not any(c.get("modal") for c in work.desktop.controls)
        ):
            button_binding = Observation.capture(work.desktop, frame)
        if (
            isinstance(proposed, SelectText)
            and proposed.then
            and not guide
            and frame
            and frame.foreground
            and work.visual_decisions
            and state.get("continuous")
            and not state.get("pending_question")
            and not goal.surface
            and range_editor(state.get("controls", ()))
        ):
            edit_binding = Observation.capture(work.desktop, frame)
        initial = None
        if (
            not goal.scope
            and not guide
            and source in {"typed", "speech"}
            and not state.get("background")
            and not phase
        ):
            if (
                not step
                and instruction
                and not answered
                and work.settings.continuous
                and plan._reasoned
                and len(plan.alternatives) == 1
                and instruction.requires_result(work.desktop, proposed)
            ):
                # The goal is independent of the proposed method. Still
                # require the full live review, scope and native preflight.
                goal.scope = "outcome"
                work.desktop.metric("goal_intent_reused", 1)
            else:
                state["assess_goal"] = True
        try:
            if preselected:
                action = plan.alternatives[0]
            else:
                review = state | {"literal_edit": True} if quick is plan else state
                if ambiguous_history:
                    review = review | {"ambiguous_history": True}
                if (
                    resumed_task
                    and work.task
                    and work.task.progress
                    and image
                    and not guide
                    and not plan.more
                    and len(plan.alternatives) == 1
                    and proposed.op == "done"
                ):
                    # Completion of resumed work needs a visual result vote, even
                    # when the planner stops silently after a successful receipt.
                    review = review | {"verify_outcome": True}
                if (
                    consulted
                    and plan.say.strip()
                    and not plan.more
                    and len(plan.alternatives) == 1
                    and proposed.op == "done"
                    and not state.get("verify_outcome")
                ):
                    # Only a terminal explanation gets independent, controller-sourced
                    # evidence. No action reviewer receives historical advice.
                    review = state | {"consulted_method": list(consulted)}
                action = await work.models.select(plan, review, image)
        except NeedsEvidence:
            if recall and recall.used:
                raise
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
            if initialized or reviewed_table:
                raise MissingTarget("Check the requested field and literal.") from None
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
            clarification = {
                k: state[k]
                for k in ("source", "current_request", "memory", "pending_question")
                if k in state
            }
            clarification.update(available_ops=["ask"], needs_clarification=True)
            plan = await work.models.reason(clarification, "", mode="guide", effort=work.settings.effort)
            work.ui.check_current()
            if len(plan.alternatives) != 1 or plan.alternatives[0].op != "ask":
                raise Rejected("Please clarify the next step.") from None
            allowed = {"ask"}
            action = await work.models.select(plan, clarification, "")
        work.ui.check_current()
        if proactive and (
            not observation
            or not observation.current(work.desktop)
            or (work.attention and not work.attention.current(work.desktop.perception))
        ):
            return
        if intent == "screen_reply" and (not observation or not observation.current(work.desktop)):
            raise Rejected("The shared view changed. Ask again on a current view.")
        if resumed_task and (
            not observation
            or not observation.current(work.desktop)
            or not reviewable(work.desktop, work.desktop.frame)
        ):
            raise Rejected("The view changed during resumed planning. Inspect before continuing.")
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
        if indexed_binding and not indexed_binding.current(work.desktop):
            raise MissingTarget("The button inventory changed before dispatch.")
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
                raise MissingTarget("The active editor changed before dispatch.")
        if refreshed_editor and isinstance(action, (Key, SelectText)):
            current = work.desktop.frame
            if (
                not refreshed_editor.same_surface(current)
                or current.surface_seq > refreshed_editor.seq
                or time.monotonic() - refreshed_editor.received >= 12
                or not same_editor(work.desktop, state, action)
            ):
                raise MissingTarget("The refreshed editor changed during review.")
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
                raise MissingTarget("The navigation window changed.")
            goal.restrict(plan._approval)
            refreshed.add(stage)
            navigation_progress = stage
            work.desktop.metric("navigation_refreshed", 1)
            continue
        goal.review(plan, action, frame, work.desktop)
        if link and plan is link and not frame.same_view(work.desktop.frame):
            raise MissingTarget("The search result moved before review finished.")
        if isinstance(action, (SelectText, StyleText)):
            # Dispatch can await a blinking caret, but only the identical reviewed
            # pixels on this uninterrupted surface may reach the native gate.
            if not frame or not frame.same_surface(work.desktop.frame):
                raise MissingTarget("The editor changed before review completed.")
            if isinstance(action, SelectText):
                if (action.then and step + 1 >= work.max_steps) or (
                    action.text not in effective_request
                    and not (resumed_task and await retained_literal(work, action.text, frame))
                ):
                    raise MissingTarget("Exact text requires a verifiable request.")
                plan.more = action.then is not None
            elif not selected or selected.then != action or not selected_view:
                raise MissingTarget("The exact selection is no longer available.")
            else:
                selected_view.check(work, work.desktop.frame)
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
        if (
            reviewed_table
            and quick is plan
            and plan._routine is action
            and action is reviewed_table.action
            and not plan.more
            and not plan.say
            and not plan._approval
            and (isinstance(action, Fill) or (isinstance(action, Insert) and reinspected))
            and (
                frame == reviewed_table.frame
                or (frame.same_view(reviewed_table.frame) and frame.same_form(reviewed_table.frame))
            )
            and reviewed_table.same_repainted_field(work.desktop)
        ):
            # Keep the original reviewed snapshot and deadline. An insertion
            # already had a second review. Only the native gate can validate
            # its original pixels or the original focused caret after a blink.
            work.desktop.metric(
                "empty_field_revalidated" if isinstance(action, Fill) else "insertion_revalidated", 1
            )
        elif reviewed_table and not reviewed_table.current(work.desktop):
            if (
                (
                    isinstance(action, SelectText)
                    or (isinstance(action, (Fill, Insert)) and not plan.more)
                )
                and not step
                and not reinspected
                and not plan.say
                and not plan._approval
                and plan._routine is action
                and work.max_steps >= (3 if isinstance(action, SelectText) and action.then else 2)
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
            if not (
                isinstance(action, SelectText)
                and reinspected
                and plan._routine is action
                and not plan._approval
                and not plan.say
                and await wait_for_reviewed_range(work, state, frame, action)
                and reviewed_table.current(work.desktop)
            ):
                work.desktop.metric("table_stale", 1)
                raise MissingTarget("The workspace changed during review.")
        if preflight:
            original, gesture = preflight
            if (
                not original.same_surface(work.desktop.frame)
                or time.monotonic() - original.received >= 12
            ):
                raise MissingTarget("Text target verification expired.")
            if action.op not in {"ask", "fail"} and not (
                isinstance(gesture, Click)
                and isinstance(action, Click)
                and action.button == gesture.button
                or isinstance(gesture, Key)
                and action == gesture
            ):
                raise MissingTarget("The requested gesture could not be verified.")
        recovery.check()
        verify(action, allowed, work, frame)
        if work.task and not isinstance(action, (Finish, Wait)):
            await check_constraint(work, frame, action)
        if continuing_sequence and work.task and isinstance(action, (Click, Press)):
            work.task.check_new_action(action.model_dump(), frame)
        if work.task and not await check_plan(work, plan, action, state, checklist_view):
            work.state.clarification = None
            return
        if resumed_task and (
            not observation
            or not observation.current(work.desktop)
            or not reviewable(work.desktop, work.desktop.frame)
        ):
            raise Rejected("The view changed during resumed planning. Inspect before continuing.")
        check_memory()
        if method is not None and work.task:
            work.workflow_use.bind(work.task, method, workflow_view.frame, lookup=consulted is not None)
        # Once independently authorized, dispatch and outcome checks own subsequent
        # observations. A successful action may itself repaint the original view.
        workflow = workflow_view = None
        if frame and not frame.foreground and isinstance(action, Press) and plan._routine is not action:
            raise MissingTarget("This control requires a foreground window.")
        if quick is plan and isinstance(action, (Fill, Insert, Revise)):
            work.desktop.metric("direct_edit_dispatch", 1)
        if isinstance(action, Captions):
            progress.check("", action.model_dump(exclude_none=True))
        if plan.say:
            surface = work.state.captions
            if isinstance(action, Captions):
                surface = surface.change(action, plan.say)
            # Saved hints are shared only with the opted-in reasoning and decision
            # services. An answer can quote a hint, so keep it out of speech synthesis.
            silent = (
                surface.text_only
                or (isinstance(action, Overlay) and action.silent)
                or bool(recall and recall.saved)
            )
            if proactive and action.op == "done" and plan.suggest_task and plan.say.strip():
                work.ui.suggest(plan.say)
            else:
                work.ui.reply(plan.say, spoken=work.settings.voice and not proactive and not silent)
                if (
                    work.published
                    and not proactive
                    and source != "content"
                    and action.op in {"done", "ask"}
                    and plan.say.strip()
                ):
                    work.published(plan.say)
        # The approved text and the caption are published in the same event-loop
        # turn. TTS may lag on a batch API. Never make the display wait for it.
        if isinstance(action, Captions):
            apply_change(work, action, plan.say)
        elif plan.say and work.state.captions.enabled and not proactive:
            marks = work.state.caption_reply(plan.say)
            if not isinstance(action, Overlay):
                work.ui.emit("overlay", marks=marks)
        if not proactive:
            if action.op != "fail":
                work.state.summarize(plan.memory)
                stamp = work.state.memory_stamp
            if action.op == "ask":
                work.state.ask(state["current_request"] if resumed_task else text, plan.say, answered)
                work.ui.emit("question")
            else:
                work.state.clarification = None
        consecutive_waits = consecutive_waits + 1 if isinstance(action, Wait) else 0
        match action:
            case Finish():
                if work.task and action.op == "done":
                    if not work.task.progress and plan.say.strip():
                        work.task.proof = "guidance" if guide else "response"
                    elif (
                        image
                        and frame
                        and frame.same_view(work.desktop.frame)
                        and not frame.review_blocked
                        and not work.desktop.frame.review_blocked
                        and work.desktop.modal_active is not True
                    ):
                        work.task.proof = "visual"
                if work.task and action.op == "fail":
                    work.task.incomplete = True
                return action.op == "done"
            case Captions():
                if plan.more:
                    continue
                if work.task:
                    work.task.proof = "guidance"
                return
            case Overlay():
                work.ui.overlay(action)
                if work.task:
                    work.task.proof = "guidance"
                if guide:
                    return True
            case Wait():
                if goal.surface:
                    work.desktop.metric("goal_wait", 1)
                if stage in {"opened_result", "activated_button"}:
                    navigation_progress = stage
                await asyncio.sleep(action.ms / 1000)
            case Play() | Track():
                if (
                    isinstance(action, Play)
                    and not action.autonomous
                    and plan._routine is action
                    and frame
                ):
                    frame = await current_board(work, frame, anchors(state.get("controls", [])))
                await delegate(
                    work, action, frame, routine=work.settings.continuous and plan._routine is action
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
                        raise MissingTarget("Please open the requested page first.")
                    if action.target in opened_views:
                        raise MissingTarget("Please check the existing editor before opening another.")
                    await open_editor(work, effective_request, action, frame)
                    opened_views.add(action.target)
                    if check_remaining:
                        plan.more = await needs_follow_up(work, effective_request, action)
                    if plan.more:
                        navigation_progress = "opened_editor"
                        continue
                    if work.task and not step and goal.scope in (None, "gesture"):
                        work.task.proof = "visual"
                    return
                data = action.model_dump()
                if edit_binding and not (
                    routine and action is proposed and edit_binding.current(work.desktop)
                ):
                    edit_binding = None
                if button_binding and not (
                    routine
                    and action is proposed
                    and goal.scope == "outcome"
                    and not goal.attempted
                    and button_binding.current(work.desktop)
                ):
                    button_binding = None
                next_progress = replace(progress)
                next_progress.check(frame.image if frame else "", data)
                work.state.insertion = None
                try:
                    try:
                        if approval:
                            info = await work.desktop.dispatch(data, frame, approval=approval)
                        elif routine:
                            info = await work.desktop.dispatch(data, frame, routine=True)
                        else:
                            info = await work.desktop.dispatch(data, frame)
                    except ViewNotPosted as refused:
                        work.ui.check_current()
                        if (
                            button_binding
                            and isinstance(action, Press)
                            and (
                                isinstance(refused, ButtonNotPosted)
                                or isinstance(refused, InputRefused)
                                and refused.reason == "repaint"
                            )
                        ):
                            try:
                                frame = await recheck_button(work, button_binding, action, state)
                            except TimeoutError:
                                work.desktop.metric("button_rejected", 1)
                                raise MissingTarget("The button review expired.") from None
                            except Rejected:
                                work.desktop.metric("button_rejected", 1)
                                raise
                            work.desktop.metric("button_rebound", 1)
                            info = await work.desktop.dispatch(data, frame, routine=True)
                        elif isinstance(refused, InputRefused):
                            if (
                                routine
                                and not plan.say
                                and not reinspected
                                and step + 1 < work.max_steps
                                and refused.reason
                                in {"foreground", "background", "repaint", "held", "obscured"}
                                and action.op
                                in {"click", "press", "scroll", "drag", "key", "type", "fill", "insert"}
                                and await recover(frame, refused.reason)
                            ):
                                navigation_progress = stage or ""
                                continue
                            raise
                        elif (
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
                        elif (
                            not routine
                            or not frame
                            or plan.say
                            or step + 1 >= work.max_steps
                            or not isinstance(action, (Fill, Insert))
                        ):
                            raise
                        elif isinstance(refused, FieldNotPosted) and isinstance(action, Fill):
                            if plan.more or step + 2 >= work.max_steps:
                                raise
                            await focus_empty_field(work, state, action, frame)
                            return
                        else:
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
                        if work.task:
                            work.task.proof = "readback"
                        work.desktop.metric("field_visible_match", 1)
                        work.ui.emit("status", message="Text verified on screen")
                        return
                    work.desktop.metric("field_unconfirmed", 1)
                    raise UnverifiedReaction(str(pending)) from None
                except Rejected:
                    if isinstance(action, StyleText):
                        # The preceding selection receipt is not a style receipt.
                        # Preserve the uncertainty without replaying either step.
                        work.state.history.append(
                            {
                                "action": data,
                                "receipt": "Style not verified.",
                                "unconfirmed_operation": True,
                            }
                        )
                        work.desktop.metric("style_incomplete", 1)
                    raise
                progress = next_progress
                if recovery.deadline is not None:
                    work.desktop.metric("recovery_dispatched", 1)
                    recovery = InputRecovery()
                preflight = None
                remember_insertion(work, frame, action, info)
                record = {"action": data, "receipt": info or "dispatched, verify on screen"}
                was_result = isinstance(action, Press) and any(
                    c["role"] == "AXSearchResult" and c["id"] == action.id
                    for c in state.get("controls", ())
                )
                if was_result or (stage == "searched" and isinstance(action, (Click, Press))):
                    record["stage"] = "opening a search result"
                work.state.history.append(record)
                if isinstance(action, SelectText):
                    if info != "Exact selection verified.":
                        raise UnverifiedReaction("Could not verify the exact selection.")
                    # Only the selection landed. Never show the next planner
                    # a nested effect as part of the completed operation.
                    record["action"] = data | {"then": None}
                    if not action.then:
                        await _confirm_text(work, frame, action.op)
                        work.desktop.metric("goal_native_readback", 1)
                        return
                    selected = action.model_copy(deep=True)
                    after = await work.desktop.settle(frame, require_change=False)
                    work.ui.check_current()
                    if not frame.same_surface(after):
                        raise MissingTarget("The editor changed.")
                    if work.task:
                        work.task.confirm_text(action.op)
                    selected_view = SelectionView(
                        after, range_editor(state.get("controls", ())), edit_binding
                    )
                    continue
                if isinstance(action, StyleText):
                    if info not in {"Style verified.", "Style already set."}:
                        raise UnverifiedReaction("Check the formatting before continuing.")
                    work.desktop.metric("goal_native_readback", 1)
                    work.desktop.metric("goal_done", 1)
                    await _confirm_text(work, frame, action.op)
                    return
                if (
                    work.task
                    and quick is plan
                    and not plan.more
                    and not (work.task.checklist or work.task.plan)
                    and isinstance(action, (Fill, Insert, Revise))
                    and exact_edit_receipt(action, info)
                ):
                    work.task.proof = "readback"
                    work.desktop.metric("goal_native_readback", 1)
                    return
                if action.op in {"send", "send_visible"}:
                    return
                goal.issued(action, work.desktop, state.get("controls", []))
                if isinstance(action, (Open, Search)):
                    work.state.destination = ""
                    if check_remaining:
                        plan.more = await needs_follow_up(work, effective_request, action)
                    if plan.more or work.desktop.timed_input:
                        current = await landing_frame(
                            work, action, frame, work.settings.pace if plan.more else 0
                        )
                        if plan.more and isinstance(action, Search):
                            followed = await open_result(
                                work, effective_request, source, action, current
                            )
                            navigation_progress = "opened_result" if followed else "searched"
                    if isinstance(action, Open):
                        work.state.destination = action.target
                        if plan.more:
                            navigation_progress = "launched"
                elif plan is link or (was_result and plan.more):
                    landed = await work.desktop.settle(frame, response_budget=8)
                    current = await result_page(
                        work, landed, origin=state.get("controls", []), request=effective_request
                    )
                    work.state.task_window = current.target
                    navigation_progress = "opened_result"
                elif (
                    work.task
                    and (work.task.checklist or work.task.plan)
                    and action.op in {"fill", "insert", "key", "canvas_text"}
                ):
                    # A receipt alone cannot verify the requested outcomes.
                    await work.desktop.settle(frame, pace=work.settings.pace if plan.more else 0)
                elif plan.more:
                    if action.op in {"compose", "clock", "video", "fill", "insert", "canvas_text"}:
                        # These adapters have their own readbacks, not a native input timestamp.
                        after = work.desktop.frame
                        await asyncio.sleep(work.settings.pace)
                        await work.desktop.next_frame(after.seq, frame.window)
                        continue
                    current = await work.desktop.settle(
                        frame,
                        pace=work.settings.pace,
                        quiet=0.12 if goal.scope == "outcome" else 0,
                        watch_dialog=goal.scope == "outcome" and isinstance(action, (Press, Click)),
                    )
                    work.ui.check_current()
                    goal.observed(frame, current, work.desktop)
                    if (
                        work.task
                        and not work.settings.continuous
                        and not (approval or answered or guide or proactive or plan.say)
                        and source in {"typed", "speech"}
                        and intent == "command"
                        and isinstance(action, Click)
                        and action.button == "left"
                        and (goal.scope == "outcome" or (resumed_task and goal.scope == "sequence"))
                        and await verify_transition(work, frame, current, check_stop=True)
                    ):
                        # A settled local result can end an inspection request. No
                        # action, reply or permission is derived from this comparison.
                        check_memory()
                        work.task.proof = "visual"
                        work.desktop.metric("transition_verified", 1)
                        return
                    if goal.surface and isinstance(action, Click) and not state.get("background"):
                        activated_labels.clear()
                        navigation_progress = "activated_button"
                    if (
                        goal.surface
                        and goal.presses
                        and isinstance(action, Press)
                        and not state.get("background")
                    ):
                        navigation_progress = "activated_button"
                    elif routine and isinstance(action, Press) and not state.get("background"):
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
                        check_memory()
                        work.state.summarize("")
                        if work.task:
                            work.task.proof = "visual"
                        work.desktop.metric("silent_finish", 1)
                        return
                elif (
                    resumed_task
                    and work.task
                    and not work.task.plan
                    and not work.task.checklist
                    and isinstance(action, Click)
                    and action.button == "left"
                    and not approval
                    and frame
                    and work.task.changes
                    and all(kind == "constraint" for kind, _ in work.task.changes)
                ):
                    # A terminal click cannot request another action or plan. Only
                    # a verified transition can establish the final result.
                    current = await work.desktop.settle(frame, quiet=0.12)
                    work.ui.check_current()
                    if await verify_transition(work, frame, current):
                        work.task.proof = "visual"
                    # Neither a successful comparison nor a refusal can be
                    # replaced with a weaker gesture receipt.
                    return
                elif (
                    work.desktop.timed_input or (work.task and (work.task.checklist or work.task.plan))
                ) and (
                    action.op in {"click", "press", "drag", "scroll", "type"}
                    or data.get("key") == "enter"
                ):
                    # A visible reaction is useful even on a final click. It cannot prove delivery.
                    await work.desktop.settle(frame)
        # Review the settled result before constructing the next planning view.
        # A sequence can end its proposed plan with work still outstanding.
        sequence_step = (
            (
                goal.scope == "sequence"
                or (goal.scope == "outcome" and resumed_task and work.task and work.task.spec.revision)
            )
            and isinstance(action, (Click, Press))
            and not plan._approval
        )
        if (
            work.task
            and work.task.plan
            and work.task.proposals > work.task.last_reviewed
            and (sequence_step or not plan.more)
        ):
            review = review_checklist if work.task.checklist else review_phases
            verdict = await review(work, work.task)
            if sequence_step:
                if (
                    verdict == "remaining"
                    and work.task.progress
                    and work.task.progress[-1].outcome == "observed"
                    and not work.task.needs_review
                    and step + 1 < work.max_steps
                ):
                    # Past a proposed stop, only distinct inputs may be planned.
                    continuing_sequence |= not plan.more
                    continue
                return
        if not plan.more:
            if work.task and (
                goal.scope == "gesture" or isinstance(action, Open) and goal.scope is None
            ):
                work.task.proof = "gesture"
            return
    if not proactive:
        if work.task:
            work.task.incomplete = True
        work.desktop.metric("turn_step_limit", 1)
        work.ui.emit("status", message="Step limit reached. Inspect before continuing.")
