"""A signed test host owns the Blender child. Only scene readbacks reach the evaluator."""

import asyncio
import json
import os
from pathlib import Path

from benchmark.app_interaction.blender import BUNDLE, CASES, checks
from benchmark.common_tasks.fixture import Fixture


class NativeScene(Fixture):
    def __init__(self, host, directory: Path):
        super().__init__(host, directory)
        self.inputs = []

    async def start(self):
        app = Path(os.getenv("DOPPIO_CHECK_APP", ".build/Doppio Scene Check.app"))
        if not (app / "Contents/Resources/scene-observer.py").is_file():
            self.stage = "missing_check_build"
            raise RuntimeError("The separate signed scene-check app is required")
        # LaunchServices starts a separately signed process with its own privacy identity.
        source, output = (self.directory / name for name in ("commands", "readbacks"))
        os.mkfifo(source, 0o600)
        os.mkfifo(output, 0o600)
        self.writer = os.open(source, os.O_RDWR | os.O_NONBLOCK)
        # macOS can stall a large FIFO write while the event loop is
        # waiting for a read notification. Drain bytes independently of
        # notification delivery. Keep the frame in memory on the client.
        self.reader = os.open(output, os.O_RDONLY | os.O_NONBLOCK)
        self.child = await asyncio.create_subprocess_exec(
            "/usr/bin/open",
            "-n",
            "-W",
            "-i",
            str(source),
            "-o",
            str(output),
            str(app),
            "--args",
            "--scene-check",
            stderr=asyncio.subprocess.DEVNULL,
        )
        self.window = "b" * 16
        self.surface = dict(
            app=BUNDLE,
            window=self.window,
            target=self.window,
            windows=[
                dict(key=self.window, name="Blender", front=True, focused=True, focus_evidence="matched")
            ],
        )

    async def _readback(self):
        data = bytearray()
        while True:
            try:
                part = os.read(self.reader, 65536)
            except BlockingIOError:
                part = b""
            if not part:
                if self.child.returncode is not None:
                    raise EOFError("Scene host exited before a complete readback")
                await asyncio.sleep(0.01)
                continue
            data.extend(part)
            if len(data) > 4_000_000:
                raise ValueError("Oversized scene readback")
            if b"\n" in part:
                if data[-1] != 10 or data.count(b"\n") != 1:
                    raise ValueError("Unexpected scene record")
                return data

    async def close(self):
        if hasattr(self, "writer"):
            os.close(self.writer)
        if not hasattr(self, "reader"):
            return
        try:
            if hasattr(self, "child"):
                # Closing stdin asks the signed host to exit. A cancelled
                # observation may still be filling stdout. Drain it first.
                async with asyncio.timeout(12):
                    while self.child.returncode is None:
                        try:
                            os.read(self.reader, 65536)
                        except BlockingIOError:
                            pass
                        await asyncio.sleep(0.01)
        except TimeoutError:
            if self.child.returncode is None:
                self.child.terminate()
                await self.child.wait()
        finally:
            os.close(self.reader)

    async def exchange(self, action):
        record = (json.dumps(action) + "\n").encode()
        if os.write(self.writer, record) != len(record):
            raise OSError("Incomplete scene command")
        async with asyncio.timeout(28):
            raw = await self._readback()
        if not raw or (row := json.loads(raw)).get("failure"):
            self.stage = row.get("stage", "empty") if raw else "empty"
            raise AssertionError("no_owned_viewport")
        self.scene = row["scene"]
        self.image = row["image"]

    async def observe(self, send):
        import time

        if not self.seq:
            await self.exchange({"op": "observe"})
        self.seq += 1
        self.image_seq = self.seq
        send("frame", seq=self.seq, captured_at_ns=time.monotonic_ns(), image=self.image, **self.surface)
        send("controls", seq=self.seq, window=self.window, items=[])

    async def apply(self, data):
        import time

        self.feedback.operations.append(data["op"])
        before = self.scene
        evidence = {"op": data["op"], "readback": False}
        self.inputs.append(evidence)
        posted = time.monotonic_ns()
        await self.exchange(data)
        evidence["readback"] = True
        evidence["changed"] = [
            name
            for name in ("location", "rotation", "scale", "modal", "mode", "selected", "parts")
            if before.get(name) != self.scene.get(name)
        ]
        return dict(result="ok", posted_at_ns=posted, info="Input posted. Verify the result.")

    def scene_errors(self, key, step):
        if key != "A03":
            name = "blender.selection" if key == "A01" else "blender.compound"
            return checks(CASES[name][step], self.scene, self.feedback.operations)
        parts = sorted(self.scene["parts"], key=lambda pair: pair[0][2])
        if self.scene["modal"]:
            return ["uncommitted"]
        if len(parts) != 2:
            return ["part_count"]
        expected = ([0, 0, 0], [1, 1, 1], [0, 0, 2], [0.5 if step else 1, 1, 1])
        correct = all(
            abs(x - y) < 0.001
            for a, b in zip([*parts[0], *parts[1]], expected, strict=True)
            for x, y in zip(a, b, strict=True)
        )
        return [] if correct else ["geometry"]

    def verify(self, key, step):
        return not self.scene_errors(key, step)
