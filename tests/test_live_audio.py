"""Local TLS and synthetic mono packets only. No device, desktop or model service."""

import asyncio
import contextlib
import io
import json
import shutil
import socket
import struct
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from aiohttp import ClientSession, WSMsgType, WSServerHandshakeError
from aiohttp.test_utils import TestServer

from benchmark import live_audio as audio
from benchmark.live_session import MAX_RECORD, Channel


class LiveLauncherTests(unittest.TestCase):
    def test_app_only_preserves_relay_and_requests_log_helper(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            root = Path(tmp).resolve()
            launcher = root / "benchmark/live_audio/start.command"
            launcher.parent.mkdir(parents=True)
            shutil.copy(audio.FILES / "start.command", launcher)
            executable = root / ".build/Doppio Live.app/Contents/MacOS/Doppio Live"
            executable.parent.mkdir(parents=True)
            executable.touch(mode=0o700)
            for name, script in [("open", 'printf "%s\\n" "$@" > opened'), ("ps", 'echo "$ACTIVE"')]:
                tool = root / name
                tool.write_text("#!/bin/bash\n" + script + "\n")
                tool.chmod(0o700)

            def launch(active=""):
                return subprocess.run(
                    ["bash", str(launcher), "--app-only"],
                    env={"PATH": f"{root}:/bin:/usr/bin", "ACTIVE": str(active)},
                    capture_output=True,
                    timeout=5,
                ).returncode

            state = root / "var/live-audio"
            state.mkdir(parents=True)
            self.assertNotEqual(launch(), 0)
            with socket.socket(socket.AF_UNIX) as trace, socket.socket(socket.AF_UNIX) as native:
                trace.bind(str(state / "trace.sock"))
                native.bind(str(state / "native.sock"))
                self.assertNotEqual(launch(executable), 0)
                self.assertFalse((root / "opened").exists())
                self.assertEqual(launch(), 0)
                self.assertEqual(
                    (root / "opened").read_text().splitlines(),
                    [
                        "--env",
                        f"DOPPIO_ROOT={state}/session-run",
                        "--env",
                        f"DOPPIO_METRICS_PATH={state}/session.jsonl",
                        ".build/Doppio Live.app",
                    ],
                )
                self.assertEqual(
                    (state / "session-run/doppio.py").resolve(), launcher.parent / "runner.py"
                )


class LiveAudioTests(unittest.IsolatedAsyncioTestCase):
    @classmethod
    def setUpClass(cls):
        with (
            tempfile.TemporaryDirectory() as tmp,
            patch.object(audio, "STATE", Path(tmp)),
            contextlib.redirect_stdout(io.StringIO()),
        ):
            cls.context = audio.tls([])

    async def asyncSetUp(self):
        self.records = []
        armed = asyncio.Event()

        def record(row):
            self.records.append(row)
            if row["event"] == "armed":
                armed.set()

        self.relay = audio.Relay(record)
        self.server = TestServer(audio.application(self.relay), host="127.0.0.1")
        await self.server.start_server(ssl=self.context)
        self.addAsyncCleanup(self.server.close)
        self.client = await self.enterAsyncContext(ClientSession())
        host, peer = socket.socketpair()
        reader, writer = await asyncio.open_connection(sock=host)
        self.input, self.speaker = await asyncio.open_connection(sock=peer)
        self.addCleanup(self.speaker.close)
        self.desktop = asyncio.create_task(self.relay.desktop(reader, writer))
        self.addCleanup(self.desktop.cancel)
        self.speaker.write(b"12345678")
        await asyncio.wait_for(armed.wait(), 2)

    async def connect(self, code="12345678", expected="ready", origin=None, session=False):
        url = self.server.make_url("/audio?session=1" if session else "/audio")
        # The certificate is ephemeral and the listener is confined to loopback.
        ws = await self.client.ws_connect(url, origin=origin or str(url.origin()), ssl=False)
        self.addAsyncCleanup(ws.close)
        await ws.send_str(code)
        self.assertEqual(await ws.receive_str(timeout=2), expected)
        return ws

    async def viewer(self, ticket, *, accepted=False):
        url = self.server.make_url("/session")
        ws = await self.client.ws_connect(url, origin=str(url.origin()), ssl=False)
        self.addAsyncCleanup(ws.close)
        await ws.send_str(ticket)
        msg = await ws.receive(timeout=2)
        if accepted:
            self.assertIn(msg.data, {"ready", "waiting"})
        else:
            self.assertEqual(msg.type, WSMsgType.CLOSE)
        return ws

    async def test_playback_controls_and_position_reports_never_enter_mic_pcm(self):
        url = self.server.make_url("/audio?playback=1")
        ws = await self.client.ws_connect(url, origin=str(url.origin()), ssl=False)
        self.addAsyncCleanup(ws.close)
        await ws.send_str("12345678")
        self.assertEqual(await ws.receive_str(timeout=2), "ready")
        for code, phase in enumerate(("start", "pause", "resume", "discard", "aside")):
            self.speaker.write(struct.pack(">HBBII", 65535, 1, code, 8, code + 1))
            self.assertEqual(
                await ws.receive_json(timeout=2),
                dict(type="playback", phase=phase, stream=8, serial=code + 1),
            )
        await ws.send_json(dict(phase="pause", stream=8, serial=6, samples=125))
        await ws.send_bytes(bytes(640))
        self.assertEqual(await asyncio.wait_for(self.input.readexactly(640), 2), bytes(640))

    async def test_log_is_exclusive_read_only_and_ends_with_the_voice_pair(self):
        await self.viewer("unpaired")
        ws = await self.connect(session=True)
        ticket = (await ws.receive_json(timeout=2))["ticket"]
        await self.viewer("wrong")
        view = await self.viewer(ticket, accepted=True)
        await self.viewer(ticket)
        await view.send_str('{"event":"action"}')
        self.assertEqual((await view.receive(timeout=2)).type, WSMsgType.CLOSE)
        await ws.send_bytes(bytes(audio.MIC_BYTES))
        self.assertEqual(await asyncio.wait_for(self.input.readexactly(640), 1), bytes(640))
        await ws.close()

    async def test_only_current_records_over_private_channel_and_audio_remains_independent(self):
        with tempfile.TemporaryDirectory(dir="/tmp") as tmp:
            path = Path(tmp) / "events.sock"
            channel = Channel(path)
            async with await asyncio.start_unix_server(self.relay.events, path, limit=MAX_RECORD):
                pump = asyncio.create_task(channel.pump())
                try:
                    ws = await self.connect(session=True)
                    ticket = (await ws.receive_json(timeout=2))["ticket"]
                    view = await self.viewer(ticket, accepted=True)
                    epoch = self.relay.active.paired_us
                    channel.send(dict(started_us=epoch - 1, kind="asr", text="stale"))
                    packet = dict(started_us=epoch + 1, kind="snapshot", image="/9j/" + "x" * 200_000)
                    channel.send(packet)
                    self.assertEqual(await view.receive_json(timeout=2), packet)
                    await ws.send_bytes(bytes(640))
                    self.assertEqual(await asyncio.wait_for(self.input.readexactly(640), 1), bytes(640))
                    self.speaker.write(b"\0\2\0\0")
                    self.assertEqual(await ws.receive_bytes(timeout=1), bytes(2))
                    await ws.close()
                    self.assertEqual((await view.receive(timeout=2)).type, WSMsgType.CLOSE)
                    await self.viewer(ticket)
                    self.assertNotIn("snapshot", json.dumps(self.records))
                finally:
                    pump.cancel()
                    with contextlib.suppress(asyncio.CancelledError):
                        await pump

    async def test_log_route_enforces_origin_and_has_no_public_files(self):
        with self.assertRaises(WSServerHandshakeError):
            await self.client.ws_connect(
                self.server.make_url("/session"), origin="https://other.invalid", ssl=False
            )
        for path in ("/asr.jsonl", "/session.jsonl", "/trace.sock", "/credentials.yaml"):
            async with self.client.get(self.server.make_url(path), ssl=False) as response:
                self.assertEqual(response.status, 404)
        for path in ("/", "/audio.js", "/session.js", "/session.css"):
            async with self.client.get(self.server.make_url(path), ssl=False) as response:
                self.assertEqual(response.status, 200)
                self.assertEqual(response.headers["Cache-Control"], "no-store")

    async def test_duplex_and_local_stop(self):
        ws = await self.connect()
        incoming, outgoing = bytes(audio.MIC_BYTES), b"\x01\x00" * 1920
        await ws.send_bytes(incoming)
        self.assertEqual(await asyncio.wait_for(self.input.readexactly(len(incoming)), 2), incoming)
        self.speaker.write(len(outgoing).to_bytes(2, "big") + outgoing + b"\0\0")
        self.assertEqual(await ws.receive_bytes(timeout=2), outgoing)
        self.assertEqual(await ws.receive_str(timeout=2), "clear")
        self.speaker.close()
        self.assertEqual((await ws.receive(timeout=2)).type, WSMsgType.CLOSE)
        await asyncio.wait_for(self.desktop, 2)
        await self.connect(expected="offline")
        # The browser may acknowledge the close after the desktop has disconnected.
        self.assertEqual(
            [r["event"] for r in self.records if r["event"] != "browser_end"],
            ["armed", "paired", "mic", "first_reply", "clear", "closed"],
        )
        for row in self.records:
            self.assertEqual(
                set(row),
                {"at", "mono_ms", "link", "event", "mic_packets", "max_gap_ms", "reply_samples"},
            )
            self.assertTrue(all(type(v) is int for k, v in row.items() if k != "event"))

    async def test_only_one_same_origin_browser_can_pair(self):
        with self.assertRaises(WSServerHandshakeError):
            await self.connect(origin="https://other.invalid")
        await self.connect("bad", "invalid")
        ws = await self.connect()
        await self.connect(expected="busy")
        await ws.close()
        self.assertEqual(await asyncio.wait_for(self.input.read(), 2), b"")
        await asyncio.wait_for(self.desktop, 2)
        self.assertIsNone(self.relay.active)

    async def test_repeated_bad_codes_disarm(self):
        for _ in range(5):
            await self.connect("00000000", "invalid")
        await asyncio.wait_for(self.desktop, 2)
        await self.connect(expected="offline")

    async def test_browser_cannot_send_control_messages(self):
        ws = await self.connect()
        await ws.send_str('{"event":"control"}')
        self.assertEqual(await asyncio.wait_for(self.input.read(), 2), b"")
        await ws.close()

    async def test_bad_audio_size_disconnects_without_forwarding(self):
        ws = await self.connect()
        await ws.send_bytes(bytes(audio.MIC_BYTES - 1))
        self.assertEqual(await asyncio.wait_for(self.input.read(), 2), b"")
        await ws.close()

    async def test_pairing_deadline_closes_the_private_channel(self):
        self.relay.active.deadline.reschedule(0)
        await asyncio.wait_for(self.desktop, 2)
        self.assertIsNone(self.relay.active)
        self.assertEqual(await self.input.read(), b"")
