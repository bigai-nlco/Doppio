"""Ephemeral diagnostics from the separate Live helper. Never use the desktop control pipe."""

import asyncio
import json
import time
from contextlib import suppress
from pathlib import Path

from pydantic import BaseModel

from doppio.adapters import stdio
from doppio.domain.actions import Plan
from doppio.inference import ROLES, TurnCalls, current_trace
from doppio.metrics import NAMES

STATE = Path(__file__).resolve().parents[1] / "var/live-audio"
MAX_RECORD = 2 * 1024 * 1024
MAX_PICTURE = 1_500_000


class Channel:
    """Bounded, best-effort output. The provider and microphone tasks never wait for a browser."""

    def __init__(self, path: Path):
        self.path = path
        self.queue = asyncio.Queue(maxsize=128)
        self.pictures = 0

    def send(self, item):
        if self.queue.full():
            return  # The reader can detect gaps from per-turn sequence numbers.
        if item.get("image"):
            if self.pictures >= 3:
                item.pop("image")
                item["omitted"] = "backlog"
            else:
                self.pictures += 1
        self.queue.put_nowait(item)

    async def pump(self):
        reader = None
        writer = None
        try:
            while True:
                if not writer or writer.is_closing() or reader.at_eof():
                    if writer:
                        writer.close()
                    try:
                        async with asyncio.timeout(0.75):
                            reader, writer = await asyncio.open_unix_connection(self.path)
                    except (OSError, TimeoutError):
                        writer = None
                        await asyncio.sleep(1)
                        continue
                try:
                    item = await asyncio.wait_for(self.queue.get(), timeout=2)
                except TimeoutError:
                    continue
                if item.get("image"):
                    self.pictures -= 1
                try:
                    async with asyncio.timeout(0.75):
                        raw = await asyncio.to_thread(encode, item)
                        writer.write(raw)
                        await writer.drain()
                except (OSError, TimeoutError, ValueError, TypeError, RuntimeError):
                    if writer:
                        writer.close()
                        writer = None
        finally:
            if writer:
                writer.close()


