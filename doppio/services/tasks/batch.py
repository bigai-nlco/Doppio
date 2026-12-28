"""Local task admission for an ordered turn. Never call a model or touch the desktop here."""

from copy import deepcopy
from dataclasses import dataclass, field

from ...core.scope import asks_for_guidance
from ...domain.context import Conversation, Frame
from ...domain.decisions import Rejected
from ...domain.intents import READ, UPDATE, Bound, Turn
from ...domain.tasks import TERMINAL, TaskBook, surface
from .admission import Resume, Start, amend_task
from .commands import manage


def report(book: TaskBook, view: str | None, target: int | None = None) -> str:
    item = book.records.get(target) if target else None
    if target and not item:
        raise Rejected("That task is no longer available.")
    if not target and view == "progress":
        item = book.current or book.interrupted
    if item:
        return item.label(details=view == "detail") + (
            f" · {item.steps} steps" if view == "progress" else ""
        )
    return "\n".join(t.label() for t in reversed(book.records.values())) or "No tasks."


@dataclass(slots=True)
class Admission:
    book: TaskBook
    state: Conversation
    frame: Frame | None
    proactive: bool
    control: bool
    grouped: bool = False
    reserved: dict[int, Bound] = field(default_factory=dict)
    watch: int | None = None
    previous: int | None = None
    paused_parent: int | None = None

    def check(self, turn: Turn) -> None:
        if turn.resolution != "resolved" or not turn.intents:
            raise Rejected("Clarify the request before changing a task.")
        # Simulate all local operations against an isolated bounded task book, including
        # capacity, update limits, prerequisites and changes made earlier in the group.
        preview = deepcopy(self)
        # Simulate the group's own changes without their temporary holds. A
        # different turn's unresolved change must still veto admission.
        for target in turn.held_revisions:
            preview.book.records[target].revision_pending = False
        for i, entry in enumerate(turn.intents):
            k = entry.intent.kind
            if entry.intent.ask_first and (len(turn.intents) != 1 or self.state.clarification):
                raise Rejected("Ask for one missing detail at a time.")
            if len(turn.intents) > 1 and k in {"stop_session", "dictate", "answer"}:
                raise Rejected("Give this session or question response separately.")
            if (
                k == "set_mode"
                and entry.intent.mode in {"takeover", "dictate", "end_dictation", "guide"}
                and len(turn.intents) > 1
            ):
                raise Rejected("Change the interaction mode separately.")
            result = preview._apply(entry)
            if isinstance(result, (Start, Resume)) and i + 1 < len(turn.intents):
                # The actual executor checks completion before releasing any successor.
                item = result.task
                if item:
                    item.status = "finished"
                    preview.book.current = preview.book.interrupted = None

        # Reserve each verified target before the first await. A failed or
        # superseded group cannot safely install a hold during cleanup.
        for entry in turn.intents:
            target = entry.amendment_target
            if target and (self.grouped or target in turn.held_revisions):
                self.reserved[target] = entry
                self.book.records[target].revision_pending = True

    def apply(self, entry: Bound) -> Start | Resume | str | None:
        last = self.reserved.get(entry.target)
        if last is None or (entry is not last and entry.intent.kind not in UPDATE):
            return self._apply(entry)
        # Only a synchronous, preflighted amendment can use this reservation.
        # Supplements cannot release it. Keep it on error or until the last edit.
        item = self.book.records[entry.target]
        item.revision_pending = False
        try:
            result = self._apply(entry)
            if entry is last:
                del self.reserved[item.id]
            return result
        finally:
            item.revision_pending = item.id in self.reserved

    def _apply(self, entry: Bound) -> Start | Resume | str | None:
        op = entry.intent
        k = op.kind
        book = self.book
        state = self.state
        item = book.records.get(entry.target)
        # A pause detaches the foreground task. Only an adjacent, explicit insert
        # in this admitted group can still use that exact task as its parent.
        paused_parent, self.paused_parent = self.paused_parent, None
        previous_watch, self.watch = self.watch, None
        previous, self.previous = self.previous, entry.target
        if entry.target is not None and (not item or item.status in TERMINAL):
            raise Rejected("Task no longer available.")
        if k == "query_tasks":
            return report(book, op.view, entry.target)
        if k == "answer" and not state.clarification:
            raise Rejected("That question is no longer pending.")
        document = k == "ask_screen" and op.scope == "document"
        if (k in READ and not document) or k in {"answer", "stop_session", "dictate", "set_mode"}:
            return None
        if k == "watch_task":
            message = manage(
                book, state, self.frame, "watch_task", op.text, self.proactive, self.control
            )
            self.watch = book.watch_serial
            return message
        if k == "create_task" or document:
            if not document and (
                op.schedule not in {"now", "insert", "queue"}
                or (state.clarification and op.schedule == "now")
            ):
                raise Rejected("Specify whether to start the task now or queue it.")
            if document and state.clarification:
                raise Rejected("Answer the pending question before reading a document.")
            if op.schedule == "queue":
                if not surface(self.frame):
                    raise Rejected("Queue tasks in a shared foreground window.")
                if op.after_watch and not previous_watch:
                    raise Rejected("Missing preceding watch.")
                dependency = previous_watch if op.after_watch else entry.dependency
                if op.after_previous:
                    if not previous or previous not in book.records:
                        raise Rejected("Missing preceding task.")
                    dependency = previous
                item = book.create(op.text, self.frame)
                self.previous = item.id
                if op.constraint:
                    item.amend("", "", constraint=op.constraint)
                item.status = "paused"
                item.queued = True
                item.guidance_only = not self.control or asks_for_guidance(op.text)
                if dependency is not None:
                    book.schedule(item, (dependency,))
                if op.priority:
                    item.priority = op.priority
                if op.position:
                    book.reposition(item, op.position)
                return item.label()
            if op.schedule == "insert":
                item = book.insert(state, op.text, self.frame, paused_parent=paused_parent)
            else:
                book.capacity()
                if book.current or book.interrupted:
                    book.detach(state)
                item = book.begin(op.text, self.frame)
            item.guidance_only = not self.control or asks_for_guidance(op.text)
            self.previous = item.id
            if op.constraint:
                item.amend("", "", constraint=op.constraint)
            item.read_only = document
            return Start("command", item)
        if not item:
            raise Rejected("Specify an existing task.")
        if k == "cancel_task":
            book.cancel(item, state)
            return item.label()
        if k == "pause_task":
            if item.status == "watching" or item.queued:
                raise Rejected("Only foreground work can be paused.")
            if item is book.current or item is book.interrupted:
                self.paused_parent = item.id
                book.detach(state)
            return item.label()
        if k == "reschedule_task":
            if not item.queued:
                raise Rejected("Choose a queued task.")
            if entry.dependency is not None:
                book.schedule(item, (entry.dependency,))
            if op.priority:
                item.priority = op.priority
            if op.position:
                book.reposition(item, op.position)
            return item.label()
        if k in {"revise_task", "supplement_task"}:
            return amend_task(
                book,
                self.frame,
                item,
                k,
                op.text,
                control=self.control,
                grouped=self.grouped,
            )
        if item.status == "watching" or (item.queued and k != "resume_task"):
            raise Rejected("Choose a resumable task.")
        if book.blockers(item):
            raise Rejected("A prerequisite has not finished.")
        item.check_revision()
        if k == "update_constraint":
            if not item.target or item.target != surface(self.frame):
                raise Rejected("Return to the original task window before editing.")
            if item is book.current or item is book.interrupted:
                book.detach(state)
            item.amend("", "", constraint=op.text)
            item.guidance_only |= not self.control or asks_for_guidance(op.text)
            return item.label(details=True)
        if k == "handback_task":
            if not item.handoff:
                raise Rejected("That task is not awaiting manual handback.")
            if not op.proceed:
                return f"#{item.id} remains paused. Resume when ready to review the changes."
        if k not in {"resume_task", "handback_task"}:
            raise Rejected("Unsupported task operation.")
        if item.needs_review or item.obsolete or (item.checklist and item.checklist.obsolete):
            raise Rejected("Review the previous result before resuming.")
        if not surface(self.frame) or not item.bookmark and item.target != surface(self.frame):
            raise Rejected("Return to the original task window before resuming.")
        if op.constraint:
            item.amend("", "", constraint=op.constraint)
            item.guidance_only |= not self.control
        item.guidance_only |= asks_for_guidance(op.text)
        return Resume(item)
