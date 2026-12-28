"""Foreground resumption and completion decisions inside the caller's work job."""

from dataclasses import dataclass, field

from ...core.scope import asks_for_instructions
from ...core.workflows.checklist import review_checklist
from ...core.workflows.context import Work
from ...core.workflows.evidence import ReviewHistory
from ...core.workflows.stages import review_phases
from ...core.workflows.task_review import reconcile
from ...domain.decisions import Rejected
from ...domain.tasks import Task, TaskBook, surface
from .admission import Resume


@dataclass(frozen=True, slots=True, repr=False)
class Continuation:
    task: Task
    text: str
    context: dict
    history: ReviewHistory = field(default_factory=ReviewHistory, compare=False, repr=False)


async def resume(
    book: TaskBook, work: Work, epoch: int, source: str, request: Resume
) -> Continuation | None:
    """Bind only after review. No previous action, shortcut or permission is restored."""
    item = request.task
    update = request.amended or request.answer or item.pending_answer
    try:
        item.check_revision()
        if blocked := book.blockers(item):
            raise Rejected(f"Waiting for {blocked}.")
        if request.answer:
            if item.needs_review:
                raise Rejected(
                    f"#{item.id} needs review. Inspect the result before giving a new instruction."
                )
            if not item.target or surface(work.desktop.frame) != item.target:
                raise Rejected("Return to the original foreground window before updating this task.")
            book.amend(item, "", request.answer)
            item.guidance_only |= not work.settings.control or asks_for_instructions(request.answer)
            if item.handoff:
                item.pending_answer = request.answer
                work.ui.reply(
                    f"Updated #{item.id}. You have control. Use /resume {item.id} when ready.",
                    spoken=False,
                )
                return None
        result = await reconcile(work, item, epoch=epoch, automatic=request.automatic)
    except Rejected as exc:
        work.ui.check_current()
        work.ui.reply(str(exc), spoken=False)
        return None
    work.ui.check_current()
    history = ReviewHistory()
    if (
        item.plan
        and item.plan.ordered
        and len(work.history.frames) == 1
        and work.history.binding == work.history.identity(item, work.ui.turn)
        and work.history.verified
    ):
        history = work.history
    context = book.activate(
        item,
        work.state,
        work.desktop.frame,
        guidance=not work.settings.control or asks_for_instructions(item.goal),
    )
    item.pending_answer = ""
    if result == "done":
        item.proof = "visual"
        work.ui.reply(f"#{item.id} · The requested result is already visible.", spoken=False)
        return None
    work.state.clarification = item.question
    if item.question and not update:
        item.status = "waiting"
        work.ui.reply(item.question["question"], spoken=False)
        work.ui.emit("question")
        return None
    # Never forward a child's words or ignored speech as a parent's new instruction.
    text = update or "Resume the paused task."
    work.state.remember(work.ui.turn, source, text, task_id=item.id)
    return Continuation(item, text, context, history)


def offer(book: TaskBook, item: Task, previous_reply: str) -> Resume | str:
    if book.automatic and not (item.handoff or item.needs_review or item.bookmark):
        book.offered = item.id
        return Resume(item, automatic=True)
    return return_prompt(book, item, previous_reply)


def return_prompt(book: TaskBook, item: Task, previous_reply: str) -> str:
    book.offered = item.id
    if item.needs_review:
        message = f"#{item.id} needs review. Inspect the result before giving a new instruction."
    else:
        message = f"Return to task #{item.id}? Use /resume {item.id}."
    return f"{previous_reply}\n\n{message}".strip()


async def finish(book: TaskBook, work: Work) -> Task | None:
    """Close one foreground task. Only success can expose a parent for return."""
    item = book.current
    if (
        item
        and item.status == "running"
        and (item.checklist or item.plan)
        and not item.incomplete
        and not work.state.clarification
    ):
        result = await (review_checklist(work, item) if item.checklist else review_phases(work, item))
        work.ui.check_current()
        if result != "done":
            work.ui.reply(
                f"#{item.id} · Some results still need review. Use /tasks {item.id} for details.",
                spoken=False,
            )
    finished = book.finish(work.state, failed=False)
    if finished and work.saved_memory and work.workflow_use.task is finished:
        outcome = work.saved_memory.assess(work.workflow_use, finished, work.desktop.frame)
        if outcome:
            work.desktop.metric(outcome, 1)
        elif finished.status == "review" and finished.proposals and not work.workflow_use.withheld:
            # A method was supplied, but the task lacks independent proof of completion.
            # Keep it out of both positive feedback and the mismatch streak.
            work.desktop.metric("workflow_review_required", 1)
    if finished and finished.status == "finished":
        return book.parent_of(finished)
    return None
