"""Single-writer session coordinator. All desktop effects cross the native approval boundary."""

import asyncio
import errno
import time
from collections.abc import Callable
from dataclasses import dataclass, replace

from ..adapters.desktop import NativeDesktop
from ..config import SERVICES, Config
from ..core.agent import execute, plan_steps
from ..core.attention import Attention, attend, speech_attention
from ..core.intent import interruption, interruption_query
from ..core.ports import MemoryExtractor, Policy, Voice
from ..core.saved_memory import SavedMemory, verified_phases
from ..core.workflows.context import Work
from ..core.workflows.visual_memory import VisualWindow
from ..domain import events
from ..domain.actions import Overlay
from ..domain.context import Conversation, Frame, Settings
from ..domain.decisions import LocalAudioError, Rejected, Uncertain
from ..domain.intents import Interruption, Snapshot
from ..domain.memory import MemoryStamp
from ..domain.perception import SceneRevision, SceneSnapshot
from ..domain.saved_memory import Phase
from ..domain.tasks import TaskBook, surface
from .intent import Candidate, IntentCache
from .jobs import Jobs
from .observation import ObservationPolicy
from .playback import play
from .tasks import Continuation, Request, Start, TaskManager
from .tasks.monitoring import ReviewResult
from .turns import Turns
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
class InteractionHold:
    changed: asyncio.Event
    working: bool
    speaking: bool
    deadline: asyncio.TimerHandle
    started: float
    source: str
    snapshot: Snapshot
    goal: str
    workspace_changed: bool = False
    timer: asyncio.TimerHandle | None = None
    text: str = ""
    memory: MemoryStamp = MemoryStamp(0, "")
    vote: asyncio.Task[Interruption] | None = None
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
        saved_memory: SavedMemory | None = None,
    ):
        self.saved_memory = saved_memory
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
        self.task_updates = False
        self.task_manager = TaskManager(self._publish_tasks)
        self.scheduler = Jobs(self._finished)
        self.jobs = self.scheduler.active
        self._hold: InteractionHold | None = None
        self._output_ready = asyncio.Event()
        self._output_ready.set()
        self._speech_start: SceneRevision | None = None
        self._turn_attention: Attention | None = None
        self._muted = False
        self.turns = Turns(self)
        self.visual_memory = VisualWindow()
        self.desktop = NativeDesktop(
            self.emit,
            self.record,
            self.check_current,
            lambda: (
                self.active
                and self.settings.control
                and not self.task_manager.guidance_only
                and not self.turns.guidance
            ),
            self._wait_for_output,
            observed=self.task_manager.record_observation,
            check_action=self.task_manager.check_action,
        )
        self.intents = IntentCache(
            policy,
            self.state,
            self.scheduler,
            record,
            config.asr.wire == "batch",
            self.desktop.perception,
            self.tasks,
            saved_memory=saved_memory,
        )
        self.confirmation: PendingQuestion | None = None
        self._spoken_review: str | None = None
        self.microphone = VoiceInput(
            self.emit,
            self.record,
            self.intents,
            self._spoken_onset,
            self.submit,
            lambda: (
                self.confirmation is not None
                or self._hold is not None
                or self.turns.pending is not None
                or self.turns.dictating
            ),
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
    def tasks(self) -> TaskBook:
        """The session's task book, also used for read-only intent context."""
        return self.task_manager.book

    def visual_binding(self) -> tuple:
        task = self.tasks.current or self.tasks.interrupted
        return (
            self.epoch,
            self.tasks.generation,
            task.id if task else None,
            task.spec.version if task else 0,
        )

    def _publish_tasks(
        self,
        *,
        revised: int | None = None,
        resumed: int | None = None,
        queued: dict[str, int] | None = None,
        started: dict[str, int] | None = None,
        amendment: dict[str, int] | None = None,
        clarifying: bool = False,
    ) -> None:
        if self.visual_memory.binding and self.visual_memory.binding != self.visual_binding():
            self.visual_memory.clear()
        if self.task_updates and self.active:
            snapshot = self.task_manager.snapshot()
            self.emit(
                "tasks",
                automatic=snapshot["automatic"],
                items=snapshot["items"],
                **({"revised": revised} if revised is not None else {}),
                **({"resumed": resumed} if resumed is not None else {}),
                **({"queued": queued} if queued is not None else {}),
                **({"started": started} if started is not None else {}),
                **({"amendment": amendment} if amendment is not None else {}),
                **({"clarifying": True} if clarifying else {}),
            )

    def emit(self, event: str, **fields) -> None:
        if event == "action":
            self.task_manager.record_proposal(
                fields["id"], fields["action"], bool(fields.get("approval"))
            )
            action = fields["action"]
            task = self.tasks.current
            if (
                self.task_updates
                and task
                and task.resumed
                and not task.bookmark
                and action["op"] == "select_text"
                and task.revision
                and action["text"] not in task.revision
            ):
                fields["literal_task"] = task.id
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
        if name in {"intent", "learn"}:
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
            self.task_manager.end_turn()
            self._close_question()
            self.record("work_done", 1)
            self.first_output = None
            if not self._hold:
                self.emit("idle")

    def check_current(self) -> None:
        if not self.active or asyncio.current_task() is not self.jobs.get("work"):
            raise asyncio.CancelledError

    def revoke(
        self, *, takeover: int = 0, speech_onset: bool = False, submission: Request | None = None
    ) -> None:
        if submission is None and not speech_onset:
            self.turns.pending = None
            self.turns.reference = None
        self.confirmation = None
        self._spoken_review = None
        self._speech_start = None
        self._turn_attention = None
        if "work" in self.jobs and not self.jobs["work"].done():
            self.record("work_cancelled", 1)
        self.task_manager.interrupt(
            self.state,
            self.epoch,
            self.frame,
            manual=bool(takeover),
            speech_onset=speech_onset,
            submission=submission,
        )
        self.scheduler.cancel("learn")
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
        self._begin_speech()
        scene = self.desktop.perception.snapshot()
        self._speech_start = (
            scene.revision if scene and scene.frame.foreground and not self.confirmation else None
        )

    def _begin_speech(self) -> None:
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
        if not self._begin_hold("speech"):
            self._interrupt_active()

    def _begin_hold(self, source: str) -> bool:
        working = "work" in self.jobs and not self.jobs["work"].done()
        speaking = "tts" in self.jobs and not self.jobs["tts"].done()
        current = self.tasks.current
        goal = (
            current.goal
            if working and current and current.status == "running" and self.turns.supported
            else ""
        )
        if (
            self._hold
            or self.confirmation
            or self.state.clarification
            or self.desktop.awaiting_evidence
            or self.turns.dictating
            or self.turns.pending
            or self.state.delegation
            or (
                source == "speech"
                and (self.cfg.runtime.speech_interruption != "selective" or not (working or speaking))
            )
            or (source == "typed" and not goal)
        ):
            return False
        self._output_ready.clear()
        self._hold = InteractionHold(
            self.desktop.invalidated,
            working,
            speaking,
            asyncio.get_running_loop().call_later(
                SPEECH_HOLD_SECONDS if source == "speech" else 2.5, self._expire_hold
            ),
            time.monotonic(),
            source,
            self.turns.capture(),
            goal,
        )
        return True

    def _advance_aside(self) -> None:
        # The native bar holds typed submissions until a newer turn arrives.
        # Retain the existing request for scope checks, never the question.
        self.turn += 1
        self.scheduler.cancel("tts")
        self.emit("invalidate", aside=True)

    async def _interaction_vote(self, hold: InteractionHold, text: str) -> Interruption:
        return await interruption(
            self.models,
            text,
            hold.memory.summary,
            working=hold.working,
            speaking=hold.speaking,
            goal=hold.goal,
            source=hold.source,
        )

    async def _wait_for_output(self) -> None:
        # A second onset can arrive before a released waiter runs.
        while self._hold:
            await self._output_ready.wait()

    def _discard_preview(self, hold: InteractionHold) -> None:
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
        if (
            not hold
            or hold.source != "speech"
            or hold.committed
            or not self.cfg.runtime.interruption_prefetch
        ):
            return
        if text and hold.text == text and hold.memory == self.state.memory_stamp:
            return
        self._discard_preview(hold)
        if not text or not self.intents.can_preview():
            return
        hold.text, hold.memory = text, self.state.memory_stamp
        if self.intents.delay:
            hold.timer = asyncio.get_running_loop().call_later(
                self.intents.preview_delay(), self._begin_preview, hold
            )
        else:
            self._begin_preview(hold)

    def _begin_preview(self, hold: InteractionHold) -> None:
        hold.timer = None
        if hold is not self._hold or hold.committed:
            return
        hold.predicted_at = time.monotonic()
        self.intents.speculations += 1
        self._predict_pair(hold, hold.text)
        self.record("speech_prediction_started", 1)

    def _predict_pair(self, hold: InteractionHold, text: str) -> None:
        if not self.cfg.runtime.interruption_joint:
            hold.vote = self.scheduler.speculate(self._interaction_vote(hold, text))
            hold.intent = self.intents.preview(text)
            return
        query = interruption_query(
            text, hold.memory.summary, working=hold.working, speaking=hold.speaking, goal=hold.goal
        )
        candidate = self.intents.preview(text, joint=query)

        async def joint_vote():
            await candidate.prediction
            if query.choice is None:
                raise Uncertain("Missing interruption decision")
            return query.choice

        hold.intent = candidate
        hold.vote = self.scheduler.speculate(joint_vote())
        self.record("speech_joint", 1)

    def _release_hold(self) -> None:
        if self._hold:
            self._discard_preview(self._hold)
            self._hold.deadline.cancel()
            if self._hold.source == "speech":
                self.record("speech_hold_ms", (time.monotonic() - self._hold.started) * 1000)
            self._hold = None
            self._output_ready.set()

    def _expire_hold(self) -> None:
        self.microphone.supersede()
        if self._hold and self._hold.source == "speech":
            self.record("speech_hold_timeout", 1)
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
            or hold.memory != self.state.memory_stamp
            or not hold.vote
            or (hold.vote.done() and (hold.vote.cancelled() or hold.vote.exception() is not None))
        ):
            self._discard_preview(hold)
        self.scheduler.start("interruption", self._resolve_interruption(hold, text))
        return True

    async def _resolve_interruption(self, hold: InteractionHold, text: str) -> None:
        started = time.monotonic()
        if hold.vote:
            self.record("speech_prediction_reused", 1)
            if hold.vote.done():
                self.record("speech_prediction_ready", 1)
            if hold.intent:
                hold.intent.committed.set()
            vote, hold.vote = hold.vote, None
            choice = await vote
        else:
            hold.memory = self.state.memory_stamp
            predict = hold.source == "speech" and self.cfg.runtime.interruption_prefetch
            if predict and self.cfg.runtime.interruption_joint:
                self._predict_pair(hold, text)
                hold.intent.committed.set()
                vote, hold.vote = hold.vote, None
                choice = await vote
            else:
                if predict:
                    hold.intent = self.intents.preview(text)
                choice = await self._interaction_vote(hold, text)
        if hold is not self._hold or asyncio.current_task() is not self.jobs.get("interruption"):
            return
        if hold.source == "speech":
            self.record("speech_decision_ms", (time.monotonic() - started) * 1000)
            self.record("speech_" + choice, 1)
        unchanged = (
            not hold.changed.is_set()
            and not hold.workspace_changed
            and not self.state.clarification
            and hold.snapshot.compatible(self.turns.capture())
            and hold.memory == self.state.memory_stamp
        )
        if choice is Interruption.INTERRUPT:
            if hold.intent and unchanged:
                self.intents.adopt(hold.intent)
                hold.intent = None
                self.record("speech_intent_adopted", 1)
            self._mark_interrupted()
            self._submit(text, hold.source)
            return
        if not unchanged:
            if hold.source == "speech":
                self.record("speech_hold_stale", 1)
            self._interrupt_active()
            self.emit("idle")
            return
        lookup = choice in {Interruption.PROGRESS, Interruption.LIST}
        if hold.source == "typed" or lookup or choice is Interruption.SILENT:
            self._advance_aside()
        if lookup:
            if hold.source == "speech":
                self.emit("utterance", text=text)
            self.emit("reply", text=self.task_manager.report(choice.value), spoken=False)
            if choice is Interruption.LIST:
                self.turns.remember(listed=True)
            elif self.tasks.current:
                self.turns.remember(target=self.tasks.current.id)
        elif choice is Interruption.SILENT:
            self.set_narration("mute")
        elif choice is Interruption.MUTE:
            self.set_narration("mute_turn")
        self._release_hold()
        if "work" in self.jobs:
            self.emit("status", message="Thinking…")
        else:
            self.emit("idle")

    def _interrupt_active(self) -> None:
        self._mark_interrupted()
        self.revoke(speech_onset=True)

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
        if self.saved_memory:
            self.saved_memory.reset()
        self.turns.reset()
        self.intents.cancel()
        self.revoke()
        # A pause releases every resource except the original conversation deadline.
        self.scheduler.cancel_all(keep=None if forget else "limit")
        self.microphone.reset()
        self.visual_memory.clear()
        self.desktop.reset()
        self.task_manager.shutdown(forget=forget)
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
                self.visual_memory.clear()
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
                self.desktop.retire_controls()
                self.revoke(takeover=msg.serial)
                if self.state.marks:
                    self.overlay(Overlay(op="overlay", clear=True))
                self.emit("idle")
            case events.ViewChanged():
                self.visual_memory.clear()
                self.turns.reference = None
                self.turns.pending = None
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
                windows = self.desktop.windows if self._hold else ()
                self.desktop.observe(msg)
                if self.frame is not prior:
                    self.visual_memory.observe(prior, self.frame, self.visual_binding())
                if self._hold and self.desktop.windows != windows:
                    self._hold.workspace_changed = True
                if prior and not prior.same_surface(self.frame):
                    self.scheduler.cancel("learn")
                    self.turns.reference = None
                    self.turns.pending = None
                    self.state.insertion = None
                    self.state.delegation = ""
                if prior and not prior.same_surface(self.frame) and self.state.marks:
                    # A sheet, new window or changed bounds invalidates old hit locations.
                    self.intents.cancel()
                    self.overlay(Overlay(op="overlay", clear=True))
            case events.Controls():
                self.desktop.labels(msg)
                if self.frame and self.frame.controls_incomplete:
                    self.visual_memory.clear()
            case events.Receipt():
                if self.confirmation and msg.id == self.confirmation.id:
                    self._close_question()
                pending = self.desktop.pending.get(msg.id)
                if pending is not None and not pending.future.done():
                    self.task_manager.record_receipt(
                        msg.id, msg.result == "ok", not_delivered=pending.preflight(msg) is not None
                    )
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
                if self.saved_memory:
                    self.saved_memory.pending = None
                self.turns.clear_draft()
                self.overlay(Overlay(op="overlay", marks=[], clear=True))
                self.emit("idle")
            case events.Audio() if "asr" in self.jobs:
                try:
                    self.microphone.enqueue(msg.pcm)
                except asyncio.QueueFull:
                    self.emit("mic_error", message="Recognition backlogged. Restart the microphone.")
                    self.shutdown(False)

    def _request(self, text: str, source: str) -> Request:
        # Literal dictation cannot invoke slash commands.
        return Request(text, source) if self.turns.dictating else Request.parse(text, source)

    def submit(self, text: str, source: str) -> None:
        if not self.active or not text.strip():
            return
        if source == "typed" and text.split(maxsplit=1)[0].casefold() == "/memory":
            # Reserve even malformed commands before speculation, dictation and interruption
            # voting. Neither the command nor its local response enters conversation memory.
            if self.confirmation or self.turns.dictating or self._hold or self.microphone.busy:
                self.emit("error", message="Finish the current interaction before managing memory.")
                return
            self.intents.cancel()
            checking = (
                text.split(maxsplit=1)[1:] == ["pending"]
                and "learn" in self.jobs
                and not self.jobs["learn"].done()
            )
            if not checking:
                self.scheduler.cancel("learn")
            if "work" in self.jobs:
                self.revoke()
            else:
                self._advance_aside()
            parts = text.split(maxsplit=1)
            app = self.frame.app if surface(self.frame) else None
            if checking:
                message = "Still checking. Try /memory pending again shortly."
            elif not self.saved_memory:
                message = "Local memory storage is unavailable."
            elif len(text) > 5000:
                message = "Memory command too long."
            else:
                previous = self.saved_memory.pending
                message = self.saved_memory.command(parts[1] if len(parts) > 1 else "", app)
                if self.saved_memory.pending is not previous:
                    self._expire_candidate()
            self.emit("reply", text=message, spoken=False)
            self.emit("idle")
            return
        self.scheduler.cancel("learn")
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
        request = self._request(text, source)
        if request.local and request.local[0] == "list_tasks" and not self.confirmation:
            if (
                not self.microphone.busy
                and not self._hold
                and not self.desktop.awaiting_evidence
                and len(text) <= 5000
            ):
                self._advance_aside()
                try:
                    message = self.task_manager.list_tasks(request.local[1])
                    if not request.local[1]:
                        self.turns.remember(listed=True)
                    else:
                        self.turns.remember(target=int(request.local[1]))
                except Rejected as exc:
                    message = str(exc)
                self.emit("reply", text=message, spoken=False)
                if "work" not in self.jobs:
                    self.emit("idle")
                return
        if (
            source == "typed"
            and not request.local
            and len(text) <= 5000
            and not self.microphone.busy
            and self._begin_hold(source)
        ):
            self.intents.cancel()
            self._held_final(text)
            return
        self._submit(text, source)

    def _submit(self, text: str, source: str):
        request = self._request(text, source)
        if request.local:
            self.turns.pending = None
        if source == "typed":
            try:
                self.task_manager.preserve_pending(request, control=self.settings.control)
            except Rejected as exc:
                self.revoke(submission=request)
                self.emit("error", message=str(exc))
                return
            self.microphone.supersede()
            if self.desktop.awaiting_evidence:
                self.state.interrupt(self.turn, awaiting_evidence=True)
        reader = self.desktop.perception
        attention = speech_attention(reader, self._speech_start) if source == "speech" else None
        self.revoke(submission=request)
        # A synchronous commit may rebind category hints only, never input evidence.
        if attention:
            scene = reader.snapshot()
            attention = (
                replace(attention, revision=scene.revision)
                if scene and scene.revision.environment == attention.revision.environment
                else None
            )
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
        self._turn_attention = attention
        self.scheduler.start("work", self.run(text, source))

    def heard(self, event: str, text: str) -> None:
        if self.active:
            self.microphone.heard(event, text)

    def _published_task_reply(self, text: str) -> None:
        if task := self.tasks.current:
            self.tasks.timeline.record(task, "reply", text)

    def _work(self) -> Work:
        return Work(
            models=self.models,
            desktop=self.desktop,
            ui=self,
            state=self.state,
            settings=replace(self.settings, control=False, continuous=False)
            if self.turns.guidance
            else self.settings,
            visual_decisions=self.cfg.decision.images,
            instructions=self.cfg.runtime.instructions,
            max_steps=self.cfg.runtime.max_steps,
            submitted_at=self.first_output,
            published=self._published_task_reply,
            saved_memory=self.saved_memory,
        )

    def learn(self, text: str, phases: list[Phase]) -> None:
        memory = self.saved_memory
        if not memory or not memory.learning or not isinstance(self.models, MemoryExtractor):
            return
        if not text.strip() or len(text) > 800 or text.lstrip().startswith("/"):
            return
        owner = self.epoch, self.takeover_serial, surface(self.frame)
        app = self.frame.app if owner[-1] else None

        async def suggest():
            try:
                async with asyncio.timeout(8):
                    raw = await self.models.extract_memory(
                        dict(kind="experience" if phases else "preference", text=text, phases=phases)
                    )
                if (
                    not self.active
                    or not memory.learning
                    or self.jobs.get("learn") is not asyncio.current_task()
                    or owner != (self.epoch, self.takeover_serial, surface(self.frame))
                ):
                    return
                if memory.propose(raw, text, app, phases):
                    self.record("memory_candidate", 1)
                    self._expire_candidate()
            except Exception:
                # A failed optional request must never publish provider data or fail the turn.
                self.record("memory_candidate_failed", 1)

        self.scheduler.start("learn", suggest())

    def _expire_candidate(self) -> None:
        self.scheduler.cancel("forget_candidate")
        memory = self.saved_memory
        if not memory or not memory.pending:
            return
        until = memory.pending.until

        async def forget():
            await asyncio.sleep(max(0, until - time.monotonic()))
            if memory.pending and memory.pending.until == until:
                memory.pending = None

        self.scheduler.start("forget_candidate", forget())

    async def run(self, text: str, source: str) -> None:
        self.check_current()
        request = self._request(text, source)
        work = self._work()
        if self._turn_attention:
            work = replace(work, attention=self._turn_attention)
            self._turn_attention = None
        try:
            prepared = self.task_manager.prepare(work, request)
            if prepared:
                await self._run_turn(work, prepared)
            completed = self.tasks.current
            while continuation := await self.task_manager.finish(work, self.epoch, request.source):
                await self._continue(continuation, request.source)
                completed = self.tasks.current
            if (
                completed
                and self.saved_memory
                and self.saved_memory.learning
                and source == "typed"
                and completed.goal == text
                and completed.target == surface(self.frame)
                and (phases := verified_phases(completed))
            ):
                self.learn(text, phases)
            # A displayed return offer establishes a referent even with several
            # other paused goals. Never infer it from the newest task number.
            if (
                completed
                and completed.status == "finished"
                and completed.parent
                and self.tasks.offered == completed.parent
            ):
                self.turns.remember(target=completed.parent)
        except Exception as error:
            if asyncio.current_task() is self.jobs.get("work"):
                self.task_manager.fail(work, self.epoch, error)
            raise

    async def _continue(self, plan: Continuation, source: str) -> None:
        # Every admitted continuation needs the same local instruction, including
        # answers and supplemental details that are not themselves the target.
        self._publish_tasks(resumed=None if plan.task.bookmark else plan.task.id)
        await plan_steps(
            replace(self._work(), task=plan.task, history=plan.history),
            plan.text,
            source,
            guide=plan.task.guidance_only,
            resumed_task=plan.context,
        )

    async def _run_turn(self, work: Work, request: Request) -> None:
        text, source, local = request.text, request.source, request.local
        started = time.monotonic()
        origin = self.frame
        awaiting_controls = not self.desktop.controls and not self.desktop.shortcut_scope
        stamp = self.turns.capture()
        if local:
            intent, route, direct = local[0], None, None
        elif (
            source in {"typed", "speech"}
            and self.turns.supported
            and (self.turns.pending or self.turns.dictating)
        ):
            self.intents.cancel()
            selected = self.turns.choose_number(request, stamp)
            if selected:
                await self.turns.execute(work, request, selected)
                return
            intent, route, direct = "semantic", None, None
        else:
            with self.task_manager.resolving(work, request, origin):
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
            with self.task_manager.resolving(work, request, origin):
                intent, route, direct = await self.intents.resolve_turn(text, source)
            self.check_current()
            if not origin.same_surface(self.frame):
                raise Rejected("Window changed while identifying the task.")
        # A previously committed request can finish routing during an aside.
        # Hold its admission too, so it cannot change the task under the voter.
        await self._wait_for_output()
        self.check_current()
        turn = None
        if not local and source in {"typed", "speech"}:
            turn = await self.turns.resolve(request, intent, stamp)
            # A speech hold may have started while the semantic model was answering.
            await self._wait_for_output()
            self.check_current()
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
        if turn and not turn.legacy:
            if origin is not self.frame and (not origin or not origin.same_surface(self.frame)):
                raise Rejected("Window changed while interpreting the request.")
            await self.turns.execute(work, request, turn)
            return
        if intent == "semantic":
            raise Rejected("Structured interpretation unavailable.")
        self.turns.reference = None
        await self._dispatch_turn(work, request, turn.legacy if turn else intent, route, direct)
        if intent == "list_tasks" and (not local or not local[1]):
            self.turns.remember(listed=True)

    async def _dispatch_turn(self, work, request, intent, route, direct):
        text, source = request.text, request.source
        decision = await self.task_manager.admit(work, self.epoch, request, intent)
        if isinstance(decision, Continuation):
            await self._continue(decision, source)
        elif isinstance(decision, Start):
            if decision.intent in {"reply_only", "screen_reply", "screen_history"}:
                await self.turns.read(work, text, source, decision.intent)
                return
            if decision.intent != intent:
                # A reclassified request must not inherit a shortcut from another goal.
                route = direct = None
            await execute(
                replace(work, task=decision.task), text, source, decision.intent, route, direct=direct
            )

    def overlay(self, action: Overlay) -> None:
        self.emit("overlay", marks=self.state.update(action))

    def suggest(self, text: str) -> None:
        self.task_manager.suggest(self._work(), text)

    def set_narration(self, mode: str) -> None:
        if mode == "mute_turn":
            self._muted = True
        else:
            self.turns.muted = mode == "mute"
            if mode == "unmute":
                self._muted = False
        self.scheduler.cancel("tts")

    def reply(self, text: str, *, spoken: bool) -> None:
        self.task_manager.record_reply(text)
        spoken = spoken and not self._muted and not self.turns.muted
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

    async def _guide(self, before: SceneSnapshot | None, current: SceneSnapshot) -> None:
        try:
            attention = await attend(self.desktop.perception, before, current)
        except Rejected:
            return
        self.check_current()
        self._turn_attention = attention
        await self.run("Offer guidance only if useful.", "proactive")

    async def observe(self) -> None:
        policy = ObservationPolicy(self.cfg.runtime.proactive_seconds)
        watch_serial = 0
        tick = min(0.15, policy.interval / 2)
        scene = self.desktop.perception
        previous: SceneSnapshot | None = None
        last_review: tuple[asyncio.Task[ReviewResult], object] | None = None
        wait_for_scan = False
        while True:
            await asyncio.sleep(tick)
            if previous and (
                previous.revision.generation is not scene.generation
                or not self.frame
                or self.frame.surface_seq > previous.frame.seq
            ):
                previous = None
            if last_review is not None and last_review[0].done():
                review_task, review_generation = last_review
                if not review_task.cancelled() and review_task.exception() is None:
                    result = review_task.result()
                    if result in {ReviewResult.STALE, ReviewResult.DEFERRED}:
                        policy.retry_generation = review_generation
                        wait_for_scan = result is ReviewResult.DEFERRED
                last_review = None
            if watch_serial != self.tasks.watch_serial:
                watch_serial = self.tasks.watch_serial
                last_review = None
                policy.last = None
                policy.retry_generation = None
            if policy.retry_current(self.frame, scene.generation):
                if wait_for_scan:
                    # No question has run yet. Preserve the retry until this view
                    # has a complete inventory and no blocking modal.
                    latest = scene.snapshot()
                    ready = latest is not None and latest.controls_complete and not latest.modal_active
                    del latest
                    if not ready:
                        continue
                # A stale read gets one quiet, rate-limited retry. Foreground
                # commands own their own jobs and can revoke this wait.
                try:
                    await scene.wait_until_stable(
                        quiet=min(0.55, policy.interval),
                        deadline=asyncio.get_running_loop().time() + tick,
                    )
                except (TimeoutError, Rejected):
                    continue
                if watch_serial != self.tasks.watch_serial or not policy.retry_current(
                    self.frame, scene.generation
                ):
                    continue
            busy = (
                "work" in self.jobs
                or "tts" in self.jobs
                or self._hold is not None
                or self.microphone.busy
                or self.state.clarification is not None
                or self.turns.pending is not None
            )
            if (
                self.frame
                and self.frame.foreground
                and policy.due(self.frame, time.monotonic(), self.last_activity, busy)
            ):
                current = scene.snapshot()
                assert current is not None
                review = self.task_manager.background(
                    self._work(), self.epoch, self.frame, goals_only=policy.rechecking and wait_for_scan
                )
                if review is not None:
                    task = self.scheduler.start("work", review)
                    if not policy.rechecking:
                        last_review = task, scene.generation
                elif not policy.rechecking:
                    self.scheduler.start("work", self._guide(previous, current))
                previous = current
                # Only the policy's latest comparison view survives this tick.
                del current

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        self.shutdown()
        await self.scheduler.close()
        await self.visual_memory.drain()
