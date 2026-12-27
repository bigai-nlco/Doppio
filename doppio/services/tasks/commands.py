"""Local task commands and their natural-language equivalents."""

from ...domain.context import Conversation, Frame
from ...domain.decisions import Rejected
from ...domain.planning import PRIORITIES
from ...domain.tasks import Task, TaskBook, surface

COMMANDS = {
    "/queue": "queue_task",
    "/next": "next_task",
    "/priority": "task_priority",
    "/after": "task_after",
    "/tasks": "list_tasks",
    "/accept": "accept_suggestion",
    "/pause": "pause_task",
    "/resume": "resume_task",
    "/cancel": "cancel_task",
    "/watch": "watch_task",
    "/new": "new_task",
    "/auto": "auto_return",
    "/revise": "revise_task",
    "/detail": "supplement_task",
}


def command(text: str) -> tuple[str, str] | None:
    if not text.strip():
        return None
    head, *tail = text.strip().split(maxsplit=1)
    if head not in COMMANDS:
        return None
    return COMMANDS[head], tail[0] if tail else ""


def list_tasks(book: TaskBook, arg: str) -> str:
    if arg:
        for item in book.records.values():
            if str(item.id) == arg:
                blocked = book.blockers(item)
                return item.label(details=True) + (f"\nWaiting for {blocked}" if blocked else "")
        raise Rejected("Unknown task number. Use /tasks to see the list.")
    listing = "\n".join(t.label() for t in reversed(book.records.values())) or "No tasks."
    return (
        listing
        + "\n/tasks ID · /pause · /new TEXT · /resume ID · /cancel ID · /watch CONDITION · /auto on|off\n/queue TEXT · /priority ID high|normal|low · /after ID NUMBER...|none · /next"
    )


def manage(
    book: TaskBook,
    state: Conversation,
    frame: Frame | None,
    operation: str,
    arg: str,
    proactive: bool,
    control: bool = True,
) -> str | Task:
    """Return local feedback or the selected task for clarification / fresh planning."""
    if operation == "queue_task":
        if not surface(frame) or not arg:
            raise Rejected("Use /queue TEXT in a shared foreground window.")
        item = book.create(arg, frame)
        item.status = "paused"
        item.queued = True
        item.guidance_only = not control
        return item.label()
    if operation == "next_task":
        if arg:
            raise Rejected("Use /next without arguments.")
        return book.next_ready(frame)
    if operation in {"task_priority", "task_after"}:
        number, *values = arg.split() or [""]
        if not number or not values:
            raise Rejected("Use /priority ID high|normal|low or /after ID NUMBER...|none.")
        item = book.select(number)
        if operation == "task_priority":
            if len(values) != 1 or values[0] not in PRIORITIES:
                raise Rejected("Use /priority ID high|normal|low.")
            item.priority = values[0]
        else:
            if values != ["none"] and not all(
                v.isascii() and v.isdigit() and len(v) <= 12 for v in values
            ):
                raise Rejected("Use /after ID NUMBER...|none.")
            book.schedule(item, () if values == ["none"] else tuple(map(int, values)))
        return item.label()
    if operation == "auto_return":
        if arg not in {"on", "off"}:
            raise Rejected("Use /auto on or /auto off for this session.")
        book.automatic = arg == "on"
        return f"Automatic return {arg} for this session."
    if operation == "list_tasks":
        return list_tasks(book, arg)
    if operation == "watch_task":
        if not proactive:
            raise Rejected("Enable Proactive hints to watch a visible condition.")
        if not surface(frame) or not 0 < len(arg) <= 500:
            raise Rejected("Use /watch with a short condition in a shared foreground window.")
        if sum(t.status == "watching" for t in book.records.values()) >= 4:
            raise Rejected("Four watches are active. Cancel one with /cancel NUMBER.")
        return book.create(arg, frame, watch=True).label()
    if operation == "pause_task":
        focus = book.current or book.interrupted
        if not focus:
            return "No task to pause."
        if arg and arg != str(focus.id):
            raise Rejected("Only the active task can be paused. Use /tasks to check the number.")
        book.detach(state)
        return focus.label()
    if operation == "cancel_task":
        item = book.select(arg, cancel=True)
        book.cancel(item, state)
        return item.label()
    if operation != "resume_task":
        raise Rejected("Unknown task control.")
    return book.select(arg)
