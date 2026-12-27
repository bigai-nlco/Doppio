"""Resolve the target of a committed task control without exposing task contents."""

import re

from ...core.ports import Decisions
from ...domain.decisions import Rejected, Uncertain, question
from ...domain.tasks import Task, TaskBook


async def resolve_task_reference(
    models: Decisions, book: TaskBook, text: str, intent: str
) -> Task | None:
    """Resolve committed controls against live IDs without disclosing goals or saved notes."""
    options = {f"t{t.id}": t for t in book.candidates(cancel=intent == "cancel")}
    if not options:
        return None
    digits = re.findall(r"\d+", text)
    # Even a single live task may be the wrong target for a spoken number.
    prompt = question(
        "Which assistant task number did the user explicitly address? Read numbers and number words in "
        "the utterance's language. Never infer the nearest ID or a task from its position. "
        "Numbers in task content are not identifiers. Choose unclear for an unavailable ID, "
        "multiple references, a description without an ID, or uncertainty.",
        {
            **{key: f"Task number {task.id}" for key, task in options.items()},
            "implicit": "No task specified. The request addresses the current task or accepts an offer.",
            "unclear": "No unique matching reference.",
        },
    )
    if digits and intent in {"revise_task", "supplement_task"}:
        prompt["criteria"]["content"] = (
            "All numbers are facts or values in the instruction. None refers to a task."
        )
    try:
        result = await models.ask({"utterance": text, "intent": intent}, {"task_number": prompt})
    except Uncertain as exc:
        if not digits and intent in {"revise_task", "supplement_task"}:
            raise Uncertain("Could not confirm the target of this change.") from exc
        result = {}
    choice = result.get("task_number")
    # A model cannot override a literal ID or silently replace it with an offer.
    if choice == "implicit" and not digits:
        return None
    if choice == "content" and "content" in prompt["criteria"]:
        return None
    if isinstance(choice, str) and choice in options:
        item = options[choice]
        if not digits or (
            len(digits) == 1 and len(digits[0]) == len(str(item.id)) and int(digits[0]) == item.id
        ):
            return book.select(str(item.id), cancel=intent == "cancel")
    raise Rejected("Please specify one unfinished task by number. Use /tasks to see the list.")
