"""Turn semantics independent of provider, execution and task lifecycle."""

import re
from dataclasses import dataclass, field, replace

from ..domain.decisions import Rejected
from ..domain.intents import Intent, Interpretation, Snapshot, Turn

NUMBER_ROUTES = {
    "number_cancel": "cancel_task",
    "number_pause_task": "pause_task",
    "number_resume_task": "resume_task",
}
MODE_ROUTES = {"mute_turn": "mute_turn", "mute_session": "mute", "unmute_session": "unmute"}

# Preserve the existing finite-choice route for ordinary turns.
LEGACY = {
    **dict.fromkeys(MODE_ROUTES, "set_mode"),
    "update_constraint": "update_constraint",
    "reply_only": "reply",
    "screen_reply": "ask_screen",
    "screen_history": "ask_screen",
    "content": "dictate",
    "list_tasks": "query_tasks",
    "cancel": "cancel_task",
    "stop": "stop_session",
    "insert_task": "create_task",
    "separate_task": "create_task",
    "command": "create_task",
    "enqueue_one": "create_task",
    "resume_task": "resume_task",
    "watch_task": "watch_task",
    "pause_task": "pause_task",
    "revise_task": "revise_task",
    "supplement_task": "supplement_task",
    "handback_task": "handback_task",
}


def explicit_number(text: str) -> str | None:
    if text.count("#") == 1 and (match := re.search(r"#[0-9]{1,12}(?![\w-])", text)):
        return match.group()
    return None


def normalize(route: str, text: str, snapshot: Snapshot) -> Turn | None:
    if route in {"ignore", "unclear_task"}:
        return Turn(snapshot, (), "no_request" if route == "ignore" else "needs_clarification")
    if route in NUMBER_ROUTES:
        number = explicit_number(text)
        if not number:
            raise Rejected("Expected exactly one task number.")
        op = Intent(kind=NUMBER_ROUTES[route], text=text, reference="number", mention=number)
        return Turn.bind(Interpretation(intents=[op]), snapshot)
    if route not in LEGACY:
        return None
    kind = LEGACY[route]
    args = {"mode": MODE_ROUTES[route]} if route in MODE_ROUTES else {}
    if route == "command" and snapshot.question:
        kind = "answer"
        args["answer_type"] = "value"
    elif route == "command":
        args["schedule"] = "now"
    if route == "screen_history":
        args["scope"] = "recent"
    if route == "enqueue_one":
        args["schedule"] = "queue"
    if route == "insert_task":
        args["schedule"] = "insert"
    if route == "handback_task":
        args["proceed"] = True
    if route == "list_tasks":
        args["view"] = "list"
    if kind in {
        "cancel_task",
        "pause_task",
        "resume_task",
        "revise_task",
        "update_constraint",
        "supplement_task",
        "handback_task",
    }:
        args["reference"] = "focus"
    return Turn.bind(Interpretation(intents=[Intent(kind=kind, text=text, **args)]), snapshot)


@dataclass(slots=True, repr=False)
class Clarify:
    draft: Interpretation
    turn: Turn
    answers: dict[tuple[int, str], int] = field(default_factory=dict)

    def options(self, *, local=False):
        missing = self.turn.missing[0]
        if missing.field == "schedule":
            return [(1, "Do the new task first"), (2, "Queue the new task for later")]
        snapshot = self.turn.snapshot
        entries = snapshot.entries if local else snapshot.model_entries()
        return [(n, g[:500]) for n, g, _ in entries if n in missing.candidates]

    def question(self, *, local=False) -> str:
        slot = self.turn.missing[0]
        what = {"dependency": "prerequisite", "target": "task", "schedule": "order"}[slot.field]
        subject = ""
        if slot.field == "schedule":
            subject = " (" + " ".join(self.turn.intents[slot.index].intent.text.split())[:100] + ")"
        return f"Which {what} for step {slot.index + 1}{subject}? Reply with #ID.\n" + "\n".join(
            f"#{n} · {' '.join(g.split())[:72]}" for n, g in self.options(local=local)
        )

    def select(self, number: int, current: Snapshot) -> Turn:
        if not self.turn.snapshot.compatible(current) or number not in dict(self.options()):
            raise Rejected("The task selection expired. Please restate the request.")
        slot = self.turn.missing[0]
        self.answers[slot.index, slot.field] = number
        # Choices resolve the original clauses. Keep their original native turn
        # and only the holds this specific clarification acquired.
        self.turn = replace(
            Turn.bind(self.draft, self.turn.snapshot, self.answers),
            held_revisions=self.turn.held_revisions,
        )
        return self.turn
