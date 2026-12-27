"""Single-writer session coordinator. All desktop effects cross the native approval boundary."""

import asyncio
import errno
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..adapters.desktop import NativeDesktop
from ..config import SERVICES, Config
from ..core.agent import execute, plan_steps
from ..core.intent import interruption
from ..core.ports import Policy, Voice
from ..core.scope import asks_for_instructions
from ..core.workflows.checklist import StaleChecklist, review_checklist
from ..core.workflows.context import Work
from ..domain import events
from ..domain.actions import Overlay
from ..domain.context import Conversation, Frame, Settings
from ..domain.decisions import LocalAudioError, Rejected, Uncertain
from ..domain.tasks import TASK_INTENTS, Task, TaskBook, surface
from .intent import Candidate, IntentCache
from .jobs import Jobs
from .observation import ObservationPolicy
from .playback import play
from .tasks import check_watches, command, manage, reconcile, spoken_task
from .voice import VoiceInput

# Bound the entire hold, including recognition and a potential reasoning fallback.
SPEECH_HOLD_SECONDS = 45


def describe(exc: BaseException) -> str:
    """Return operator-safe diagnostics without provider payloads or credentials."""
    if isinstance(exc, BaseExceptionGroup):
        return describe(exc.exceptions[0])
    if isinstance(exc, Rejected):
        return str(exc)
    if isinstance(exc, TimeoutError):
        return "Provider or desktop timeout"
    if isinstance(exc, OSError) and exc.errno in {errno.EHOSTUNREACH, errno.ENETUNREACH}:
        return "This process cannot reach the host. Check the network route and Local Network access."
    return f"{type(exc).__name__}. Check model settings and connectivity."


@dataclass(slots=True, repr=False)
class PendingQuestion:
    id: str
    started: bool = False
    final: str = ""


@dataclass(slots=True, repr=False)
class SpeechHold:
    changed: asyncio.Event
    working: bool
    speaking: bool
    deadline: asyncio.TimerHandle
    started: float
    workspace_changed: bool = False
    timer: asyncio.TimerHandle | None = None
    text: str = ""
    memory: str = ""
    vote: asyncio.Task[str] | None = None
    intent: Candidate | None = None
    committed: bool = False
    predicted_at: float | None = None


