"""Exercise the self-hosting launcher locally without GPU workers or model downloads."""

import asyncio
import contextlib
import io
import os
import signal
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import aiohttp
from aiohttp import web
from aiohttp.test_utils import TestServer

from scripts import serve_speech as launcher


class Launcher(unittest.IsolatedAsyncioTestCase):
    def test_defaults_and_overrides(self):
        args = launcher.options([])
        asr, tts = (launcher.command(args, role) for role in ("asr", "tts"))
        self.assertIn("--enable-realtime", asr)
        self.assertNotIn("--enable-realtime", tts)
        self.assertIn(launcher.CUSTOM, tts)
        for cmd, port in ((asr, "8000"), (tts, "8001")):
            self.assertEqual(cmd[-4:], ["--host", "127.0.0.1", "--port", port])
        other = launcher.options(["--host", "10.0.0.2", "--asr-port", "9051"])
        self.assertEqual(launcher.command(other, "asr")[-3:], ["10.0.0.2", "--port", "9051"])
        offline = launcher.options(["--asr-model-path", "/srv/models/asr"])
        cmd = launcher.command(offline, "asr")
        self.assertEqual(cmd[cmd.index("--model-path") + 1], "/srv/models/asr")
        self.assertEqual(cmd[cmd.index("--model-name") + 1], launcher.ASR)
        for flags in (
            ["--asr-port", "8001"],
            ["--tts-port", "0"],
            ["--reference-text-file", "file"],
            ["--only", "asr", "--reference-wav", "file"],
        ):
            with contextlib.redirect_stderr(io.StringIO()), self.assertRaises(SystemExit):
                launcher.options(flags)

    async def test_reference_is_server_owned_and_pcm_streams(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "sample.wav"
            with wave.open(str(path), "wb") as wav:
                wav.setparams((1, 2, 16000, 0, "NONE", ""))
                wav.writeframes(bytes(3200))
            args = launcher.options(["--reference-wav", str(path), "--host", "10.0.0.2"])
            sample = launcher.reference(args)
            cmd = launcher.command(args, "tts", 9999)
        self.assertIn(launcher.BASE, cmd)
        self.assertEqual(cmd[-3:], ["127.0.0.1", "--port", "9999"])
        self.assertNotIn(str(path), cmd)
        self.assertTrue(sample["audio_path"].startswith("data:audio/wav;base64,"))
        release = asyncio.Event()
        received = []

        async def tts(request):
            received.append(await request.json())
            response = web.StreamResponse(headers={"Content-Type": "audio/pcm"})
            await response.prepare(request)
            await response.write(b"ab")
            await asyncio.wait_for(release.wait(), 2)
            await response.write(b"cd")
            return response

        worker = web.Application()
        worker.router.add_post("/v1/audio/speech", tts)
        host = await self.enterAsyncContext(TestServer(worker))
        http = await self.enterAsyncContext(aiohttp.ClientSession())
        proxy = launcher.reference_app(http, str(host.make_url("/")).rstrip("/"), sample)
        server = await self.enterAsyncContext(TestServer(proxy))
        url = server.make_url("/v1/audio/speech")
        body = dict(
            model=launcher.BASE,
            stream=True,
            response_format="pcm",
            input="test",
            references=[{"audio_path": "/untrusted"}],
            ref_audio="untrusted",
        )
        async with http.post(url, json=body) as response:
            self.assertEqual(response.status, 200)
            self.assertEqual(await asyncio.wait_for(response.content.readexactly(2), 1), b"ab")
            release.set()
            self.assertEqual(await response.read(), b"cd")
        self.assertEqual(received[0]["references"], [sample])
        self.assertNotIn("ref_audio", received[0])
        async with http.post(url, json={}) as response:
            self.assertEqual(response.status, 400)
        self.assertEqual(len(received), 1)

    async def test_readiness_requires_server_vad(self):
        app = web.Application()

        async def handshake(request):
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            msg = await ws.receive_json()
            await ws.send_json({"type": "session.updated", "session": msg["session"]})
            await ws.close()
            return ws

        app.router.add_get("/v1/realtime", handshake)
        server = await self.enterAsyncContext(TestServer(app))
        async with aiohttp.ClientSession() as http:
            url = str(server.make_url("/")).rstrip("/")
            self.assertTrue(await launcher.ready(http, "asr", url))
            self.assertFalse(await launcher.ready(http, "tts", url))

    async def test_worker_failure_closes_both_groups(self):
        children = []

        class Process:
            returncode = None

            async def wait(self):
                return 0

        async def spawn(*cmd, **kwargs):
            self.assertTrue(kwargs["start_new_session"])
            worker = Process()
            worker.pid = 1000 + len(children)
            children.append(worker)
            if len(children) == 2:
                worker.returncode = 1
            return worker

        class Bind:
            def bind(self, addr):
                pass

        with (
            patch.object(launcher, "ready", return_value=True),
            patch.object(asyncio, "create_subprocess_exec", spawn),
            patch.object(os, "killpg") as kill,
            patch.object(launcher.socket, "socket", return_value=contextlib.nullcontext(Bind())),
            contextlib.redirect_stdout(io.StringIO()),
            self.assertRaises(RuntimeError),
        ):
            await launcher.run(launcher.options([]))
        self.assertEqual(kill.call_count, 2)
        for child in children:
            kill.assert_any_call(child.pid, signal.SIGTERM)
