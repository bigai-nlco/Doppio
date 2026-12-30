"""Single-writer session coordinator. All desktop effects cross the native approval boundary."""

import asyncio
import errno
import time
from collections.abc import Callable
from dataclasses import dataclass

from ..adapters.desktop import NativeDesktop
from ..config import SERVICES, Config
from ..core.agent import execute
from ..core.intent import interruption
from ..core.ports import ComputerUse, Policy, Voice
from ..core.workflows.computer import Batch, speculate
from ..core.workflows.context import Work
from ..core.workflows.feedback import status
from ..core.workflows.handback import assess, paused_intent
from ..domain import events
from ..domain.actions import Overlay
from ..domain.context import Conversation, Frame, Settings, WindowSubject
from ..domain.decisions import LocalAudioError, MissingTarget, Rejected, Uncertain
from ..domain.tasks import Task
from .intent import Candidate, IntentCache
from .jobs import Jobs
from .observation import ObservationPolicy
from .playback import play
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
class InputHold:
    changed: asyncio.Event
    working: bool
    speaking: bool
    deadline: asyncio.TimerHandle
    started: float
    can_pause: bool = False
    source: str = "speech"
    submission: int | None = None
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
        self.computer: ComputerUse | None = None
        self.cfg = config
        self.speech = voice
        self.output = output
        self.record = record
        self.epoch = self.turn = 0
        self.takeover_serial = 0
        self._closed = False
        self.settings: Settings | None = None
        self.state = Conversation()
        self.scheduler = Jobs(self._finished)
        self.jobs = self.scheduler.active
        self._hold: InputHold | None = None
        self._output_ready = asyncio.Event()
        self._output_ready.set()
        self._muted = False
        self.desktop = NativeDesktop(
            self.emit,
            self.record,
            self.check_current,
            lambda: self.active and self.settings.control,
            self._wait_for_output,
        )
        self.intents = IntentCache(
            policy, self.state, self.scheduler, record, config.asr.wire == "batch", self.desktop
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
        self._undispatched: tuple[str, str] | None = None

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

    def emit(self, event: str, **fields) -> None:
        if event in {"target_window", "action", "reply", "overlay", "question"}:
            self._undispatched = None
        if event == "pcm" and self.confirmation:
            fields["confirmation"] = self.confirmation.id
        if event in {"listening", "question", "reply"}:
            self.record(event, 1)
        if event == "overlay" and self.state.marks and self.frame:
            fields["window"] = self.frame.window
        self.output({"event": event, "epoch": self.epoch, "turn": self.turn, **fields})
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
            self._undispatched = None
            self._close_question()
            self.record("work_done", 1)
            self.first_output = None
            if not self._hold:
                self.emit("idle")

    def check_current(self) -> None:
        if not self.active or asyncio.current_task() is not self.jobs.get("work"):
            raise asyncio.CancelledError

    def revoke(
        self, *, takeover: int = 0, voice_commit: bool = False, submission: int | None = None
    ) -> None:
        self._undispatched = None
        self.confirmation = None
        self._spoken_review = None
        if "work" in self.jobs and not self.jobs["work"].done():
            self.record("work_cancelled", 1)
            self.state.tasks.end(self.turn, "interrupted", uncertain=self.desktop.awaiting_evidence)
        self.scheduler.cancel("work")
        self.scheduler.cancel("tts")
        self.scheduler.cancel("interruption")
        self._release_hold()
        self.turn += 1
        if takeover or self.state.selection and self.state.selection.turn + 1 != self.turn:
            self.state.selection = None
        self.first_output = None
        self._muted = False
        self.desktop.revoke()
        if submission is not None:
            self.emit("invalidate", submission=submission)
        elif voice_commit:
            self.emit("invalidate", voice_commit=True)
        else:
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
        if not self._try_hold("speech"):
            self._interrupt_active()

    def _try_hold(self, source: str, submission: int | None = None) -> bool:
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
            # Hold even the PCM already handed to the device. The hold owns
            # this turn only. Invalidation always drops the buffered tail.
            self.emit(
                "status",
                message="Listening…" if source == "speech" else "Thinking…",
                playback="hold",
                **({"submission": submission} if submission else {}),
            )
            self._hold = InputHold(
                self.desktop.invalidated,
                working,
                speaking,
                asyncio.get_running_loop().call_later(SPEECH_HOLD_SECONDS, self._expire_hold),
                time.monotonic(),
                source=source,
                can_pause=bool(self.state.tasks.active and self.state.tasks.active.surface),
                submission=submission,
            )
            return True
        return False

    async def _wait_for_output(self) -> None:
        # A second onset can arrive before a released waiter runs.
        while self._hold:
            await self._output_ready.wait()

    def _discard_preview(self, hold: InputHold) -> None:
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

    def _begin_preview(self, hold: InputHold) -> None:
        hold.timer = None
        if hold is not self._hold or hold.committed:
            return
        hold.predicted_at = time.monotonic()
        hold.vote = self.scheduler.speculate(
            interruption(
                self.models,
                hold.text,
                hold.memory,
                working=hold.working,
                speaking=hold.speaking,
                can_pause=hold.can_pause,
            )
        )
        hold.intent = self.intents.preview(hold.text)
        self.record("speech_prediction_started", 1)

    def _release_hold(self) -> None:
        if self._hold:
            self._discard_preview(self._hold)
            self._hold.deadline.cancel()
            self.record(self._hold.source + "_hold_ms", (time.monotonic() - self._hold.started) * 1000)
            self._hold = None
            self._output_ready.set()

    def _expire_hold(self) -> None:
        self.microphone.supersede()
        self.record(self._hold.source + "_hold_timeout", 1)
        self._interrupt_active()
        self.emit("error", message="Interruption decision timed out. Please repeat.")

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

    async def _resolve_interruption(self, hold: InputHold, text: str) -> None:
        started = time.monotonic()
        if hold.vote:
            self.record("speech_prediction_reused", 1)
            if hold.vote.done():
                self.record("speech_prediction_ready", 1)
            vote, hold.vote = hold.vote, None
            choice = await vote
        else:
            if hold.source == "speech" and self.cfg.runtime.interruption_prefetch:
                hold.intent = self.intents.preview(text)
            hold.memory = self.state.memory[-500:]
            choice = await interruption(
                self.models,
                text,
                hold.memory,
                working=hold.working,
                speaking=hold.speaking,
                source=hold.source,
                can_pause=hold.can_pause,
            )
        if hold is not self._hold or asyncio.current_task() is not self.jobs.get("interruption"):
            return
        self.record(hold.source + "_decision_ms", (time.monotonic() - started) * 1000)
        self.record(hold.source + "_" + choice, 1)
        if choice == "cancel":
            self.state.tasks.cancel_turn(self.turn, uncertain=self.desktop.awaiting_evidence)
            self.state.clarification = None
            self.state.viewport = None
            self.state.destination = ""
            self.revoke()
            self.state.insertion = self.state.selection = self.state.screen_answer = None
            self.state.memory = self.state.delegation = ""
            self.state.task_window = self.state.subject = None
            self.emit("release")
            self.emit("idle")
            return
        if choice == "pause":
            paused = self._pause_task()
            self.revoke()
            if paused:
                self.emit("status", message="Task paused")
            self.emit("idle")
            return
        if choice == "interrupt":
            if hold.intent and not hold.workspace_changed and not hold.changed.is_set():
                self.intents.adopt(hold.intent)
                hold.intent = None
                self.record("speech_intent_adopted", 1)
            self._mark_interrupted()
            self._commit(text, hold.source, hold.submission)
            return
        if (
            hold.changed.is_set()
            or hold.workspace_changed
            or self.state.clarification
            or hold.memory != self.state.memory[-500:]
        ):
            self.record(hold.source + "_hold_stale", 1)
            self._interrupt_active()
            self.emit("idle")
            return
        if choice == "mute":
            self._muted = True
            self.scheduler.cancel("tts")
        self._release_hold()
        self.emit("status", message="Thinking…", playback="discard" if choice == "mute" else "resume")
        if "work" not in self.jobs:
            self.emit("idle")

    def _pause_task(self) -> bool:
        if self.state.tasks.pause(self.turn, uncertain=self.desktop.awaiting_evidence):
            self.state.insertion = self.state.selection = self.state.screen_answer = None
            self.state.delegation = self.state.memory = ""
            self.state.task_window = self.state.subject = None
            return True
        return False

    def _interrupt_active(self) -> None:
        self._mark_interrupted()
        self.revoke()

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
            and not pending.done()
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
        if forget:
            self._session_deadline = 0.0
            self.state.forget()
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
        self.state.preferences = tuple(
            v[:320] for v in (self.cfg.runtime.instructions, self.settings.instructions) if v
        )
        # Launch and public search are impossible with an empty app registry.
        # Window selection, voice intent and input authority remain independent.
        self.intents.route_applications = self.settings.continuous and bool(self.settings.applications)
        self.intents.continuous_windows = self.settings.continuous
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
                if not self.desktop.awaiting_evidence:
                    self._pause_task()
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
                self.state.selection = None
                self.state.insertion = None
                self.record("view_change", 1)
                self.intents.cancel()
                # Only a wholly undispatched instruction may survive one geometry
                # change. Revoke all prior pixels, controls and speculative votes.
                pending = self._undispatched
                origin = self.frame
                entry = next(
                    (
                        e
                        for e in self.desktop.windows
                        if origin and e.key == origin.target and e.reference
                    ),
                    None,
                )
                if (
                    pending
                    and entry
                    and "work" in self.jobs
                    and not self._hold
                    and not self.desktop.awaiting_evidence
                    and not self.confirmation
                ):
                    self._undispatched = None
                    self.scheduler.cancel("work")
                    if self.state.spans and self.state.spans[-1]["turn"] == self.turn:
                        self.state.spans.pop()
                    self.scheduler.start(
                        "work", self._resume_window(*pending, WindowSubject(entry, time.monotonic() + 1))
                    )
                elif self._hold or "work" in self.jobs or self.desktop.awaiting_evidence:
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
                    self.state.selection = None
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
                self.desktop.receive(msg)
            case events.Confirmation():
                self._confirmation(msg)
            case events.Submit():
                self.submit(msg.text, "typed", msg.submission)
            case events.Timing():
                if msg.turn is None or msg.turn == self.turn:
                    self.record(msg.name, msg.ms)
            case events.Cancel():
                self.microphone.supersede()
                self.revoke()
                self.state.forget()
                self.overlay(Overlay(op="overlay", marks=[], clear=True))
                self.emit("idle")
            case events.Audio() if "asr" in self.jobs:
                try:
                    self.microphone.enqueue(msg.pcm)
                except asyncio.QueueFull:
                    self.emit("mic_error", message="Recognition backlogged. Restart the microphone.")
                    self.shutdown(False)

    def submit(self, text: str, source: str, submission: int | None = None) -> None:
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
            if len(text) <= 5000 and self._try_hold(source, submission):
                self._held_final(text)
                return
            if self.desktop.awaiting_evidence:
                self.state.interrupt(self.turn, awaiting_evidence=True)
        self._commit(text, source, submission)

    def _commit(self, text: str, source: str, submission: int | None) -> None:
        boundary = self.microphone.boundary if source == "speech" else None
        self.microphone.boundary = None
        self.revoke(voice_commit=boundary is not None, submission=submission)
        self.last_activity = time.monotonic()
        if len(text) > 5000:
            self.emit("error", message="Instruction too long")
            return
        self.first_output = self.last_activity
        if self.frame and self.frame.controls_incomplete:
            self.record("form_scan_incomplete", 1)
            if self.frame.document_focus:
                self.record("document_focused", 1)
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
        timing = {}
        if boundary is not None:
            timing["voice_elapsed_ms"] = int((self.last_activity - boundary) * 1000)
        self.emit("status", message="Thinking…", **timing)
        if self.settings.continuous and source in {"speech", "typed"}:
            self._undispatched = (text, source)
        self.scheduler.start("work", self.run(text, source))

    def heard(self, event: str, text: str) -> None:
        if self.active:
            self.microphone.heard(event, text)

    async def _resume_window(self, text: str, source: str, previous: WindowSubject) -> None:
        same = False
        try:
            async with asyncio.timeout_at(previous.expires):
                current = await self.desktop.next_frame(-1)
                if (
                    current.image
                    and current.target
                    and current.foreground == previous.entry.front
                    and previous.resolve(self.desktop.windows) == current.target
                ):
                    await self.desktop.visible_controls(budget=0.25)
                    same = current.same_surface(self.frame) and self.frame.surface_seq <= current.seq
        except TimeoutError:
            pass
        self.check_current()
        if same:
            self.record("routing_refreshed", 1)
            await self.run(text, source)
        else:
            status(self._work(), text)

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
            computer=self.computer,
        )

    async def _resume_task(self, work: Work, task: Task, source: str) -> None:
        tasks = self.state.tasks
        origin = self.frame
        if not origin or task.uncertain or not task.resumable or self.state.clarification:
            raise MissingTarget("Cannot verify the remaining work. Task stays paused.")
        await self.desktop.next_frame(origin.seq, origin.window, require_scan=True)
        self.check_current()
        frame = self.frame
        if not frame or not task.matches(frame):
            raise MissingTarget("The original document is unavailable. Task stays paused.")
        result = await assess(work, task, frame)
        if result not in {"done", "remaining"} or tasks.paused is not task:
            raise MissingTarget("Cannot verify progress. Task stays paused.")
        turn = self.turn
        tasks.resume(task, turn)
        if result == "done":
            tasks.end(turn, "done")
            self.emit("status", message="Task already complete")
            return
        # Start a fresh plan without old routes, speculative batches or field proofs.
        self.state.selection = self.state.insertion = self.state.screen_answer = None
        self.state.memory = self.state.delegation = ""
        self.state.remember_window(frame, self.desktop.windows)
        try:
            await execute(work, task.request, source, "command")
        finally:
            if tasks.active is task and task.turn == turn:
                span = (
                    self.state.spans[-1]
                    if self.state.spans and self.state.spans[-1]["turn"] == turn
                    else {}
                )
                if span.get("outcome") == "done":
                    tasks.end(turn, "done")
                else:
                    tasks.pause(turn, uncertain=bool(span.get("unconfirmed_operation")))

    async def run(self, text: str, source: str) -> None:
        self.check_current()
        work = self._work()
        if source in {"typed", "speech"} and (paused := self.state.tasks.paused):
            self._undispatched = None
            try:
                choice = await paused_intent(work, paused, text)
                self.check_current()
            except (Exception, asyncio.CancelledError):
                # An unresolved instruction may have withdrawn an earlier requirement.
                paused.resumable = False
                raise
            if self.state.tasks.paused is not paused:
                return
            if choice == "resume":
                await self._resume_task(work, paused, source)
                return
            if choice == "cancel":
                self.state.tasks.cancel_paused()
                self.emit("release")
                return
            if choice == "stop":
                self.emit("pause", message="Stopped")
                self.shutdown()
                return
            if choice == "hold":
                self.emit("status", message="Task paused")
                return
            if choice != "new":
                paused.resumable = False
                self.emit(
                    "status", message="Task paused. Cancel it and give the updated request in full."
                )
                return
        async with speculate(work, text, source) as candidate:
            await self._route(work, text, source, candidate)

    async def _route(self, work: Work, text: str, source: str, candidate: Batch | None) -> None:
        started = time.monotonic()
        origin = self.frame
        awaiting_controls = not self.desktop.controls and not self.desktop.shortcut_scope
        intent, route, direct, look_back = await self.intents.resolve_routing(text, source)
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
            guidance = intent == "guide"
            intent, route, direct, look_back = await self.intents.resolve_routing(text, source)
            self.check_current()
            if not origin.same_surface(self.frame):
                raise Rejected("Window changed while identifying the task.")
            # The scan may resolve the window, never grant input for the same request.
            if guidance and intent in {"command", "launch", "navigate"}:
                intent, direct = "guide", None
        self.record("intent_ms", (time.monotonic() - started) * 1000)
        self.record(
            "intent_" + intent
            if intent
            in {
                "ignore",
                "stop",
                "content",
                "command",
                "read",
                "chat",
                "guide",
                "launch",
                "navigate",
                "clarify",
                "cancel",
            }
            else "intent_other",
            1,
        )
        if intent in {"up", "down", "left", "right"} and (
            not origin
            or not origin.same_surface(self.frame)
            or (route and not route.frame.same_surface(origin))
        ):
            raise Rejected("Window changed before the move. No key was sent.")
        if candidate:
            if (
                intent == "command"
                and route
                and route.choice not in {"none", "ask", ""}
                and route.choice == route.routing_context()["front_choice"]
                and not (route.page_intent or route.document_intent or route.operation)
                and not (direct and direct.action)
                and look_back == "new"
                and candidate.matches(work)
            ):
                self.record("stream_adopted", 1)
            else:
                self.record("stream_abandoned", 1)
                await candidate.close()
                candidate = None
        track = (
            self.computer
            and self.settings.continuous
            and source in {"typed", "speech"}
            and intent
            in {"command", "chat", "read", "guide", "navigate", "launch", "clarify", "content"}
        )
        turn = self.turn
        if track:
            tasks = self.state.tasks
            tasks.start(turn, text, look_back, self.state.clarification)
            if tasks.referenced:
                self.record("task_recalled", 1)
            if intent != "content":
                self.state.memory = ""
        try:
            await execute(work, text, source, intent, route, direct=direct, candidate=candidate)
        finally:
            if track and tasks.active and tasks.active.turn == turn:
                span = (
                    self.state.spans[-1]
                    if self.state.spans and self.state.spans[-1]["turn"] == turn
                    else {}
                )
                uncertain = bool(span.get("unconfirmed_operation"))
                result = (
                    "uncertain"
                    if uncertain
                    else "awaiting_details"
                    if self.state.clarification
                    else span.get("outcome", "blocked")
                )
                tasks.end(turn, result, uncertain=uncertain, reply=span.get("reply", ""))

    def overlay(self, action: Overlay) -> None:
        self.emit("overlay", marks=self.state.update(action))

    def reply(self, text: str, *, spoken: bool, read_window: str | None = None) -> None:
        spoken = spoken and not self._muted
        self.emit(
            "reply", text=text, spoken=spoken, **({"read_window": read_window} if read_window else {})
        )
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
            return
        self.emit("pause", message="Session time limit reached")
        self.shutdown()

    async def observe(self) -> None:
        policy = ObservationPolicy(self.cfg.runtime.proactive_seconds)
        while True:
            await asyncio.sleep(min(0.15, policy.interval / 2))
            busy = (
                "work" in self.jobs
                or "tts" in self.jobs
                or self._hold is not None
                or self.microphone.busy
                or self.state.tasks.paused is not None
                or self.state.clarification is not None
            )
            if (
                self.frame
                and self.frame.foreground
                and policy.due(self.frame, time.monotonic(), self.last_activity, busy)
            ):
                self.scheduler.start("work", self.run("Offer guidance only if useful.", "proactive"))

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.shutdown()
        await self.scheduler.close()