def encode(item):
    raw = json.dumps(item, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode()
    if len(raw) >= MAX_RECORD:
        raw = json.dumps(
            {k: item[k] for k in ("started_us", "epoch", "turn", "n", "ms", "at")} | {"kind": "omitted"}
        ).encode()
    return str(item["started_us"]).encode() + b" " + raw + b"\n"


class LiveTurn:
    """A voice onset owns its provisional calls even when the commit changes turn number."""

    def __init__(self, session, trace, send):
        self.session = session
        self.trace = trace
        self.send = send
        self.n = 0
        self.actions = 0
        self.has_transcript = False
        self.image = None
        self.image_seq = None
        self.picture_count = 0
        self.last_snapshot = None
        trace.on_call = self.call
        original = trace.write

        def finish(row):
            trace.write = original
            trace.on_call = None
            original(row)
            execution = row.get("execution", {})
            self.emit(
                "summary",
                **{
                    k: row[k]
                    for k in (
                        "status",
                        "committed",
                        "counts",
                        "total_ms",
                        "elapsed_ms",
                        "commit_elapsed_ms",
                        "omitted",
                    )
                },
                execution={k: v for k, v in execution.items() if k != "events"},
            )
            self.image = None

        trace.write = finish
        self.emit(
            "onset",
            models={role: getattr(session.cfg, role).model for role in ROLES},
            control=session.settings.control,
            voice=session.settings.voice,
        )

    def emit(self, kind, **data):
        self.n += 1
        with suppress(Exception):
            self.send(
                dict(
                    kind=kind,
                    n=self.n,
                    epoch=self.trace.epoch,
                    turn=self.trace.turn,
                    started_us=int(self.trace.started * 1_000_000),
                    utterance_id=self.trace.utterance_id,
                    ms=round((time.monotonic() - self.trace.started) * 1000, 1),
                    at=int(time.time() * 1000),
                    **data,
                )
            )

    def call(self, call):
        if call.get("kind") == "interjection":
            self.has_transcript = True
            self.emit("asr", text=call["text"])
            return
        # Never send requests, raw completions, model-private reasoning, headers or PCM.
        result = call.get("result")
        if isinstance(result, Plan) and any(a.op in {"file", "keys"} for a in result.alternatives):
            call["result"] = {
                "alternatives": [{"op": a.op} for a in result.alternatives],
                "more": result.more,
            }
        elif isinstance(result, BaseModel):
            call["result"] = result.model_dump(
                exclude={"memory"} if isinstance(result, Plan) else set(), exclude_none=True
            )
        self.emit("call", call=call)

    def snapshot(self, phase):
        frame = self.session.frame
        if not frame or frame.desktop_unavailable:
            return
        desktop = self.session.desktop
        signature = (frame.seq, len(desktop.controls), desktop.windows)
        if self.last_snapshot == signature:
            return
        self.last_snapshot = signature
        data = dict(
            phase=phase,
            seq=frame.seq,
            app=frame.app,
            foreground=frame.foreground,
            windows=[
                dict(
                    ref=f"w{i}",
                    selected=entry.key == frame.target,
                    **entry.model_dump(exclude={"key"}, exclude_none=True),
                )
                for i, entry in enumerate(desktop.windows)
            ],
            controls=list(desktop.controls),
            service=desktop.service,
        )
        if frame.image and frame.image != self.image:
            if len(frame.image) <= MAX_PICTURE and self.picture_count < 12:
                data["image"] = self.image = frame.image
                self.image_seq = frame.seq
                self.picture_count += 1
            else:
                data["omitted"] = "size" if len(frame.image) > MAX_PICTURE else "limit"
        elif frame.image:
            data["same_as"] = self.image_seq
        self.emit("snapshot", **data)

    def metric(self, name, value):
        if name == "speech_onset":
            return
        self.emit("metric", name=name, value=round(value, 2))
        if name in {
            "turn_step",
            "window_verified",
            "work_done",
            "launch_foreground_verified",
            "field_readback_verified",
            "tab_verified",
            "file_verified",
            "image_file_verified",
            "viewport_scrolled",
            "verification_observed",
            "observed_change",
        }:
            self.snapshot(name)

    def output(self, message):
        event = message["event"]
        if event == "utterance":
            if not self.has_transcript:
                self.emit("asr", text=message["text"])
            self.snapshot("commit")
        elif event == "partial" and message["text"] and not self.session.confirmation:
            self.emit("partial", text=message["text"])
        elif event == "reply":
            self.emit("reply", text=message["text"], spoken=message["spoken"])
        elif event in {"error", "mic_error"}:
            self.emit("error", message=message["message"][:1024])
        elif event in {"action", "target_window"}:
            self.actions += 1
            step = self.actions
            self.snapshot("dispatch")
            action = message.get("action")
            if event == "target_window":
                window = next(
                    (
                        f"w{i}"
                        for i, w in enumerate(self.session.desktop.windows)
                        if w.key == message["key"]
                    ),
                    None,
                )
                action = dict(op=event, window=window, present=message["present"])
            if action and action["op"] in {"file", "keys"}:
                action = {k: action[k] for k in ("op", "verb", "kind", "base") if k in action}
            self.emit(
                "dispatch",
                step=step,
                action=action,
                seq=message["seq"],
                routine=message.get("routine", False),
            )
            # Observe the *same* one-shot future as the controller. Do not treat an
            # arbitrary incoming packet or a stale receipt as a matched operation.
            future = self.session.desktop.pending.get(message["id"])
            if future:
                future.add_done_callback(lambda done: self.receipt(step, done))
        elif event == "overlay":
            self.emit("overlay", marks=message["marks"])

    def receipt(self, step, done):
        if done.cancelled() or done.exception():
            self.emit("unconfirmed", step=step)
            return
        receipt, seq = done.result()
        self.emit(
            "receipt",
            step=step,
            seq=seq,
            receipt=receipt.model_dump(exclude={"id", "epoch", "event"}, exclude_none=True),
        )


def attach(session, send):
    """Subscribe to voice turns only. Typed tasks and native approval answers stay local."""
    original_metric, original_output = session.models.metric, session.output

    def sink(trace):
        if not trace or trace.epoch != session.epoch or trace.flushed:
            return None
        listener = getattr(trace.on_call, "__self__", None)
        return listener if isinstance(listener, LiveTurn) else None

    def metric(name, value=1):
        original_metric(name, value)
        if name not in NAMES:
            return
        with suppress(Exception):
            if name in {"speech_onset", "speech_commit"}:
                if session.confirmation:
                    return
                trace = (
                    session.microphone.trace
                    if name == "speech_onset"
                    else current_trace() or session.trace
                )
                if trace and not trace.flushed and not trace.on_call:
                    LiveTurn(session, trace, send)
            else:
                trace = current_trace() or session.trace
            if target := sink(trace):
                target.metric(name, value)

    def output(message):
        original_output(message)
        trace = current_trace() or session.trace
        if message.get("event") == "partial":
            trace = session.microphone.trace
        elif message.get("event") == "utterance":
            trace = session.trace
        target = sink(trace)
        if target and message.get("epoch") == trace.epoch and message.get("turn") == trace.turn:
            with suppress(Exception):
                target.output(message)

    session.models.metric = metric
    session.output = output
    factory = session.new_trace
    session.new_trace = lambda epoch, turn: (
        factory(epoch, turn) or TurnCalls(epoch, turn, lambda _: None)
    )


async def serve(models):
    channel = Channel(STATE / "trace.sock")
    pump = asyncio.create_task(channel.pump())
    try:
        return await stdio.serve(models, configure=lambda session: attach(session, channel.send))
    finally:
        pump.cancel()
        with suppress(asyncio.CancelledError):
            await pump
