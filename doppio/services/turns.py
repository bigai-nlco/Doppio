"""Bind final semantic results to session-local evidence and serialize their effects."""

import asyncio
import re
from dataclasses import replace
from typing import TYPE_CHECKING

from ..core.agent import plan_steps
from ..core.evidence import Observation, reviewable
from ..core.memory import RecallContext, brief, reply_context
from ..core.ports import SemanticModel
from ..core.semantics import MODE_ROUTES, NUMBER_ROUTES, Clarify, explicit_number, normalize
from ..domain.decisions import Rejected, question
from ..domain.intents import READ, UPDATE, Interpretation, InvalidIntentFormat, Snapshot, Turn
from ..domain.tasks import TASK_INTENTS, surface
from .tasks import Request, Start, lifecycle
from .tasks.admission import Resume

if TYPE_CHECKING:
    from .session import SessionController


class Turns:
    def __init__(self, owner: "SessionController"):
        self.owner = owner
        self.reset()

    def clear_draft(self):
        self.pending: Clarify | None = None
        self.reference: Snapshot | None = None
        self.reference_surface = None
        self.dictating = False
        self.transcript = ""

    def reset(self):
        self.clear_draft()
        self.muted = False
        self.guidance = False

    def capture(self) -> Snapshot:
        s = self.owner
        stamp = Snapshot.capture(s.tasks, s.epoch, s.turn, s.state.clarification)
        ref = self.reference
        if ref and self.reference_surface == surface(s.frame) and ref.same_tasks(stamp):
            return replace(stamp, listed=ref.listed, recent=ref.recent)
        return stamp

    def remember(self, *, listed=False, target=None):
        """Remember a displayed order or a single established referent, never inferred recency."""
        if self.pending:
            return
        s = self.owner
        self.reference_surface = surface(s.frame)
        stamp = Snapshot.capture(s.tasks, s.epoch, s.turn, s.state.clarification, preview=True)
        self.reference = replace(
            stamp, listed=tuple(reversed(s.tasks.records)) if listed else (), recent=target
        )

    @property
    def supported(self):
        return isinstance(self.owner.models, SemanticModel)

    async def resolve(self, request: Request, route: str, stamp: Snapshot) -> Turn | None:
        s = self.owner
        s.check_current()
        if not stamp.compatible(self.capture()):
            raise Rejected("The task context changed. Please repeat the request.")
        # A plain spoken control has no verified referent yet, even if just
        # one task is live. Explicit #IDs and structured turns are bound below.
        if (
            request.source == "speech"
            and route
            in {"resume_task", "handback_task", "pause_task", "cancel", "revise_task", "supplement_task"}
            and not self.pending
        ):
            return None
        queued = route in {"queue_only", "queue_many"}
        multiple = route in {"compound", "queue_many"}
        if (queued or multiple) and not self.supported:
            raise Rejected("Structured scheduling unavailable.")
        task_route = route in {
            "pause_task",
            "resume_task",
            "cancel",
            "revise_task",
            "update_constraint",
            "supplement_task",
            "unclear_task",
            "handback_task",
            "stop",
        }
        ambiguous_focus = (
            len(stamp.entries) > 1
            or stamp.listed
            or (stamp.recent is not None and stamp.recent != stamp.focus)
        )
        rich = (
            queued
            or multiple
            or route in {"semantic", "separate_task"}
            or (task_route and ambiguous_focus)
            or (route in {"stop", "unclear_task"} and stamp.recent is not None)
        )
        if route == "stop" and re.search(r"#[0-9]+", request.text):
            rich = True
        if route == "update_constraint" and (stamp.focus is None or "#" in request.text):
            rich = True
        if not self.supported or not rich:
            single = normalize(route, request.text, stamp)
            if route in NUMBER_ROUTES:
                # An unavailable explicit number never redirects to focus.
                return single
            # Once a task is bound the same admission rules apply to both classifiers.
            # Leave ordinary app commands, native release and unbound legacy requests
            # on their existing paths (including their window and shortcut evidence).
            if (
                self.supported
                and single
                and not single.missing
                and (
                    route in TASK_INTENTS
                    or route in MODE_ROUTES
                    or route in {"update_constraint", "enqueue_one"}
                )
            ):
                return single
            return replace(single, legacy=route) if single else None
        pending = self.pending
        if pending and not pending.turn.snapshot.compatible(stamp):
            self.pending = None
            raise Rejected("Task choices changed. Please restate the request.")
        memory = s.state.memory_stamp
        evidence = stamp.context() | dict(
            utterance=request.text,
            source=request.source,
            dictating=self.dictating,
            guidance_only=self.guidance or not s.settings.control,
            has_foreground=bool(surface(s.frame)),
            proactive=s.settings.proactive,
            muted=self.muted,
            context=brief(s.state.memory),
            task_context=s.tasks.intent_context(),
            task_options=pending.options() if pending else None,
        )
        if stamp.recent:
            if stamp.recent == s.tasks.offered:
                evidence["return_offer"] = True
            evidence["recent_goal"] = next(
                (g[:500] for n, g, _ in stamp.entries if n == stamp.recent), None
            )
        if multiple:
            evidence["multiple"] = True
        if queued:
            evidence["queue_only"] = True
        if pending:
            evidence["question"] = pending.question()
        origin = surface(s.frame)
        surface_seq = s.frame.surface_seq if s.frame else None

        async def interpret(context: dict) -> Interpretation:
            if pending or self.dictating or queued:
                raw = await s.models.interpret_turn(context)
            else:
                # Only guard the model call. The validated reference and parse
                # paths below have their own rules for rejected amendments.
                with s.task_manager.resolving(s._work(), request, s.frame):
                    raw = await s.models.interpret_turn(context)
            s.check_current()
            if (
                self.pending is not pending
                or memory != s.state.memory_stamp
                or not stamp.compatible(self.capture())
                or surface(s.frame) != origin
                or (s.frame.surface_seq if s.frame else None) != surface_seq
            ):
                raise Rejected("The question or task selection changed. No changes made.")
            try:
                return Interpretation.parse(raw, request.text)
            except Rejected:
                # The surface and snapshot above are still current. Never apply
                # a partial amendment or use a rejected reference to pick a task.
                if not (pending or self.dictating or queued) and (
                    route in UPDATE or Interpretation.mentions_amendment(raw)
                ):
                    s.task_manager.hold_revision(s.frame, request.text)
                raise

        try:
            parsed = await interpret(evidence)
        except InvalidIntentFormat:
            # An invalid reference, schedule, quote or partial operation is never repaired.
            if stamp.entries or pending or s.state.clarification or self.dictating or multiple or queued:
                raise
            async with asyncio.timeout(4):
                parsed = await interpret(evidence | {"correct_intent_format": True})
        if any(i.kind == "stop_session" and re.search(r"#[0-9]+", i.text) for i in parsed.intents):
            return Turn(stamp, (), "needs_clarification")
        if route == "update_constraint" and not any(
            op.kind == "update_constraint" for op in parsed.intents
        ):
            # A second classifier may not silently turn a prohibition into a
            # pause, a read or a resume. Only the original local ID can inhibit work.
            s.task_manager.hold_revision(s.frame, request.text)
            raise Rejected("The restriction was not confirmed. Restate the full change.")
        if multiple and len(parsed.intents) < 2:
            if any(op.kind in UPDATE for op in parsed.intents):
                s.task_manager.hold_revision(s.frame, request.text)
            self.pending = None
            return Turn(stamp, (), "needs_clarification")
        if queued and any(i.kind != "create_task" or i.schedule != "queue" for i in parsed.intents):
            # A deferred-only vote cannot grant authority to start or modify work.
            self.pending = None
            return Turn(stamp, (), "needs_clarification")
        if (
            self.dictating
            and parsed.resolution == "resolved"
            and not (
                len(parsed.intents) == 1
                and (
                    parsed.intents[0].kind in {"dictate", "stop_session"}
                    or parsed.intents[0].mode == "end_dictation"
                )
            )
        ):
            raise Rejected("End dictation before issuing another command.")
        try:
            result = Turn.bind(parsed, stamp)
        except Rejected:
            if any(op.kind in UPDATE for op in parsed.intents):
                s.task_manager.hold_revision(s.frame, request.text)
            raise
        if any(
            entry.intent.kind in {"revise_task", "update_constraint"}
            and entry.target is None
            and explicit_number(entry.intent.text)
            for entry in result.intents
        ):
            # Never offer an unrelated row when a failed edit names one local ID.
            self.pending = None
            s.task_manager.hold_revision(s.frame, request.text)
            raise Rejected("Restate the change with a valid task number.")
        if parsed.resolution == "resolved" and any(i.kind == "stop_session" for i in parsed.intents):
            self.pending = None
            return Turn(
                stamp,
                tuple(e for e in result.intents if e.intent.kind == "stop_session")[:1],
                "resolved",
            )
        if pending and len(parsed.intents) == 1 and parsed.intents[0].kind == "answer":
            response = parsed.intents[0]
            if response.answer_type == "reject":
                self.pending = None
                return Turn(stamp, (), "no_request")
            if response.choice is None or parsed.resolution != "resolved":
                return pending.turn
            result = pending.select(response.choice, stamp)
            if not result.missing:
                self.pending = None
            return result
        if result.missing:
            if result.missing[0].candidates:
                self.pending = Clarify(parsed, result)
            else:
                self.pending = None
        elif result.intents and any(entry.intent.kind not in READ for entry in result.intents):
            self.pending = None
        return result

    def choose_number(self, request: Request, stamp: Snapshot) -> Turn | None:
        if self.pending and re.fullmatch(r"#[0-9]{1,12}", request.text.strip()):
            pending = self.pending
            if not pending.turn.snapshot.compatible(stamp):
                self.pending = None
                raise Rejected("Task choices changed. Please restate the request.")
            result = pending.select(int(request.text.strip()[1:]), stamp)
            if not result.missing:
                self.pending = None
            return result
        return None

    def mode(self, value: str):
        s = self.owner
        if value in {"mute", "mute_turn", "unmute"}:
            s.set_narration(value)
        elif value == "guide":
            self.guidance = True
        elif value == "takeover":
            s.task_manager.interrupt(s.state, s.epoch, s.frame, manual=True)
            s.state.delegation = ""
        elif value == "dictate":
            self.dictating = True
        elif value == "end_dictation":
            self.dictating = False
            if self.transcript:
                s.reply(self.transcript, spoken=False)
                self.transcript = ""
                return
        s.reply(f"Mode: {value}", spoken=False)

    async def read(self, work, text, source, route, form=None):
        """Run a read-only reply against an isolated copy. Only idle chat can commit."""
        s = self.owner
        s.check_current()
        compare = route == "screen_history"
        if compare:
            route = "screen_reply"
        stamp = self.capture()
        memory = s.state.memory_stamp
        if route == "reply_only" and self.supported and stamp.entries and not self.pending:
            # A task describes the requested state, never the current UI. Resolve
            # the evidence source without exposing task contents or pixels.
            frame = s.frame
            seen = Observation.capture(s.desktop, frame) if frame else None
            choice = await s.models.ask(
                {"current_request": text},
                {
                    "evidence_source": question(
                        "Which evidence does the question require? A no-input instruction does "
                        "not make a question about the current application answerable from memory.",
                        {
                            "visible": "Present selection, value, state or content of the shared foreground UI.",
                            "text": "Conversation, prior request, general knowledge or task requirements.",
                            "unclear": "The source is ambiguous or the user forbids viewing the screen.",
                        },
                    )
                },
            )
            s.check_current()
            if not stamp.compatible(self.capture()) or memory != s.state.memory_stamp:
                raise Rejected("The question changed. Please ask again.")
            if choice.get("evidence_source") == "unclear":
                raise Rejected("Clarify whether you mean the current view or an earlier request.")
            if choice.get("evidence_source") == "visible":
                if not seen or not seen.current(s.desktop):
                    raise Rejected("The current view changed. Please ask again.")
                route = "screen_reply"
        if route == "screen_reply" and not reviewable(s.desktop, s.frame):
            raise Rejected("A current foreground view is required to answer this question.")
        bound = s.tasks.current or s.tasks.interrupted
        idle = not (bound or s.state.clarification or self.pending)
        # A just-finished task stays the referent for one immediate follow-up only.
        scope = bound
        if idle and s.state.spans:
            last = s.tasks.records.get(s.state.last_task_id)
            if last and last.status == "finished" and last.target == surface(s.frame):
                scope = last
        binding = s.visual_binding()

        def view_key():
            return (
                (s.epoch, s.takeover_serial, surface(s.frame), s.frame.surface_seq) if s.frame else None
            )

        view = view_key()
        app = s.frame.app if surface(s.frame) else None
        context = (scope.spec.revision or scope.goal) if scope else ""
        selected = ()
        recall = None
        replies = []
        if (
            route in {"reply_only", "screen_reply"}
            and not self.pending
            and not self.dictating
            and (
                not scope
                or (scope.recallable and not scope.bookmark and scope.target == surface(s.frame))
            )
        ):
            recall = RecallContext.capture(s.tasks.timeline, scope, view=view)
            if s.saved_memory:
                selected = s.saved_memory.selection(app, text, context=context)
                recall.saved = s.saved_memory.project(selected)
            if route == "screen_reply":
                recall.compare = compare
                recall.visual = s.visual_memory
                recall.binding = binding
                recall.paint = s.desktop.image_revision
        state = reply_context(
            s.state,
            task_id=scope.id if scope else None,
            quote_request=text if route == "reply_only" else "",
            recall=recall,
        )

        if scope and (scope.target != surface(s.frame) or not scope.recallable or scope.bookmark):
            state.clear_memory()
        includes_screen_text = recall and any(e.view is not None for e in recall.events)

        def check_reply():
            if (
                memory != s.state.memory_stamp
                or not stamp.compatible(self.capture())
                or binding != s.visual_binding()
                or (includes_screen_text and view_key() != view)
                or (
                    recall
                    and recall.saved
                    and (
                        view_key() != view
                        or not s.saved_memory
                        or s.saved_memory.selection(app, text, context=context) != selected
                    )
                )
                or (scope and recall and (scope.spec != recall.spec or scope.target != surface(s.frame)))
            ):
                raise Rejected("The conversation changed during the reply.")

        success = await plan_steps(
            replace(work, state=state, published=replies.append),
            text,
            source,
            guide=True,
            intent=route,
            guide_form=form,
            check_reply=check_reply,
            recall=recall,
        )
        s.check_current()
        check_reply()
        # An answer derived from a view-bound reply inherits the same restriction.
        scoped = route == "screen_reply" or includes_screen_text
        if (
            success
            and replies
            and recall
            and idle
            and route == "reply_only"
            and source == "typed"
            and not scoped
        ):
            s.learn(text, [])
        if success and replies and recall and not recall.saved:
            screen = view if scoped else None
            s.tasks.timeline.record(scope, "request", text, view=screen)
            s.tasks.timeline.record(scope, "reply", replies[-1], view=screen)
            if idle and scoped:
                s.state.scoped_reply()
            elif idle:
                s.state.remember(s.turn, source, text)
                if not recall.used:
                    s.state.summarize(state.memory)
        return success

    def _hold_bound_revisions(self, turn: Turn) -> None:
        """An unresolved sibling clause cannot make an old goal safe to resume."""
        s = self.owner
        held = set(turn.held_revisions)
        for entry in turn.intents:
            if entry.intent.kind not in {"revise_task", "update_constraint"} or not entry.target:
                continue
            item = s.tasks.records.get(entry.target)
            if (
                item
                and not item.revision_pending
                and not item.queued
                and not item.bookmark
                and item.status in {"paused", "review", "running", "waiting"}
                and item.target
                and item.target == surface(s.frame)
            ):
                item.revision_pending = True
                held.add(item.id)
        if self.pending and self.pending.turn is turn and held != turn.held_revisions:
            # Only the holds changed. Keep the original referents and version
            # checks, so a subsequent external change still expires the choice.
            stamp = replace(turn.snapshot, signature=self.capture().signature)
            self.pending.turn = replace(turn, snapshot=stamp, held_revisions=frozenset(held))
            if self.reference and self.reference.same_tasks(turn.snapshot):
                self.reference = replace(self.reference, signature=stamp.signature)

    async def execute(self, work, request: Request, turn: Turn):
        s = self.owner
        s.check_current()
        if not turn.snapshot.compatible(self.capture()):
            raise Rejected("The task or question changed. Please repeat the request.")
        if turn.resolution == "no_request":
            return
        if turn.resolution == "needs_clarification":
            self._hold_bound_revisions(turn)
            s._publish_tasks(clarifying=bool(self.pending and turn.snapshot.turn == s.turn))
            question = (
                self.pending.question(local=True)
                if self.pending
                else "Please clarify the intended task or operation."
            )
            s.reply(question, spoken=False)
            s.emit("question")
            return
        try:
            batch = s.task_manager.admit_turn(work, turn)
        except Rejected:
            # Admission validates a copy. A rejected sibling must not discard a
            # verified restriction and leave the original goal executable.
            s.check_current()
            self._hold_bound_revisions(turn)
            s._publish_tasks()
            raise
        if not self.pending:
            self.reference = None
        # A request to suppress this turn also covers replies before a trailing mute clause.
        # Preflight the entire group before changing playback. Never enable sound early.
        if any(entry.intent.mode in {"mute_turn", "mute"} for entry in turn.intents):
            s.set_narration("mute_turn")
        return_to = None
        # The native side checks offsets against its own committed submission.
        # A clarification answer selects a clause but never supplies its text.
        origin = turn.snapshot.turn
        end = 0
        for n, entry in enumerate(turn.intents):
            start = end
            end += len(entry.intent.text.encode("utf-8"))
            # A later local operation can also cancel or resume a task. Hold it
            # behind the same interruption decision as the next desktop input.
            await s._wait_for_output()
            s.check_current()
            if surface(s.frame) != surface(batch.frame):
                raise Rejected("Window changed before the next request. Remaining operations stopped.")
            op = entry.intent
            k = op.kind
            if (
                entry.target
                or k not in READ | {"set_mode", "create_task"}
                or (k == "create_task" and op.schedule != "queue")
            ):
                return_to = None
            decision = batch.apply(entry)
            if k == "revise_task":
                s._publish_tasks(
                    revised=entry.target,
                    amendment={"id": entry.target, "turn": origin, "start": start, "end": end},
                )
            if isinstance(decision, str):
                s.reply(decision, spoken=False)
                queued = None
                if k == "create_task" and op.schedule == "queue" and batch.previous:
                    queued = {"id": batch.previous, "turn": origin, "start": start, "end": end}
                s._publish_tasks(queued=queued)
                if k == "query_tasks" and op.view in {None, "list"} and not entry.target:
                    self.remember(listed=True)
                elif len(turn.intents) == 1 and batch.previous and k != "cancel_task":
                    self.remember(target=batch.previous)
            elif isinstance(decision, Start):
                item = decision.task
                s.state.remember(s.turn, request.source, op.text, task_id=item.id)
                started = None
                if origin != s.turn or len(turn.intents) > 1:
                    started = {"id": item.id, "turn": origin, "start": start, "end": end}
                s._publish_tasks(started=started)
                if op.ask_first:
                    # No planner, desktop shortcut or permission can be attached to a question.
                    s.state.ask(op.text, op.ask_first, None)
                    s.reply(op.ask_first, spoken=s.settings.voice)
                    s.emit("question")
                    return
                # No shortcut chosen on a different or compound utterance can survive here.
                # Refresh mode settings for this clause, but share the tracker
                # checked by both intermediate and end-of-turn completion.
                await plan_steps(
                    replace(s._work(), task=item, workflow_use=work.workflow_use),
                    op.text,
                    request.source,
                    guide=item.guidance_only,
                )
                if not await self.completed(work, item, n, turn):
                    break
                if item.status == "finished":
                    return_to = s.tasks.parent_of(item)
            elif isinstance(decision, Resume):
                item = decision.task
                continuation = await s.task_manager.resume(s._work(), s.epoch, request.source, decision)
                if continuation:
                    await s._continue(continuation, request.source)
                elif s.tasks.current is not item:
                    if n + 1 < len(turn.intents):
                        s.reply("Remaining operations stopped. Resume needs review.", spoken=False)
                    break
                if not await self.completed(work, item, n, turn):
                    break
                if item.status == "finished":
                    return_to = s.tasks.parent_of(item)
            elif k == "set_mode":
                self.mode(op.mode)
            elif k in READ:
                route = {"reply": "reply_only", "ask_screen": "screen_reply", "guide": "guide"}[k]
                if k == "ask_screen" and op.scope == "recent":
                    route = "screen_history"
                success = await self.read(s._work(), op.text, request.source, route, op.form)
                if not success:
                    if n + 1 < len(turn.intents):
                        s.reply(
                            "Remaining operations stopped because the answer was incomplete.",
                            spoken=False,
                        )
                    break
            elif k == "dictate" and self.dictating:
                if len(self.transcript) + len(op.text) > 5000:
                    raise Rejected("Dictation is full. End dictation before adding more text.")
                self.transcript += op.text
                s.reply(self.transcript, spoken=False)
            elif k == "dictate":
                if not op.literal:
                    raise Rejected("Start dictation or quote the exact text to record.")
                s.reply(op.literal, spoken=False)
            elif k in {"answer", "stop_session"}:
                legacy = {"answer": "command", "stop_session": "stop"}[k]
                await s._dispatch_turn(s._work(), request, legacy, None, None)

        else:
            # A trailing reply or queue operation can outlive a finished detour.
            # Offer a manual return only after the entire group succeeded.
            if return_to and return_to.status in {"paused", "review"} and not s.tasks.current:
                s.reply(lifecycle.return_prompt(s.tasks, return_to, ""), spoken=False)
                self.remember(target=return_to.id)

    async def completed(self, work, item, n, turn):
        if n + 1 == len(turn.intents):
            return True
        s = self.owner
        await lifecycle.finish(s.tasks, work)
        s.check_current()
        if item.status != "finished":
            s.reply("Remaining operations stopped until this result is verified.", spoken=False)
            return False
        # Close the native binding before admitting another task in this turn.
        s._publish_tasks()
        return True
