"""Speech can suspend playback independently of a single desktop writer."""

import asyncio
import time
from copy import copy

from ..core.live.selection import review_answer
from ..domain.decisions import Rejected, Uncertain
from ..inference import trace_scope
from .playback import play


class Interruptions:
    def __init__(self, session):
        self.session = session
        self.serial = self.stream = self.utterance = 0
        self.lock = asyncio.Lock()
        self.playing = asyncio.Event()
        self.playing.set()
        self.side = asyncio.Event()
        self.side.set()
        self.tail = 0.0
        self.goal = ""
        self.baseline = self.session.desktop.receipts
        self.queue = []
        self.pending = set()
        self.hold_time = 0.0
        self.sent = 0.0
        self.phase = ""
        self.aside_started = False

    def report(self, msg):
        if msg.stream != self.stream or msg.serial != self.serial:
            return
        if msg.phase == "drained":
            self.tail = 0
        elif msg.phase == self.phase:
            self.session.record(
                "playback_" + msg.phase + "_ack_ms", (time.monotonic() - self.sent) * 1000
            )
        self.session.record("playback_samples", msg.samples)

    def control(self, phase):
        self.serial += 1
        self.sent = time.monotonic()
        self.phase = phase
        self.session.emit("playback", phase=phase, stream=self.stream, serial=self.serial)

    def start(self):
        self.stream += 1
        self.control("start")
        if not self.playing.is_set():
            self.control("pause")

    def reset(self, *, replace=False):
        s = self.session
        if not replace:
            for job in list(s.jobs):
                if job.startswith(("vote:", "intent:")):
                    s.scheduler.cancel(job)
            self.pending.clear()
            self.queue.clear()
        s.scheduler.cancel("aside")
        self.playing.set()
        self.side.set()
        self.aside_started = False
        self.hold_time = self.tail = 0.0
        self.goal = ""
        self.baseline = self.session.desktop.receipts

    @property
    def completed_steps(self):
        return self.session.desktop.receipts - self.baseline

    def speech_only(self):
        s = self.session
        return bool(
            ("tts" in s.jobs or self.tail > time.monotonic())
            and "work" not in s.jobs
            and not self.queue
            and not s.state.clarification
            and not s.confirmation
            and not s.desktop.awaiting_evidence
            and s.desktop.running.is_set()
            and not s.state.delegation
        )

    def snapshot(self):
        s = self.session
        return {
            "goal": self.goal[:700],
            **s.state.task_context(s.frame),
            "delegation": s.state.delegation,
            "running": "work" in s.jobs,
            "speech_only": self.speech_only(),
            "paused": not s.desktop.running.is_set(),
            "waiting_for_receipt": bool(s.desktop.pending),
            "completed_steps": self.completed_steps,
            "speaking": "tts" in s.jobs or self.tail > time.monotonic(),
        }

    def onset(self):
        s = self.session
        self.utterance += 1
        active = bool(
            {"work", "tts", "aside"} & s.jobs.keys()
            or self.pending
            or self.queue
            or not s.desktop.running.is_set()
            or self.tail > time.monotonic()
        )
        if s.confirmation and s.listening and s._waiting(s.confirmation.id):
            if not s.confirmation.final:
                s.confirmation.started = True
                s.emit("confirmation_onset", id=s.confirmation.id)
            s.microphone.trace = None
        else:
            # A speculative candidate is owned by one utterance. A new onset
            # must not cancel an earlier committed candidate still being read.
            cache = s.intents
            if active:
                cache = copy(cache)
                cache._current = None
                cache.job = f"intent:{self.utterance}"
                cache.activity = {"snapshot": self.snapshot()}
            else:
                cache.cancel()
            s.microphone.intents = cache
            trace = s.new_trace(s.epoch, s.turn)
            s.microphone.trace = trace
            if trace:
                trace.utterance_id = self.utterance
            if not active:
                s.trace = trace
        self.side.clear()
        if self.playing.is_set():
            self.hold_time = time.monotonic()
            self.playing.clear()
        self.control("pause")
        s.record("speech_hold", 1)
        s.record("speech_onset", 1)

    def release(self):
        s = self.session
        if not s.active or s.microphone.busy or self.pending:
            return
        if "aside" in s.jobs and self.aside_started and not self.side.is_set():
            self.control("aside")
        self.side.set()
        if "aside" in s.jobs or not s.desktop.running.is_set() or self.playing.is_set():
            return
        if self.tail and self.hold_time:
            self.tail += time.monotonic() - self.hold_time
        self.hold_time = 0.0
        self.playing.set()
        self.control("resume")
        s.record("speech_resume", 1)
        if "work" not in s.jobs and not s.state.clarification and not s.confirmation:
            s.emit("idle")

    def submit(self, text):
        s = self.session
        trace, cache = s.microphone.trace, s.microphone.intents
        if not text or len(text) > 5000:
            if trace and not trace.committed:
                trace.finish("discarded")
                if trace is s.trace:
                    s.trace = None
            if s.confirmation:
                s.confirmation.started = False
            if text:
                s.emit("error", message="Instruction too long")
            self.release()
            return True
        if not cache.activity:
            return False
        number = self.utterance
        if trace:
            trace.commit(s.turn)
        self.pending.add(number)
        s.last_activity = time.monotonic()
        with trace_scope(trace):
            s.record("speech_commit", 1)
            if trace:
                trace.notify({"kind": "interjection", "text": text})
            s.scheduler.start(f"vote:{number}", self.resolve(number, cache, text, trace, s.turn))
        return True

    async def resolve(self, number, cache, text, trace, owner):
        s = self.session
        outcome = "cancelled"
        try:
            async with self.lock:
                if number not in self.pending:
                    return
                if owner != s.turn:
                    # A preceding committed correction changed the goal.
                    # Re-evaluate this utterance against that goal, never apply an old vote.
                    owner = s.turn
                    cache.cancel()
                    cache.activity = {"snapshot": self.snapshot()}
                started = time.monotonic()
                prediction = await cache.resolve_turn(text, "speech")
                if owner != s.turn or number not in self.pending or not s.active:
                    return
                s.record("task_effect_ms", (time.monotonic() - started) * 1000)
                intent = prediction[0]
                effect = cache.activity.get("effect")
                if intent == "ignore":
                    effect = "keep"
                elif intent == "stop" and effect not in {"pause", "mute", "cancel"}:
                    s.emit("pause", message="Stopped")
                    s.shutdown()
                    outcome = "done"
                    return
                elif (
                    not effect
                    and intent in {"command", "guide", "inspect_target"}
                    and cache.activity["snapshot"].get("speech_only")
                    and self.speech_only()
                ):
                    # The prior writer has finished. Preserve this admitted command
                    # for normal routing; never reuse a stale plan or authorization.
                    effect = "queue"
                    s.record("effect_speech_only", 1)
                elif not effect:
                    if intent in {"chat", "inspect"}:
                        effect = "keep"
                    elif intent == "cancel":
                        effect = "cancel"
                    else:
                        s.record("effect_missing", 1)
                        raise Uncertain("No task decision")
                if effect not in {
                    "keep",
                    "mute",
                    "pause",
                    "resume",
                    "amend",
                    "replace",
                    "queue",
                    "cancel",
                }:
                    raise Uncertain("Unknown task decision")
                s.record("effect_" + effect, 1)
                outcome = "done"
                if effect == "keep":
                    if intent in {"chat", "inspect"}:
                        s.scheduler.start("aside", self.answer(owner, text, intent, trace))
                        trace = None
                    elif intent != "ignore":
                        s.record("effect_conflict", 1)
                        raise Uncertain("Conflicting task decision")
                elif effect == "mute":
                    s.scheduler.cancel("tts")
                    s.scheduler.cancel("aside")
                    self.tail = 0
                    self.control("discard")
                    s.record("speech_discard", 1)
                elif effect == "pause":
                    s.state.pause_generation += 1
                    s.desktop.running.clear()
                    self.control("task_pause")
                elif effect == "resume":
                    if not s.desktop.running.is_set():
                        self.control("task_resume")
                        s.desktop.running.set()
                elif effect == "queue" and "work" in s.jobs:
                    if len(self.queue) >= 4:
                        raise Rejected("Task queue full")
                    self.queue.append(text)
                else:
                    if effect == "cancel":
                        prediction = ("cancel", None, None)
                    elif intent in {"stop", "cancel"}:
                        s.record("effect_conflict", 1)
                        raise Uncertain("Conflicting task decision")
                    s.state.interrupt(s.turn, awaiting_evidence=s.desktop.awaiting_evidence)
                    for job in ("work", "tts"):
                        if job in s.jobs:
                            s.record("interrupted_" + job, 1)
                    if s.desktop.pending:
                        s.record("interrupted_review", 1)
                    if effect == "amend":
                        s.state.continuing = True
                        s.record("context_amended", 1)
                    if effect in {"replace", "cancel"}:
                        s.state.forget_task()
                        self.queue.clear()
                        # A new goal must not look like an answer to a displaced
                        # task's question. Keep verified objects for references.
                        s.state.close_question()
                        s.state.memory = ""
                        s.state.destination = ""
                        s.state.delegation = ""
                        s.state.play_until = 0
                    s._activate(text, "speech", trace, prediction)
                    trace = None
        except (Uncertain, TimeoutError) as error:
            if isinstance(error, TimeoutError):
                s.record("effect_timeout", 1)
            s.record("effect_unclear", 1)
            s.emit("status", message="I could not determine how to handle the new request.")
            outcome = "error"
        finally:
            self.pending.discard(number)
            if trace:
                trace.finish(outcome)
            self.release()
            self.continue_queue()

    def continue_queue(self):
        s = self.session
        if (
            self.queue
            and s.active
            and not self.pending
            and not s.microphone.busy
            and "work" not in s.jobs
            and s.desktop.running.is_set()
            and not s.state.clarification
        ):
            text = self.queue.pop(0)
            s._activate(text, "speech", None, queued=True)

    async def answer(self, owner, text, intent, trace):
        """No work, input, approval or mutation port is offered to this path."""
        s = self.session
        outcome = "error"

        def valid():
            return s.active and owner == s.turn and asyncio.current_task() is s.jobs.get("aside")

        try:
            state = {
                "current_request": text,
                "source": "speech",
                "microphone_listening": s.listening,
                "active_task": self.snapshot(),
                "recent_operations": list(s.state.history)[-min(self.completed_steps, 2) :]
                if self.completed_steps
                else [],
            }
            frame = s.frame
            image = ""
            if intent == "inspect":
                image = frame.image if frame and not frame.desktop_unavailable else ""
                state.update(s.state.references(frame, reading=True))
                state["inspection"] = "current" if image else "unavailable"
                reply = await s.models.inspect(state, image, effort=s.settings.effort)
            else:
                reply = await s.models.chat(state, effort=s.settings.effort)
            if not valid():
                return
            await review_answer(s.models, reply, state, image)
            if not valid() or (
                image and (not frame.same_view(s.frame) or s.frame.surface_seq > frame.seq)
            ):
                return
            if image:
                s.state.remember_reading(frame, text, reply)
            spoken = s.settings.voice and not s.state.captions.text_only
            s.emit("reply", text=reply, spoken=spoken)
            outcome = "done"
            if spoken:
                await self.side.wait()
                if valid():
                    self.aside_started = True
                    self.control("aside")
                    await play(s.speech, reply, s.emit, s.record, valid, permit=self.side)
        finally:
            if valid():
                self.aside_started = False
            if trace:
                trace.finish(outcome if valid() else "cancelled")
