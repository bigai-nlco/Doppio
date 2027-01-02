"""Single-writer session coordinator. All desktop effects cross the native approval boundary."""

import asyncio
import time
from collections.abc import Callable

from ..adapters.workspace import NativeDesktop
from ..config import Config
from ..core.live.agent import execute
from ..core.ports import Policy, Voice
from ..core.workflows.context import Work
from ..domain import events
from ..domain.actions import Overlay
from ..domain.context import Conversation, Settings
from ..domain.decisions import LocalAudioError, Rejected, Uncertain
from ..inference import TurnCalls, trace_scope
from .interruption import Interruptions
from .jobs import Jobs
from .live_intent import IntentCache
from .observation import ObservationPolicy
from .playback import play
from .session import PendingQuestion, describe
from .session import SessionController as Controller
from .voice import VoiceInput


class SessionController(Controller):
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
        self.trace: TurnCalls | None = None
        self.new_trace: Callable[[int, int], TurnCalls | None] = lambda epoch, turn: None
        self.trace_error = False
        self.settings: Settings | None = None
        self.state = Conversation()
        self.scheduler = Jobs(self._finished)
        self.jobs = self.scheduler.active
        self.desktop = NativeDesktop(
            self.emit, self.record, self.check_current, lambda: self.active and self.settings.control
        )
        self.intents = IntentCache(
            policy, self.state, self.scheduler, record, config.asr.wire == "batch", self.desktop
        )
        self.interruptions = Interruptions(self)
        self.confirmation: PendingQuestion | None = None
        self._spoken_review: str | None = None
        self.microphone = VoiceInput(
            self.emit,
            self.record,
            self.intents,
            self.interruptions.onset,
            self.submit,
            lambda: self.confirmation is not None,
            consume_final=self._consume_empty,
            onset=self.intents.onset,
        )
        self.last_activity = time.monotonic()
        self._session_deadline = 0.0
        self.first_output: float | None = None

    def _consume_empty(self, text: str) -> bool:
        if text:
            return False
        self.submit("", "speech")
        return True

    def emit(self, event: str, **fields) -> None:
        if event == "pcm" and asyncio.current_task() is self.jobs.get("tts"):
            self.interruptions.tail = time.monotonic() + 12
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

    def _finished(self, name: str, error: BaseException | None) -> None:
        if name == "aside":
            self.interruptions.release()
        if name.startswith("intent"):
            # A speculative error matters only if the transcript is committed.
            return
        finishing = self.trace if name in {"work", "tts"} else None
        if finishing:
            if name == "work":
                finishing.work_status = "error" if error else "done"
            self.trace_error |= error is not None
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
            if (
                name == "work"
                and self.active
                and self.settings
                and self.settings.voice
                and self.settings.continuous
                and self.state.caption is None
                and "tts" not in self.jobs
                and isinstance(error, (Rejected, TimeoutError))
            ):
                # Speak only the operator-safe terminal diagnostic. No generated success claims.
                self.record("terminal_voice", 1)
                self.reply(describe(error), spoken=True)
        # Deliver the terminal error while its trace is still attached. The next
        # queued utterance must never receive this turn's exception.
        if finishing and self.trace is finishing and not self.jobs.keys() & {"work", "tts"}:
            finishing.finish("error" if self.trace_error else "done")
            self.trace = None
        if name == "work":
            self._close_question()
            self.record("work_done", 1)
            self.first_output = None
            self.emit("idle")
            if not error:
                self.interruptions.continue_queue()
            else:
                self.interruptions.queue.clear()

    def revoke(self, *, takeover: int = 0, replace=False) -> None:
        self.interruptions.reset(replace=replace)
        self.confirmation = None
        self._spoken_review = None
        if "work" in self.jobs and not self.jobs["work"].done():
            self.record("work_cancelled", 1)
        if self.trace:
            if self.desktop.pending and self.trace.committed:
                with trace_scope(self.trace):
                    self.record("dispatch_cancelled", 1)
            self.trace.finish("cancelled" if self.trace.committed else "discarded")
            self.trace = None
        self.turn += 1
        self.first_output = None
        self.scheduler.cancel("work")
        self.scheduler.cancel("tts")
        self.desktop.revoke()
        self.emit("invalidate", **({"takeover": takeover} if takeover else {}))

    def _close_question(self) -> None:
        if self.confirmation:
            self.confirmation = None
            self.scheduler.cancel("tts")
            self.interruptions.control("discard")
            self.interruptions.tail = 0
            self.microphone.supersede()
            self.interruptions.release()

    def _control(self, request: events.Control) -> None:
        if request.epoch <= self.epoch:
            return
        self.epoch = request.epoch
        self.shutdown(request.mode == "stop")
        if request.mode != "start":
            return
        self.settings = Settings.start(request)
        # Launch and public search are impossible with an empty app registry.
        # Window selection, voice intent and input authority remain independent.
        self.intents.route_applications = self.settings.continuous and bool(self.settings.applications)
        self.intents.applications = self.settings.applications
        self.intents.catalog = self.settings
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
                self.state.play_until = 0
                self.state.destination = ""
                self.state.task_window = None
                self.state.forget_task()
                self.desktop.controls.clear()
                self.desktop.shortcut_scope = None
                self.desktop.service = None
                # Revoke the writer, not the utterance still being recognized.
                pending_voice = self.trace if self.trace and not self.trace.committed else None
                if pending_voice:
                    self.trace = None
                self.revoke(takeover=msg.serial)
                if pending_voice:
                    self.trace = pending_voice
                if self.state.marks:
                    self.overlay(Overlay(op="overlay", clear=True))
                self.emit("idle")
            case events.ViewChanged():
                self.state.forget_task()
                self.state.insertion = None
                self.record("view_change", 1)
                self.intents.cancel()
                if "work" in self.jobs or self.desktop.awaiting_evidence:
                    self.state.interrupt(self.turn, awaiting_evidence=self.desktop.awaiting_evidence)
                    self.revoke()
                    self.emit("idle")
                self.desktop.reset()
                self.state.delegation = ""
                self.state.play_until = 0
                self.state.destination = ""
                self.overlay(Overlay(op="overlay", clear=True))
            case events.Observation():
                prior = self.frame
                self.desktop.observe(msg)
                if prior and not prior.same_surface(self.frame):
                    self.state.insertion = None
                    self.state.delegation = ""
                    self.state.play_until = 0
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
                self.submit(msg.text, "typed")
            case events.PlaybackReport():
                if msg.turn == self.turn:
                    self.interruptions.report(msg)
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

    def submit(self, text: str, source: str) -> None:
        if not self.active:
            return
        if source == "speech" and not text:
            self.interruptions.submit(text)
            return
        if not text.strip():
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
        if source == "speech" and self.interruptions.submit(text):
            return
        if source == "typed":
            self.microphone.supersede()
            if self.desktop.awaiting_evidence:
                self.state.interrupt(self.turn, awaiting_evidence=True)
        pending = None
        if source == "speech" and self.trace and not self.trace.committed:
            pending, self.trace = self.trace, None
        self._activate(text, source, pending)

    def _activate(self, text, source, pending, prediction=None, *, queued=False):
        replacing = prediction is not None or queued
        self.revoke(replace=replacing)
        if replacing and (self.microphone.busy or len(self.interruptions.pending) > 1):
            self.interruptions.playing.clear()
        self.interruptions.goal = text
        self.last_activity = time.monotonic()
        if len(text) > 5000:
            self.emit("error", message="Instruction too long")
            return
        self.trace = pending or self.new_trace(self.epoch, self.turn)
        self.trace_error = False
        if self.trace:
            self.trace.commit(self.turn)
        self.first_output = self.last_activity
        if self.desktop.controls:
            roles = [c["role"] for c in self.desktop.controls]
            self.record("available_fields", roles.count("AXEmptyField"))
            self.record("insertion_fields", roles.count("AXInsertField"))
            self.record("available_buttons", roles.count("AXButton"))
            self.record("available_links", roles.count("AXLink"))
            self.record("search_results", roles.count("AXSearchResult"))
        if source == "speech":
            if prediction is None:
                self.record("speech_commit", 1)
            if self.state.clarification:
                self.record("pending_answer", 1)
            # This event is private to the current client. Never write it to metrics.
            self.emit("utterance", text=text)
        self.emit("status", message="Thinking…")
        with trace_scope(self.trace):
            work = self.run(text, source, prediction) if prediction else self.run(text, source)
            self.scheduler.start("work", work)

    async def run(self, text: str, source: str, prediction=None) -> None:
        self.check_current()
        self.record("window_candidate_count", len(self.desktop.windows))
        if self.frame and self.frame.desktop:
            self.record(
                "windowless" if self.frame.window == "desktop-workspace" else "window_desktop", 1
            )
        front = next((entry for entry in self.desktop.windows if entry.front), None)
        if front:
            evidence = front.focus_evidence or (
                "unknown" if front.focused is None else "matched" if front.focused else "conflict"
            )
            self.record("focus_" + evidence, 1)
        work = Work(
            models=self.models,
            desktop=self.desktop,
            ui=self,
            state=self.state,
            settings=self.settings.for_request(text) if source in {"speech", "typed"} else self.settings,
            visual_decisions=self.cfg.decision.images,
            instructions=self.cfg.runtime.instructions,
            max_steps=self.cfg.runtime.max_steps,
            submitted_at=self.first_output,
        )
        started = time.monotonic()
        origin = self.frame
        awaiting_controls = not self.desktop.controls and not self.desktop.shortcut_scope
        intent, route, direct = prediction or await self.intents.resolve_turn(text, source)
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
            in {
                "ignore",
                "stop",
                "content",
                "chat",
                "inspect",
                "guide",
                "command",
                "launch",
                "arrange",
                "reference",
                "activate",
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
        await execute(work, text, source, intent, route, direct=direct)

    def reply(self, text: str, *, spoken: bool) -> None:
        self.emit("reply", text=text, spoken=spoken)
        if spoken:
            self._speak(text)

    def _speak(self, text: str) -> None:
        self.interruptions.start()
        with trace_scope(self.trace):
            self.scheduler.start(
                "tts",
                play(
                    self.speech,
                    text,
                    self.emit,
                    self.record,
                    lambda: self.active and asyncio.current_task() is self.jobs.get("tts"),
                    permit=self.interruptions.playing,
                ),
            )

    async def observe(self) -> None:
        policy = ObservationPolicy(self.cfg.runtime.proactive_seconds)
        while True:
            await asyncio.sleep(min(0.15, policy.interval / 2))
            busy = (
                "work" in self.jobs
                or "tts" in self.jobs
                or self.microphone.busy
                or self.interruptions.pending
                or not self.desktop.running.is_set()
                or "aside" in self.jobs
                or self.state.clarification is not None
            )
            if (
                self.frame
                and self.frame.foreground
                and policy.due(self.frame, time.monotonic(), self.last_activity, busy)
            ):
                self.scheduler.start("work", self.run("Offer guidance only if useful.", "proactive"))
