"""Run the shipped protocol under observation. No local desktop input or recorded user data."""

import asyncio
import base64
import json
import sys
import time
from pathlib import Path

HELPER = Path(".build/Doppio.app/Contents/Helpers/doppio-service")


class Controller:
    """Own one real service for each measured session, with its normal release settings."""

    def __init__(self, *, source=False, observer=None, on_metric=None, env=None):
        self.command = [sys.executable, "-B", "-m", "doppio"] if source else [str(HELPER)]
        self.env = env
        self.observer = observer
        self.on_metric = on_metric
        self.seq = 0
        self.epoch = 0
        self.turn = 0
        self.inbox = asyncio.Queue(maxsize=512)
        self.frame_received = 0
        self.warmed = asyncio.Event()
        self.detector_ready_ms = None
        self.samples = []
        self.channel = ""
        self.app = ""
        self.last = b""
        self.begin = time.monotonic()

    def elapsed(self):
        return round((time.monotonic() - self.begin) * 1000, 2)

    async def __aenter__(self):
        self.proc = await asyncio.create_subprocess_exec(
            *self.command,
            "serve",
            env=self.env,
            stdin=asyncio.subprocess.PIPE,
            stdout=asyncio.subprocess.PIPE,
            limit=4 * 1024 * 1024,
        )
        self.reader = asyncio.create_task(self.read())
        try:
            await self.wait("ready")
        except BaseException:
            await self.close()
            raise
        return self

    async def __aexit__(self, *args):
        await self.close()

    async def close(self):
        self.proc.stdin.close()
        try:
            # A short typed trial may close during detector prewarm. Its
            # bounded shutdown can take eight seconds before the service exits.
            await asyncio.wait_for(self.proc.wait(), 10)
        except TimeoutError:
            self.proc.kill()
            await self.proc.wait()
        self.reader.cancel()
        await asyncio.gather(self.reader, return_exceptions=True)

    async def read(self):
        try:
            while raw := await self.proc.stdout.readline():
                event = json.loads(raw)
                name = event["event"]
                if name in ("fatal", "mic_error", "pause", "error"):
                    await self.inbox.put(event)
                    continue
                if name == "frame_ack":
                    self.frame_received = max(self.frame_received, event["seq"])
                    continue
                if name == "metric" and event["name"] == "detector_ready_ms":
                    self.detector_ready_ms = event["ms"]
                    self.warmed.set()
                    continue
                if event.get("epoch") != self.epoch:
                    continue
                if name == "metric":
                    self.samples.append((event["name"], event["ms"]))
                    if self.on_metric:
                        self.on_metric(event["name"], event["ms"])
                    continue
                if name == "invalidate":
                    self.turn = event["turn"]
                event["at_ms"] = self.elapsed()
                if self.observer:
                    self.observer(event)
                if name != "pcm":
                    await self.inbox.put(event)
        finally:
            await self.inbox.put({"event": "closed"})

    async def wait(self, *names, limit_s=45):
        async with asyncio.timeout(limit_s):
            while True:
                event = await self.inbox.get()
                name = event["event"]
                # A previous session's terminal events may already be queued
                # when the caller begins a new epoch.
                if "epoch" in event and event["epoch"] != self.epoch:
                    continue
                # Only callers that explicitly request scoped errors can handle them.
                if name in ("mic_error", "pause", "fatal", "closed") or (
                    name == "error" and name not in names
                ):
                    raise RuntimeError(name + " " + event.get("message", "").split("·")[-1][:140])
                if name in names:
                    return event
                if name == "action":
                    raise RuntimeError("Unexpected desktop proposal")

    async def send(self, event, **body):
        payload = json.dumps(dict(event=event, epoch=self.epoch, **body), separators=(",", ":"))
        self.proc.stdin.write(payload.encode() + b"\n")
        await self.proc.stdin.drain()

    async def start(self, app="dev.doppio.evaluation", *, apps=None, **flags):
        self.epoch += 1
        self.app = app
        self.channel = app + ":benchmark"
        self.last = b""
        await self.send("control", mode="start", apps=apps or [], **flags)
        await self.wait("listening" if flags.get("mic") else "idle")

    async def frame(self, data):
        self.seq += 1
        await self.send(
            "frame",
            seq=self.seq,
            window=self.channel,
            app=self.app,
            image="" if data == self.last else base64.b64encode(data).decode(),
        )
        self.last = data

    async def receipt(self, event, info):
        if event.get("window") != self.channel or event["turn"] != self.turn:
            raise RuntimeError("Proposal expired")
        await self.send("receipt", id=event["id"], result="ok", info=info)
