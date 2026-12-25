"""Client for the isolated Silero and DoppioTurn worker."""

import asyncio
import base64
import contextlib
import json
import os
import time
from pathlib import Path

from ..domain.decisions import Rejected

CONTEXT_BYTES = 4 * 16000 * 2


class Detector:
    def __init__(self, cfg):
        self.cfg = cfg
        self.root = Path(self.cfg.detector_root).expanduser().resolve()
        self.process = self.reader = self.warmup = None
        self.lock = asyncio.Lock()
        self.count = 0
        self.pending = {}

    async def open(self):
        async with self.lock:
            if self.process and self.process.returncode is None:
                return
            root = self.root
            python = root / ".venv" / ("Scripts/python.exe" if os.name == "nt" else "bin/python")
            if not python.is_file() or not (root / "worker.py").is_file():
                raise Rejected("Run make turns or set asr.detector_root.")
            # Keep provider credentials, shell overrides and frozen app libraries out of the worker.
            keep = {"HOME", "PATH", "TEMP", "TMP", "TMPDIR", "SYSTEMROOT", "USERPROFILE", "LANG"}
            self.process = await asyncio.create_subprocess_exec(
                str(python),
                "-I",
                "-B",
                str(root / "worker.py"),
                "serve",
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                env={k: v for k, v in os.environ.items() if k.upper() in keep},
            )
            self.reader = asyncio.create_task(self.read(self.process))

    async def read(self, proc):
        try:
            while line := await proc.stdout.readline():
                packet = json.loads(line)
                future = self.pending.get(packet["id"])
                if future is not None and not future.done():
                    if "error" in packet:
                        future.set_exception(
                            Rejected("Speech detector unavailable. Run make turns and make check-turns.")
                        )
                    else:
                        future.set_result(packet)
        finally:
            if proc is self.process:
                for f in self.pending.values():
                    if not f.done():
                        f.set_exception(ConnectionError("Speech detector stopped"))

    async def ask(self, op, raw=b"", *, turn_samples=None):
        if not self.process or self.process.returncode is not None or self.reader.done():
            raise ConnectionError("Speech detector offline")
        self.count += 1
        idx = self.count
        future = self.pending[idx] = asyncio.get_running_loop().create_future()
        msg = {"id": idx, "op": op, "audio": base64.b64encode(raw).decode()}
        if turn_samples is not None:
            msg["turn_samples"] = turn_samples
        try:
            async with asyncio.timeout(15 if op == "eot" else 8):
                self.process.stdin.write(json.dumps(msg).encode() + b"\n")
                await self.process.stdin.drain()
                return await future
        finally:
            self.pending.pop(idx, None)

    async def predict(self, segment: bytes | bytearray) -> dict:
        """Score an independent window, including the pause in the elapsed duration."""
        if not segment or len(segment) % 2:
            raise Rejected("Expected whole PCM16 samples")
        return await self.ask("eot", segment[-CONTEXT_BYTES:], turn_samples=len(segment) // 2)

    async def warm(self):
        await self.open()
        return await self.predict(bytes(64000))

    def prewarm(self, metric=None):
        started = time.monotonic()

        def ready(task):
            # The first real decision reports a failure to the user.
            if not task.cancelled() and task.exception() is None and metric is not None:
                metric("detector_ready_ms", (time.monotonic() - started) * 1000)

        self.warmup = asyncio.create_task(self.warm())
        self.warmup.add_done_callback(ready)

    async def close(self):
        loading = self.warmup is not None and not self.warmup.done()
        if self.warmup:
            self.warmup.cancel()
            await asyncio.gather(self.warmup, return_exceptions=True)
        if self.process:
            self.process.stdin.close()
            try:
                # A short keyboard-only session can end during torch initialization.
                # Let the child release its shared resources on EOF before killing it.
                await asyncio.wait_for(self.process.wait(), timeout=8 if loading else 3)
            except TimeoutError:
                with contextlib.suppress(ProcessLookupError):
                    self.process.kill()
                await self.process.wait()
        if self.reader:
            await asyncio.gather(self.reader, return_exceptions=True)
