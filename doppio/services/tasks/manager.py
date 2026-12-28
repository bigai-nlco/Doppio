"""Session-local task operations. The caller owns scheduling and all desktop execution."""

import time
from collections.abc import Callable, Coroutine, Iterator
from contextlib import contextmanager
from typing import Any

from ...core.semantics import explicit_number
from ...core.workflows.checklist import StaleChecklist
from ...core.workflows.context import Work
from ...domain.context import Conversation, Frame
from ...domain.decisions import Rejected, Uncertain
from ...domain.intents import Turn
from ...domain.tasks import Task, TaskBook, surface
from . import admission, lifecycle
from .admission import Request, Resume, Start
from .batch import Admission, report
from .commands import list_tasks
from .lifecycle import Continuation
from .monitoring import ReviewResult, review_pending, visual_watches
from .references import resolve_task_reference


class TaskManager:
    def __init__(self, publish: Callable[..., None]):
        self.book = TaskBook()
        self._last_reply = ""
        self._publish = publish
        self._proposal: tuple[Task, str] | None = None
        self._suggestion: tuple[int, int, float, str] | None = None
        self._routing: tuple[str, Frame | None] | None = None
        self._speech_interruption: Task | None = None
        self._reviewing: Resume | None = None

    @property
    def guidance_only(self) -> bool:
        return bool(self.book.current and self.book.current.guidance_only)

    def snapshot(self) -> dict:
        return {
            "automatic": self.book.automatic,
            "items": [
                t.snapshot() | ({"resumable": False} if self.book.blockers(t) else {})
                for t in reversed(self.book.records.values())
            ],
        }

    def _revision_target(self, frame: Frame | None, text: str = "") -> Task | None:
        """Use a local literal task ID or a unique focus, never a model-supplied ID."""
        number = explicit_number(text)
        if number and number.startswith("#0"):
            return None
        if not number and any(part[:1].isdigit() for part in text.split("#")[1:]):
            return None
        item = self.book.records.get(int(number[1:])) if number else self.book.focus()
        if (
            item
            and item.status in {"paused", "review"}
            and not item.queued
            and not item.bookmark
            and item.target
            and item.target == surface(frame)
            and (number or all(other is item or other.queued for other in self.book.candidates()))
        ):
            return item
        return None

    @contextmanager
    def resolving(
        self, work: Work, request: Request, origin: Frame | None, *, reference: str | None = None
    ) -> Iterator[None]:
        """Guard committed routing only. Planning, speculation and stale turns cannot hold a goal."""
        target = self._revision_target(origin, request.text)
        version = target.spec.version if target else None
        try:
            yield
        except Exception as error:
            # Transport errors can also leave a correction unresolved. Cancellation
            # bypasses this handler, and a superseded job must not change the task.
            work.ui.check_current()
            # A rejected explicit task number must never implicate a different task.
            if reference and (
                reference not in {"revise_task", "supplement_task"}
                or (isinstance(error, Rejected) and not isinstance(error, Uncertain))
            ):
                raise
            frame = work.desktop.frame
            if (
                request.source in {"typed", "speech"}
                and target
                and target.spec.version == version
                and origin
                and frame
                and frame.surface_seq <= origin.seq
                and self._revision_target(frame, request.text) is target
            ):
                self.hold_revision(frame, request.text)
            raise

    def hold_revision(self, frame: Frame | None, text: str = "") -> None:
        if item := self._revision_target(frame, text):
            item.revision_pending = True
            self._publish()
            item.check_revision()

    def report(self, view: str) -> str:
        return report(self.book, view)

    def list_tasks(self, argument: str) -> str:
        return list_tasks(self.book, argument)

    def admit_turn(self, work: Work, turn: Turn) -> Admission:
        """End provisional routing before an ordered turn can start its first operation."""
        work.ui.check_current()
        self._routing = None
        self._speech_interruption = None
        if any(entry.intent.kind == "watch_task" for entry in turn.intents) and not visual_watches(work):
            raise Rejected("Visual review is unavailable for watches.")
        batch = Admission(
            self.book,
            work.state,
            work.desktop.frame,
            work.settings.proactive,
            work.settings.control,
            grouped=len(turn.intents) > 1,
        )
        batch.check(turn)
        return batch

    def check_action(self, action: dict, frame: Frame | None) -> bool:
        """Validate task authority and request strict view binding for resumed input."""
        item = self.book.current
        if item and item.read_only and action["op"] != "scroll":
            raise Rejected("Document reading permits scrolling only.")
        if item and item.resumed:
            item.check_new_action(action, frame)
            return True
        return False

    def record_proposal(self, token: str, action: dict, protected: bool) -> None:
        if item := self.book.current:
            item.propose(action, protected)
            self.book.timeline.record(item, "proposed", action["op"], operation=item.proposals)
            self._proposal = (item, token)

    def record_receipt(self, token: str, ok: bool, *, not_delivered: bool = False) -> None:
        if not self._proposal:
            return
        item, expected = self._proposal
        if item is self.book.current and token == expected and item.receipt == "pending":
            self._proposal = None
            item.acknowledge(ok, not_delivered=not_delivered)
            # A refused preflight leaves the previous milestone in place.
            if item.progress and item.progress[-1].number == item.proposals:
                step = item.progress[-1]
                self.book.timeline.record(item, step.outcome, step.operation, operation=step.number)
            self._publish()

    def record_observation(self) -> None:
        if item := self.book.current:
            if item.progress and item.progress[-1].outcome == "acknowledged":
                step = item.progress[-1]
                self.book.timeline.record(item, "observed", step.operation, operation=step.number)
            item.observed()
            self._publish()

    def interrupt(
        self,
        state: Conversation,
        epoch: int,
        frame: Frame | None,
        *,
        manual: bool,
        speech_onset: bool = False,
        submission: Request | None = None,
    ) -> None:
        """Only carry an offer across its acceptance or a speech interruption across its final."""
        self._last_reply = ""
        if not submission or submission.local != ("accept_suggestion", ""):
            self._suggestion = None
        if not submission or submission.source != "speech":
            self._speech_interruption = None
        self._proposal = None
        self._routing = None
        current = self.book.current
        if manual and self._reviewing:
            self._reviewing.task.interrupt_at(epoch, frame, True)
        self._reviewing = None
        self.book.interrupt(state, epoch, frame, manual=manual)
        if speech_onset and current and current is self.book.interrupted:
            self._speech_interruption = current

    def preserve_pending(self, request: Request, *, control: bool) -> None:
        if not self._routing or not request.local:
            return
        command, argument = request.local
        if (command == "pause_task" and not argument) or (
            command == "new_task" and argument and len(request.text) <= 5000
        ):
            # Both commands set aside the pending goal before revocation cancels routing.
            pending, origin = self._routing
            self.book.begin(pending, origin).guidance_only = not control

    def end_turn(self) -> None:
        self._routing = None
        self._last_reply = ""
        self._speech_interruption = None
        self._proposal = None

    def record_reply(self, text: str) -> None:
        self._last_reply = text

    def shutdown(self, *, forget: bool) -> None:
        self.end_turn()
        self._suggestion = None
        self.book.stop_watches()
        self.book.automatic = False
        if forget:
            self.book.clear()

    def suggest(self, work: Work, text: str) -> None:
        work.ui.check_current()
        desktop = work.desktop
        if not work.settings.proactive or not surface(desktop.frame):
            return
        self._suggestion = (
            desktop.image_revision,
            desktop.control_revision,
            time.monotonic() + 30,
            text,
        )
        work.ui.reply(f"{text}\n/accept · Save as paused guidance", spoken=False)

    def prepare(self, work: Work, request: Request) -> Request | None:
        """Resolve explicit commitments before classification. Other inputs remain provisional."""
        work.ui.check_current()
        local = request.local
        desktop = work.desktop
        if local and local[0] == "accept_suggestion":
            hint, self._suggestion = self._suggestion, None
            if not (
                hint
                and work.settings.proactive
                and surface(desktop.frame)
                and hint[:2] == (desktop.image_revision, desktop.control_revision)
                and time.monotonic() < hint[2]
            ):
                work.ui.reply("No current suggestion for this view.", spoken=False)
                return None
            try:
                item = self.book.save_guidance(hint[3], desktop.frame)
            except Rejected as exc:
                work.ui.reply(str(exc), spoken=False)
                return None
            work.ui.reply(
                f"Saved guidance #{item.id}. Use /resume {item.id} to review it.", spoken=False
            )
            return None
        if local and local[0] == "new_task":
            if not local[1]:
                work.ui.reply("Use /new followed by an instruction.", spoken=False)
                return None
            try:
                item = self.book.insert(work.state, local[1], desktop.frame)
            except Rejected as exc:
                work.ui.reply(str(exc), spoken=False)
                return None
            item.guidance_only = not work.settings.control
            self._publish()
            return Request(local[1], request.source)
        if (
            request.source == "typed"
            and not local
            and not self.book.current
            and not self.book.interrupted
        ):
            self._routing = (request.text, desktop.frame)
        return request

    async def resume(self, work: Work, epoch: int, source: str, request: Resume) -> Continuation | None:
        self._reviewing = request
        try:
            return await lifecycle.resume(self.book, work, epoch, source, request)
        finally:
            if self._reviewing is request:
                self._reviewing = None

    async def admit(
        self, work: Work, epoch: int, request: Request, intent: str
    ) -> Start | Continuation | None:
        work.ui.check_current()
        self._routing = None
        interrupted, self._speech_interruption = self._speech_interruption, None
        if intent == "watch_task" and not visual_watches(work):
            work.ui.reply("Visual review is unavailable for watches.", spoken=False)
            return None
        current = self.book.current
        if intent == "clarify" and current and current.status == "waiting" and current.question:
            work.ui.reply(current.question["question"], spoken=False)
            work.ui.emit("question")
            return None
        if intent == "ignore" and interrupted and interrupted is self.book.interrupted:
            decision = lifecycle.offer(self.book, interrupted, "")
        else:
            try:
                named = None
                if (
                    not request.local
                    and request.source in {"speech", "typed"}
                    and intent
                    in {
                        "resume_task",
                        "handback_task",
                        "pause_task",
                        "cancel",
                        "revise_task",
                        "supplement_task",
                    }
                ):
                    with self.resolving(work, request, work.desktop.frame, reference=intent):
                        named = await resolve_task_reference(
                            work.models, self.book, request.text, intent
                        )
                    work.ui.check_current()
                revised = self.book.focus() if intent == "revise_task" else None
                previous = revised.spec.version if revised else None
                decision = admission.admit(
                    self.book,
                    work.state,
                    work.desktop.frame,
                    request,
                    intent,
                    proactive=work.settings.proactive,
                    control=work.settings.control,
                    named=named,
                )
                if revised and revised.spec.version != previous:
                    self._publish(revised=revised.id)
                elif request.local and intent == "queue_task":
                    # The host needs the new paused row before idle clears its submission.
                    self._publish()
            except Rejected as exc:
                work.ui.check_current()
                decision = str(exc)
        if isinstance(decision, str):
            work.ui.reply(decision, spoken=False)
            return None
        if isinstance(decision, Resume):
            return await self.resume(work, epoch, request.source, decision)
        if decision.task:
            decision.task.guidance_only |= not work.settings.control
            self._publish()
        return decision

    async def finish(self, work: Work, epoch: int, source: str) -> Continuation | None:
        work.ui.check_current()
        while parent := await lifecycle.finish(self.book, work):
            decision = lifecycle.offer(self.book, parent, self._last_reply)
            if isinstance(decision, str):
                work.ui.reply(decision, spoken=False)
                return None
            continuation = await self.resume(work, epoch, source, decision)
            if continuation:
                return continuation
            # A parent already satisfied on screen may itself have a parent.
            work.ui.check_current()
        return None

    def fail(self, work: Work, epoch: int, error: Exception) -> None:
        item = self.book.current
        if isinstance(error, StaleChecklist) or (item and item.resumed and isinstance(error, Rejected)):
            self.book.interrupt(work.state, epoch, work.desktop.frame, manual=False)
        else:
            self.book.finish(work.state, failed=True)

    def background(
        self, work: Work, epoch: int, frame: Frame, *, goals_only: bool = False
    ) -> Coroutine[Any, Any, ReviewResult] | None:
        pending = (
            self.book.pending_checks(epoch, frame, work.desktop.image_revision)
            if work.visual_decisions
            else []
        )
        if pending or (not goals_only and visual_watches(work) and self.book.watches(frame)):
            return review_pending(work, self.book, frame, pending, goals_only=goals_only)
        return None