class SessionController:
    def __init__(
        self,
        policy: Policy,
        config: Config,
        voice: Voice,
        output: Callable[[dict], None],
        record: Callable[[str, float], None],
    ):
        self.models = policy
        self.cfg = config
        self.speech = voice
        self.output = output
        self.record = record
        self.epoch = self.turn = 0
        self.takeover_serial = 0
        self._closed = False
        self.settings: Settings | None = None
        self.state = Conversation()
        self.tasks = TaskBook()
        self._reviewing: Task | None = None
        self.task_updates = False
        self._task_proposal: str | None = None
        self._turn_reply = ""
        self._speech_interruption: Task | None = None
        self.scheduler = Jobs(self._finished)
        self.jobs = self.scheduler.active
        self._hold: SpeechHold | None = None
        self._output_ready = asyncio.Event()
        self._output_ready.set()
        self._muted = False
        self.desktop = NativeDesktop(
            self.emit,
            self.record,
            self.check_current,
            lambda: (
                self.active
                and self.settings.control
                and not (self.tasks.current and self.tasks.current.guidance_only)
            ),
            self._wait_for_output,
            observed=self._observed,
            check_action=self._check_resumed_action,
        )
        self.intents = IntentCache(
            policy,
            self.state,
            self.scheduler,
            record,
            config.asr.wire == "batch",
            self.desktop,
            self.tasks,
        )
        self.confirmation: PendingQuestion | None = None
        self._spoken_review: str | None = None
        self.microphone = VoiceInput(
            self.emit,
            self.record,
            self.intents,
            self._spoken_onset,
            self.submit,
            lambda: self.confirmation is not None or self._hold is not None,
            self._held_final,
            self._preview_speech,
        )
        self.last_activity = time.monotonic()
        self._session_deadline = 0.0
        self.first_output: float | None = None

    @property
    def active(self) -> bool:
        return self.settings is not None

    @property
    def listening(self) -> bool:
        return self.microphone.listening

    @property
    def frame(self) -> Frame | None:
        return self.desktop.frame

    @property
    def marks(self) -> dict[str, dict]:
        return self.state.marks

    @property
    def visual_watches(self) -> bool:
        return self.cfg.decision.images or getattr(self.models, "visual_watch_fallback", False) is True

    def _check_resumed_action(self, action: dict, reviewed: Frame) -> None:
        item = self.tasks.current
        if item and item.resumed:
            item.check_new_action(action, self.frame)
            if (
                self.desktop.modal_active
                or self.frame.controls_incomplete
                or self.frame.incomplete_seq != reviewed.incomplete_seq
                or (
                    reviewed.control_revision is not None
                    and reviewed.control_revision != self.desktop.control_revision
                )
                or self.desktop.image_revision > reviewed.seq
                or self.frame.surface_seq > reviewed.seq
            ):
                raise Rejected("The view changed before resumed input. Inspect before continuing.")

    def _observed(self) -> None:
        if self.tasks.current:
            self.tasks.current.observed()
            self._publish_tasks()

    def _publish_tasks(self, *, revised: int | None = None) -> None:
        if self.task_updates and self.active:
            self.emit(
                "tasks",
                automatic=self.tasks.automatic,
                **({"revised": revised} if revised is not None else {}),
                items=[t.snapshot() for t in reversed(self.tasks.records.values())],
            )

    def emit(self, event: str, **fields) -> None:
        if event == "action" and self.tasks.current:
            # Even a lost receipt leaves a possible effect. Never restore its authority.
            self.tasks.current.propose(fields["action"], bool(fields.get("approval")))
            self._task_proposal = fields["id"]
        if event == "pcm" and self.confirmation:
            fields["confirmation"] = self.confirmation.id
        if event in {"listening", "question", "reply"}:
            self.record(event, 1)
        if event == "overlay" and self.state.marks and self.frame:
            fields["window"] = self.frame.window
        self.output({"event": event, "epoch": self.epoch, "turn": self.turn, **fields})
        if event in {"action", "invalidate", "idle"}:
            self._publish_tasks()
        if self.first_output is not None and event in {"action", "reply", "overlay"}:
            elapsed = time.monotonic() - self.first_output
            self.first_output = None
            self.record("first_output_ms", elapsed * 1000)

    def ready(self) -> None:
        endpoints = {
            k: f"{getattr(self.cfg, k).model} · {getattr(self.cfg, k).base_url}" for k in SERVICES
        }
        missing = [
            k for k in SERVICES if getattr(self.cfg, k).needs_key and not getattr(self.cfg, k).key
        ]
        self.emit(
            "ready", endpoints=endpoints, missing=missing, minutes=self.cfg.runtime.session_minutes
        )

    def _finished(self, name: str, error: BaseException | None) -> None:
        if name == "intent":
            # A speculative error matters only if the transcript is committed.
            return
        if error and name == "interruption":
            self._interrupt_active()
        if error:
            self.record("job_error", 1)
            while isinstance(error, BaseExceptionGroup):
                error = error.exceptions[0]
            if isinstance(error, LocalAudioError):
                self.record("local_audio_exit", error.code)
            elif isinstance(error, OSError) and error.errno is not None and name in {"tts", "asr"}:
                self.record("audio_os_error", error.errno)
            if isinstance(error, Uncertain):
                self.record("uncertain", 1)
            elif isinstance(error, Rejected):
                self.record("rejected", 1)
            elif isinstance(error, TimeoutError):
                self.record("timeout", 1)
            if name == "tts":
                self.record("tts_error", 1)
            if name == "asr":
                self.record("mic_error", 1)
                self.emit("mic_error", message=describe(error))
                self.shutdown(False)
                return
            self.emit("error", message=f"{name} · {describe(error)}")
        if name == "work":
            self._close_question()
            self.record("work_done", 1)
            self._turn_reply = ""
            self.first_output = None
            if not self._hold:
                self.emit("idle")

    def check_current(self) -> None:
        if not self.active or asyncio.current_task() is not self.jobs.get("work"):
            raise asyncio.CancelledError

    def revoke(self, *, takeover: int = 0) -> None:
        self.confirmation = None
        self._spoken_review = None
        if "work" in self.jobs and not self.jobs["work"].done():
            self.record("work_cancelled", 1)
        self._task_proposal = None
        self._turn_reply = ""
        self._speech_interruption = None
        # An explicitly selected task can still be detached during visual review.
        if takeover and self._reviewing:
            self._reviewing.interrupt_at(self.epoch, self.frame, True)
        self._reviewing = None
        self.tasks.interrupt(self.state, self.epoch, self.frame, manual=bool(takeover))
        self.scheduler.cancel("work")
        self.scheduler.cancel("tts")
        self.scheduler.cancel("interruption")
        self._release_hold()
        self.turn += 1
        self.first_output = None
        self._muted = False
        self.desktop.revoke()
        self.emit("invalidate", **({"takeover": takeover} if takeover else {}))

    def _spoken_onset(self) -> None:
        # The writer is blocked on one exact receipt. A fresh utterance can
        # answer it without revoking that request or starting another planner.
        if self.confirmation and self.listening and self._waiting(self.confirmation.id):
            if not self.confirmation.final:
                self.confirmation.started = True
                self.scheduler.cancel("tts")
                self.emit("confirmation_onset", id=self.confirmation.id)
                self.record("speech_onset", 1)
                return
        self.record("speech_onset", 1)
        working = "work" in self.jobs and not self.jobs["work"].done()
        speaking = "tts" in self.jobs and not self.jobs["tts"].done()
        if (
            self.cfg.runtime.speech_interruption == "selective"
            and (working or speaking)
            and not self._hold
            and not self.confirmation
            and not self.state.clarification
            and not self.desktop.awaiting_evidence
        ):
            self._output_ready.clear()
            self._hold = SpeechHold(
                self.desktop.invalidated,
                working,
                speaking,
                asyncio.get_running_loop().call_later(SPEECH_HOLD_SECONDS, self._expire_hold),
                time.monotonic(),
            )
            return
        self._interrupt_active()

    async def _wait_for_output(self) -> None:
        # A second onset can arrive before a released waiter runs.
        while self._hold:
            await self._output_ready.wait()

    def _discard_preview(self, hold: SpeechHold) -> None:
        if hold.timer:
            hold.timer.cancel()
            hold.timer = None
        if hold.vote:
            hold.vote.cancel()
            hold.vote = None
            self.record("speech_prediction_discarded", 1)
        if hold.intent:
            hold.intent.prediction.cancel()
            hold.intent = None
            self.record("speech_intent_discarded", 1)
        hold.text = ""
        hold.predicted_at = None

    def _preview_speech(self, text: str) -> None:
        hold = self._hold
        if not hold or hold.committed or not self.cfg.runtime.interruption_prefetch:
            return
        if text and hold.text == text and hold.memory == self.state.memory[-500:]:
            return
        self._discard_preview(hold)
        if not text:
            return
        hold.text, hold.memory = text, self.state.memory[-500:]
        if self.intents.delay:
            hold.timer = asyncio.get_running_loop().call_later(
                self.intents.delay, self._begin_preview, hold
            )
        else:
            self._begin_preview(hold)

    def _begin_preview(self, hold: SpeechHold) -> None:
        hold.timer = None
        if hold is not self._hold or hold.committed:
            return
        hold.predicted_at = time.monotonic()
        hold.vote = self.scheduler.speculate(
            interruption(
                self.models, hold.text, hold.memory, working=hold.working, speaking=hold.speaking
            )
        )
        hold.intent = self.intents.preview(hold.text)
        self.record("speech_prediction_started", 1)

    def _release_hold(self) -> None:
        if self._hold:
            self._discard_preview(self._hold)
            self._hold.deadline.cancel()
            self.record("speech_hold_ms", (time.monotonic() - self._hold.started) * 1000)
            self._hold = None
            self._output_ready.set()

    def _expire_hold(self) -> None:
        self.microphone.supersede()
        self.record("speech_hold_timeout", 1)
        self._interrupt_active()
        self.emit("error", message="Speech interruption timed out. Please repeat.")

    def _held_final(self, text: str) -> bool:
        if not self._hold:
            return False
        if not text or len(text) > 5000:
            self._interrupt_active()
            if not text:
                self.emit("idle")
                return True
            return False
        hold = self._hold
        if hold.committed:
            return True
        hold.committed = True
        if hold.predicted_at is not None:
            self.record("speech_prediction_lead_ms", (time.monotonic() - hold.predicted_at) * 1000)
        if (
            hold.text != text
            or hold.memory != self.state.memory[-500:]
            or not hold.vote
            or (hold.vote.done() and (hold.vote.cancelled() or hold.vote.exception() is not None))
        ):
            self._discard_preview(hold)
        self.scheduler.start("interruption", self._resolve_interruption(hold, text))
        return True

    async def _resolve_interruption(self, hold: SpeechHold, text: str) -> None:
        started = time.monotonic()
        if hold.vote:
            self.record("speech_prediction_reused", 1)
            if hold.vote.done():
                self.record("speech_prediction_ready", 1)
            vote, hold.vote = hold.vote, None
            choice = await vote
        else:
            if self.cfg.runtime.interruption_prefetch:
                hold.intent = self.intents.preview(text)
            hold.memory = self.state.memory[-500:]
            choice = await interruption(
                self.models, text, hold.memory, working=hold.working, speaking=hold.speaking
            )
        if hold is not self._hold or asyncio.current_task() is not self.jobs.get("interruption"):
            return
        self.record("speech_decision_ms", (time.monotonic() - started) * 1000)
        self.record("speech_" + choice, 1)
        if choice == "interrupt":
            if hold.intent and not hold.workspace_changed and not hold.changed.is_set():
                self.intents.adopt(hold.intent)
                hold.intent = None
                self.record("speech_intent_adopted", 1)
            self._mark_interrupted()
            self.submit(text, "speech")
            return
        if (
            hold.changed.is_set()
            or hold.workspace_changed
            or self.state.clarification
            or hold.memory != self.state.memory[-500:]
        ):
            self.record("speech_hold_stale", 1)
            self._interrupt_active()
            self.emit("idle")
            return
        if choice == "mute":
            self._muted = True
            self.scheduler.cancel("tts")
        self._release_hold()
        if "work" in self.jobs:
            self.emit("status", message="Thinking…")
        else:
            self.emit("idle")

    def _interrupt_active(self) -> None:
        self._mark_interrupted()
        current = self.tasks.current
        self.revoke()
        if current and current is self.tasks.interrupted:
            self._speech_interruption = current

    def _mark_interrupted(self) -> None:
        # Freeze the context of a superseded turn before invalidating its jobs.
        # Input can already have landed while its receipt or visual response is still pending.
        active = any(name in self.jobs and not self.jobs[name].done() for name in ("work", "tts"))
        if active:
            self.state.interrupt(self.turn, awaiting_evidence=self.desktop.awaiting_evidence)
            for name in ("work", "tts"):
                if name in self.jobs and not self.jobs[name].done():
                    self.record("interrupted_" + name, 1)
            if self.desktop.pending:
                self.record("interrupted_review", 1)

    def _waiting(self, token: str) -> bool:
        pending = self.desktop.pending.get(token)
        return (
            pending is not None
            and not pending.future.done()
            and len(self.desktop.pending) == 1
            and "work" in self.jobs
            and not self.jobs["work"].done()
        )

    def _close_question(self) -> None:
        if self.confirmation:
            self.confirmation = None
            self.scheduler.cancel("tts")
            self.microphone.supersede()

    def _confirmation(self, msg: events.Confirmation) -> None:
        if msg.turn != self.turn or not self.settings.control or not self._waiting(msg.id):
            return
        held = self.confirmation
        if msg.phase == "ask":
            if held or self.microphone.busy:
                return
            self.confirmation = PendingQuestion(msg.id)
            self.scheduler.cancel("tts")
            # Re-arm recognition after clarification without speaking the proposal twice.
            if self.settings.voice and self._spoken_review != msg.id:
                self._spoken_review = msg.id
                self._speak(msg.question)
        elif held and held.id == msg.id:
            self._close_question()
            if msg.phase == "redirect" and held.final:
                # Preserve speech provenance. Only the committed user utterance
                # can be redirected, never text supplied by a desktop operation.
                self.submit(held.final, "speech")

    def shutdown(self, forget: bool = True) -> None:
        # Recheck on resume before a delayed expiry callback can run.
        forget = forget or time.monotonic() >= self._session_deadline
        if self.active:
            self.record("session_stop", 1)
        self.settings = None
        self.intents.cancel()
        self.revoke()
        # A pause releases every resource except the original conversation deadline.
        self.scheduler.cancel_all(keep=None if forget else "limit")
        self.microphone.reset()
        self.desktop.reset()
        self.tasks.stop_watches()
        self.tasks.automatic = False
        if forget:
            self._session_deadline = 0.0
            self.state.forget()
            self.tasks.clear()
        else:
            self.state.suspend()

    def _control(self, request: events.Control) -> None:
        if request.epoch <= self.epoch:
            return
        self.epoch = request.epoch
        self.shutdown(request.mode == "stop")
        if request.mode != "start":
            return
        self.settings = Settings.start(request)
        self.tasks.restore(request.saved)
        # Launch and public search are impossible with an empty app registry.
        # Window selection, voice intent and input authority remain independent.
        self.intents.route_applications = self.settings.continuous and bool(self.settings.applications)
        self.intents.applications = self.settings.applications
        self.takeover_serial = 0
        self.record("session_start", 1)
        self.last_activity = time.monotonic()
        self._session_deadline = self.last_activity + self.cfg.runtime.session_minutes * 60
        self.scheduler.start("limit", self.budget())
        if self.settings.proactive:
            self.scheduler.start("observe", self.observe())
        if request.mic:
            self.scheduler.start("asr", self.microphone.receive(self.speech))
        self.emit("idle")

    def accept(self, raw: dict | events.Message) -> None:
        if self._closed:
            raise RuntimeError("Session closed")
        msg = raw if isinstance(raw, events.Message) else events.MESSAGES.validate_python(raw)
        if isinstance(msg, events.Control):
            self._control(msg)
            return
        if msg.epoch != self.epoch or not self.active:
            return
        match msg:
            case events.Takeover():
                if msg.serial <= self.takeover_serial:
                    return
                self.takeover_serial = msg.serial
                self.state.insertion = None
                self.record("takeover", 1)
                self.intents.cancel()
                if "work" in self.jobs or self.desktop.awaiting_evidence:
                    self.state.interrupt(self.turn, awaiting_evidence=self.desktop.awaiting_evidence)
                # A physical input ends the delegation. Preserve an in-progress
                # utterance and the pending question so the user can redirect us.
                self.state.delegation = ""
                self.state.destination = ""
                self.state.task_window = None
                self.desktop.controls.clear()
                self.desktop.shortcut_scope = None
                self.desktop.service = None
                self.revoke(takeover=msg.serial)
                if self.state.marks:
                    self.overlay(Overlay(op="overlay", clear=True))
                self.emit("idle")
            case events.ViewChanged():
                self.state.insertion = None
                self.record("view_change", 1)
                self.intents.cancel()
                if self._hold or "work" in self.jobs or self.desktop.awaiting_evidence:
                    self.state.interrupt(self.turn, awaiting_evidence=self.desktop.awaiting_evidence)
                    self.revoke()
                    self.emit("idle")
                self.desktop.reset()
                self.state.delegation = ""
                self.state.destination = ""
                self.overlay(Overlay(op="overlay", clear=True))
            case events.Observation():
                prior = self.frame
                windows = self.desktop.windows
                self.desktop.observe(msg)
                if self._hold and self.desktop.windows != windows:
                    self._hold.workspace_changed = True
                if prior and not prior.same_surface(self.frame):
                    self.state.insertion = None
                    self.state.delegation = ""
                if prior and not prior.same_surface(self.frame) and self.state.marks:
                    # A sheet, new window or changed bounds invalidates old hit locations.
                    self.intents.cancel()
                    self.overlay(Overlay(op="overlay", clear=True))
            case events.Controls():
                self.desktop.labels(msg)
            case events.Receipt():
                if self.confirmation and msg.id == self.confirmation.id:
                    self._close_question()
                pending = self.desktop.pending.get(msg.id)
                if (
                    msg.id == self._task_proposal
                    and self.tasks.current
                    and pending is not None
                    and not pending.future.done()
                ):
                    self._task_proposal = None
                    self.tasks.current.acknowledge(
                        msg.result == "ok", not_delivered=pending.preflight(msg) is not None
                    )
                    self._publish_tasks()
                self.desktop.receive(msg)
            case events.Confirmation():
                self._confirmation(msg)
            case events.Submit():
                self.submit(msg.text, "typed")
            case events.Timing():
                if msg.turn is None or msg.turn == self.turn:
                    self.record(msg.name, msg.ms)
            case events.Cancel():
                self.microphone.supersede()
                self.revoke()
                self.state.forget()
                self.tasks.clear()
                self.overlay(Overlay(op="overlay", marks=[], clear=True))
                self.emit("idle")
            case events.Audio() if "asr" in self.jobs:
                try:
                    self.microphone.enqueue(msg.pcm)
                except asyncio.QueueFull:
                    self.emit("mic_error", message="Recognition backlogged. Restart the microphone.")
                    self.shutdown(False)

    def submit(self, text: str, source: str) -> None:
        if not self.active or not text.strip():
            return
        if source == "speech" and (held := self.confirmation):
            if (
                self.listening
                and held.started
                and not held.final
                and len(text) <= 5000
                and self._waiting(held.id)
            ):
                held.final = text
                self.emit("confirmation_text", id=held.id, text=text)
            return
        if source == "typed":
            self.microphone.supersede()
            if self.desktop.awaiting_evidence:
                self.state.interrupt(self.turn, awaiting_evidence=True)
        interrupted = self._speech_interruption if source == "speech" else None
        self.revoke()
        self._speech_interruption = interrupted
        self.last_activity = time.monotonic()
        if len(text) > 5000:
            self.emit("error", message="Instruction too long")
            return
        self.first_output = self.last_activity
        if self.frame and self.frame.controls_incomplete:
            self.record("form_scan_incomplete", 1)
        elif not self.desktop.controls:
            self.record("form_scan_empty", 1)
        if self.desktop.controls:
            roles = [c["role"] for c in self.desktop.controls]
            self.record("available_fields", roles.count("AXEmptyField"))
            self.record("insertion_fields", roles.count("AXInsertField"))
            self.record("available_buttons", roles.count("AXButton"))
            self.record("available_links", roles.count("AXLink"))
            self.record("search_results", roles.count("AXSearchResult"))
        if source == "speech":
            self.record("speech_commit", 1)
            if self.state.clarification:
                self.record("pending_answer", 1)
            # This event is private to the current client. Never write it to metrics.
            self.emit("utterance", text=text)
        self.emit("status", message="Thinking…")
        self.scheduler.start("work", self.run(text, source))

    def heard(self, event: str, text: str) -> None:
        if self.active:
            self.microphone.heard(event, text)

    def _work(self) -> Work:
        return Work(
            models=self.models,
            desktop=self.desktop,
            ui=self,
            state=self.state,
            settings=self.settings,
            visual_decisions=self.cfg.decision.images,
            instructions=self.cfg.runtime.instructions,
            max_steps=self.cfg.runtime.max_steps,
            submitted_at=self.first_output,
        )

    async def run(self, text: str, source: str) -> None:
        self.check_current()
        try:
            await self._run_turn(text, source)
            while True:
                self.check_current()
                item = self.tasks.current
                if (
                    item
                    and item.status == "running"
                    and item.checklist
                    and not item.incomplete
                    and not self.state.clarification
                ):
                    if await review_checklist(self._work(), item) != "done":
                        self.reply(
                            f"#{item.id} · Some results still need review. Use /tasks {item.id} for details.",
                            spoken=False,
                        )
                finished = self.tasks.finish(self.state, failed=False)
                if not finished or finished.status != "finished":
                    break
                parent = self.tasks.parent_of(finished)
                if not parent:
                    break
                if not await self._offer(parent, source):
                    break
        except Exception as error:
            if asyncio.current_task() is self.jobs.get("work"):
                item = self.tasks.current
                if isinstance(error, StaleChecklist) or (
                    item and item.resumed and isinstance(error, Rejected)
                ):
                    self.tasks.interrupt(self.state, self.epoch, self.frame, manual=False)
                else:
                    self.tasks.finish(self.state, failed=True)
            raise

    async def _offer(self, item: Task, source: str) -> bool:
        self.tasks.offered = item.id
        if self.tasks.automatic and not (item.handoff or item.needs_review or item.bookmark):
            return await self._resume(item, source, automatic=True)
        if item.needs_review:
            message = f"#{item.id} needs review. Inspect the result before giving a new instruction."
        else:
            message = f"Return to task #{item.id}? Use /resume {item.id}."
        self.reply(f"{self._turn_reply}\n\n{message}".strip(), spoken=False)
        return False

    async def _resume(
        self, item: Task, source: str, *, automatic=False, revision="", supplement="", answer=""
    ) -> bool:
        if item.needs_review:
            self.reply(
                f"#{item.id} needs review. Check the result before starting a fresh task with /new TEXT.",
                spoken=False,
            )
            return False
        try:
            if revision or supplement or answer:
                if not item.target or surface(self.frame) != item.target:
                    raise Rejected("Return to the original foreground window before updating this task.")
                item.amend(revision, supplement or answer)
                item.guidance_only |= not self.settings.control or asks_for_instructions(
                    revision or supplement or answer
                )
                if revision and not item.bookmark:
                    # Bind this turn's committed request even if review must wait for handback.
                    self._publish_tasks(revised=item.id)
                if item.handoff:
                    self.reply(
                        f"Updated #{item.id}. You have control. Use /resume {item.id} when ready.",
                        spoken=False,
                    )
                    return False
            self._reviewing = item
            try:
                result = await reconcile(self, item, automatic=automatic)
            finally:
                if asyncio.current_task() is self.jobs.get("work"):
                    self._reviewing = None
        except Rejected as exc:
            self.check_current()
            self.reply(str(exc), spoken=False)
            return False
        self.check_current()
        self.tasks.detach(self.state)
        self.tasks.offered = None
        self.tasks.current = item
        if item.bookmark:
            item.target = surface(self.frame)
        item.resumed = True
        item.guidance_only |= not self.settings.control or asks_for_instructions(item.goal)
        item.incomplete = False
        item.status = "running"
        self.state.memory = item.summary
        context = item.context()
        if item.held_answer:
            item.supplements = item.details
            answer, item.held_answer = item.held_answer, ""
        item.handoff = False
        if result == "done":
            self.reply(f"#{item.id} · The requested result is already visible.", spoken=False)
            return True
        self.state.clarification = item.question
        if item.question and not (revision or supplement or answer):
            item.status = "waiting"
            self.reply(item.question["question"], spoken=False)
            self.emit("question")
            return False
        # Never send an ignored utterance or a completed child's text as the parent's request.
        text = revision or supplement or answer or "Resume the paused task."
        self.state.spans.append({"turn": self.turn, "source": source, "text": text})
        self._publish_tasks()
        await plan_steps(
            replace(self._work(), task=item),
            text,
            source,
            guide=item.guidance_only,
            resumed_task=context,
        )
        return True

    def _begin_task(self, text: str) -> Task:
        if self.tasks.interrupted and self.tasks.interrupted.handoff:
            # Retain interruption evidence until a distinct new command actually starts.
            self.tasks.detach(self.state)
        return self.tasks.begin(text, self.frame)

    async def _run_turn(self, text: str, source: str) -> None:
        work = self._work()
        interrupted = self._speech_interruption
        self._speech_interruption = None
        local = command(text) if source == "typed" else None
        if local and local[0] == "new_task":
            if not local[1]:
                self.reply("Use /new followed by an instruction.", spoken=False)
                return
            inserted = self.tasks.insert(self.state, local[1], self.frame)
            inserted.guidance_only = not self.settings.control
            self._publish_tasks()
            text = local[1]
            local = None
        # A typed command can be paused while routing is still in flight.
        # Never create a task for speculative or ignored microphone input.
        held = self.tasks.interrupted
        if not (held and held.handoff and held.question):
            held = None
        if source == "typed" and not local and not self.tasks.current and not held:
            created = self._begin_task(text)
            created.guidance_only = not self.settings.control
            self._publish_tasks()
        started = time.monotonic()
        origin = self.frame
        awaiting_controls = not self.desktop.controls and not self.desktop.shortcut_scope
        if local:
            intent, route, direct = local[0], None, None
        else:
            intent, route, direct = await self.intents.resolve_turn(text, source)
            self.check_current()
        if (
            awaiting_controls
            and self.settings.continuous
            and route
            and route.choice == "ask"
            and origin
            and origin.foreground
            and origin.same_surface(self.frame)
            and route.entries == self.desktop.windows
            and (self.desktop.controls or self.desktop.shortcut_scope)
        ):
            # A cold scan finished during routing. Reconsider an unresolved
            # window once with the new evidence. Never redirect a bound turn.
            self.record("routing_refreshed", 1)
            intent, route, direct = await self.intents.resolve_turn(text, source)
            self.check_current()
            if not origin.same_surface(self.frame):
                raise Rejected("Window changed while identifying the task.")
        self.record("intent_ms", (time.monotonic() - started) * 1000)
        self.record(
            "intent_" + intent
            if intent
            in {"ignore", "stop", "content", "command", "launch", "navigate", "clarify", "cancel"}
            else "intent_other",
            1,
        )
        if intent in {"up", "down", "left", "right"} and (
            not origin
            or not origin.same_surface(self.frame)
            or (route and not route.frame.same_surface(origin))
        ):
            raise Rejected("Window changed before the move. No key was sent.")
        if intent == "ignore" and interrupted and interrupted is self.tasks.interrupted:
            await self._offer(interrupted, source)
            return
        named = None
        if source == "speech" and intent in {
            "resume_task",
            "handback_task",
            "pause_task",
            "cancel",
            "revise_task",
            "supplement_task",
        }:
            try:
                named = await spoken_task(self.models, self.tasks, text, intent)
            except Rejected as exc:
                self.check_current()
                self.reply(str(exc), spoken=False)
                return
            self.check_current()
        focus = self.tasks.current or self.tasks.interrupted
        if source == "proactive" or intent in {"ignore", "cancel", "stop"}:
            if intent == "cancel" and (item := named or focus):
                self.tasks.cancel(item, self.state)
                if item is not focus:
                    self.reply(item.label(), spoken=False)
                    return
            await execute(work, text, source, intent, route, direct=direct)
            return
        if intent in {"revise_task", "supplement_task", "handback_task"}:
            if named and named is not focus and intent != "handback_task":
                self.reply("That task is not active. Choose it with /resume NUMBER first.", spoken=False)
                return
            item = named or focus
            if not item and local:
                try:
                    item = self.tasks.select("")
                except Rejected as exc:
                    self.reply(str(exc), spoken=False)
                    return
            if local:
                text = local[1]
                if not text:
                    self.reply("Provide the correction or additional detail.", spoken=False)
                    return
            if not item or (intent == "handback_task" and not item.handoff):
                self.reply(
                    "Choose a paused task with /resume NUMBER or give a new instruction.", spoken=False
                )
                return
            await self._resume(
                item,
                source,
                revision=text if intent == "revise_task" else "",
                supplement=text if intent == "supplement_task" else "",
            )
            return
        if intent == "insert_task":
            item = self.tasks.insert(self.state, text, self.frame)
            intent, route, direct = "command", None, None
        elif local or intent in TASK_INTENTS:
            arg = local[1] if local else text if intent == "watch_task" else ""
            if named:
                arg = str(named.id)
            elif intent == "resume_task" and not arg and self.tasks.offered:
                arg = str(self.tasks.offered)
            try:
                result = manage(
                    self.tasks,
                    self.state,
                    self.frame,
                    intent,
                    arg,
                    self.settings.proactive,
                    self.visual_watches,
                )
            except Rejected as exc:
                result = str(exc)
            if isinstance(result, str):
                self.reply(result, spoken=False)
                return
            await self._resume(result, source)
            return
        elif held:
            # A reply to the operator's paused task is context only. Never let
            # a direct shortcut or a new task inherit its pending question.
            if not held.target or surface(self.frame) != held.target:
                self.reply("Return to the original foreground window before answering.", spoken=False)
                return
            if held.needs_review:
                self.reply(
                    f"#{held.id} needs review. Inspect the result before using /new TEXT.", spoken=False
                )
                return
            if intent != "clarify":
                held.held_answer = text
                held.guidance_only |= not self.settings.control or asks_for_instructions(text)
            self.reply(
                f"You have control. Use /resume {held.id} to continue or /new TEXT for a new task.",
                spoken=False,
            )
            return
        elif (
            self.tasks.current
            and self.tasks.current.status == "waiting"
            and (
                intent == "clarify"
                or self.tasks.current.resumed
                or self.tasks.current.checklist
                or self.tasks.current.verification_blocked
            )
        ):
            # A clarification cannot route a restored task through a direct desktop shortcut.
            if intent == "clarify":
                self.reply(self.tasks.current.question["question"], spoken=False)
                self.emit("question")
                return
            await self._resume(self.tasks.current, source, answer=text)
            return
        else:
            item = self._begin_task(text)
        item.guidance_only |= not self.settings.control
        work = replace(work, task=item)
        self._publish_tasks()
        await execute(work, text, source, intent, route, direct=direct)

    def overlay(self, action: Overlay) -> None:
        self.emit("overlay", marks=self.state.update(action))

    def reply(self, text: str, *, spoken: bool) -> None:
        self._turn_reply = text
        spoken = spoken and not self._muted
        self.emit("reply", text=text, spoken=spoken)
        if spoken:
            self._speak(text)

    def _speak(self, text: str) -> None:
        self.scheduler.start(
            "tts",
            play(
                self.speech,
                text,
                self.emit,
                self.record,
                lambda: self.active and asyncio.current_task() is self.jobs.get("tts"),
                self._wait_for_output,
            ),
        )

    async def budget(self) -> None:
        await asyncio.sleep(max(0, self._session_deadline - time.monotonic()))
        if asyncio.current_task() is not self.jobs.get("limit"):
            return
        if not self.active:
            self._session_deadline = 0.0
            self.state.forget()
            self.tasks.clear()
            return
        self.emit("pause", message="Session time limit reached")
        self.shutdown()

    async def observe(self) -> None:
        policy = ObservationPolicy(self.cfg.runtime.proactive_seconds)
        watch_serial = 0
        while True:
            await asyncio.sleep(min(0.15, policy.interval / 2))
            if watch_serial != self.tasks.watch_serial:
                watch_serial = self.tasks.watch_serial
                policy.last = None
            busy = (
                "work" in self.jobs
                or "tts" in self.jobs
                or self._hold is not None
                or self.microphone.busy
                or self.state.clarification is not None
            )
            if (
                self.frame
                and self.frame.foreground
                and policy.due(self.frame, time.monotonic(), self.last_activity, busy)
            ):
                if self.tasks.watches(self.frame):
                    self.scheduler.start("work", check_watches(self, self.frame))
                else:
                    self.scheduler.start("work", self.run("Offer guidance only if useful.", "proactive"))

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.shutdown()
        await self.scheduler.close()
