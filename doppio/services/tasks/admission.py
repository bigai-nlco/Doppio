"""Map a committed intent to a task operation. No model calls or desktop effects."""

from dataclasses import dataclass

from ...core.scope import asks_for_instructions
from ...domain.context import Conversation, Frame
from ...domain.decisions import Rejected
from ...domain.tasks import TASK_INTENTS, TERMINAL, Task, TaskBook, surface
from .commands import command, manage


@dataclass(frozen=True, slots=True, repr=False)
class Request:
    text: str
    source: str
    local: tuple[str, str] | None = None

    @classmethod
    def parse(cls, text: str, source: str) -> "Request":
        return cls(text, source, command(text) if source == "typed" else None)


@dataclass(frozen=True, slots=True, repr=False)
class Start:
    intent: str
    task: Task | None = None


@dataclass(frozen=True, slots=True, repr=False)
class Resume:
    task: Task
    automatic: bool = False
    amended: str = ""
    answer: str = ""


def amend_task(
    book: TaskBook,
    state: Conversation,
    frame: Frame | None,
    item: Task,
    intent: str,
    text: str,
    *,
    control: bool,
    explicit: bool = False,
    grouped: bool = False,
) -> Resume | str:
    """Store an amendment once. Only ongoing work may implicitly request fresh planning."""
    if (
        intent not in {"revise_task", "supplement_task"}
        or book.records.get(item.id) is not item
        or item.status in TERMINAL
        or item.status == "watching"
        or item.queued
    ):
        raise Rejected("Choose an editable foreground task.")
    if blocked := book.blockers(item):
        raise Rejected(f"Waiting for {blocked}.")
    if not item.target or surface(frame) != item.target:
        raise Rejected("Return to the original foreground window before updating this task.")
    if not (explicit and intent == "revise_task"):
        item.check_revision()
    # A revision can clear obsolete evidence. Decide authority before that happens.
    attached = item is book.current or item is book.interrupted
    ongoing = attached and item.status != "review" and not item.needs_review
    book.amend(
        item, text if intent == "revise_task" else "", text if intent == "supplement_task" else ""
    )
    if attached and intent == "revise_task":
        state.summarize("")
    if explicit and intent == "revise_task":
        item.revision_pending = False
    # An amendment can outlive this control setting while waiting for handback.
    item.guidance_only |= not control or asks_for_instructions(text)
    if grouped or item.handoff or not (explicit or ongoing):
        return f"Updated #{item.id}. Use /resume {item.id} when ready."
    return Resume(item, amended=text)


def admit(
    book: TaskBook,
    state: Conversation,
    frame: Frame | None,
    request: Request,
    intent: str,
    *,
    proactive: bool,
    control: bool = True,
    named: Task | None = None,
) -> Start | Resume | str:
    """Return an execution request, a resume requiring review, or a local reply."""
    text, local = request.text, request.local
    if intent == "unclear_task":
        return "Which goal do you mean? Use /tasks, /resume NUMBER or /new TEXT."
    if intent in {"reply_only", "screen_reply", "screen_history"}:
        return Start(intent)
    if intent == "separate_task":
        book.capacity()
        book.detach(state)
        intent = "command"
    if request.source == "proactive" or intent in {"ignore", "cancel", "stop"}:
        if intent == "cancel" and (item := named or book.current or book.interrupted):
            attached = item is book.current or item is book.interrupted
            book.cancel(item, state)
            if not attached:
                return item.label()
        return Start(intent)
    if intent in {"revise_task", "supplement_task", "handback_task"}:
        item = book.focus()
        if named and named is not item and intent != "handback_task":
            return "That task is not active. Choose it with /resume NUMBER first."
        item = named or item
        if local:
            try:
                item = item or book.select("")
            except Rejected as exc:
                return str(exc)
            text = local[1]
            if not text:
                return "Provide the correction or additional detail."
        if not item or item.queued or (intent == "handback_task" and not item.handoff):
            return "Choose a paused task with /resume NUMBER or give a new instruction."
        if intent == "handback_task":
            return Resume(item)
        return amend_task(book, state, frame, item, intent, text, control=control, explicit=bool(local))
    if intent == "insert_task":
        return Start("command", book.insert(state, text, frame))
    if local or intent in TASK_INTENTS:
        arg = local[1] if local else text if intent == "watch_task" else ""
        if named:
            arg = str(named.id)
        elif intent == "resume_task" and not arg and book.offered:
            arg = str(book.offered)
        try:
            result = manage(book, state, frame, intent, arg, proactive, control)
        except Rejected as exc:
            return str(exc)
        return result if isinstance(result, str) else Resume(result)
    current = book.current
    if (
        current
        and current.status == "waiting"
        and (current.resumed or current.checklist or current.plan or current.needs_review)
    ):
        # A restored question cannot confer authority to take a desktop shortcut.
        return Resume(current, answer=text)
    held = book.interrupted
    if held and held.handoff:
        if held.question:
            if held.needs_review:
                return f"#{held.id} needs review. Inspect the result before giving a new instruction."
            if intent == "clarify":
                return f"You have control. Use /resume {held.id} to return to the question."
            return Resume(held, answer=text)
        book.detach(state)
    return Start(intent, book.begin(text, frame, recallable=intent != "content"))
