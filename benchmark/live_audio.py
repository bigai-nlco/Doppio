"""Short-lived LAN microphone for the separate Doppio Live development app."""

import argparse
import asyncio
import fcntl
import hashlib
import ipaddress
import json
import os
import re
import secrets
import ssl
import struct
import subprocess
import tempfile
import time
from contextlib import suppress
from dataclasses import dataclass, field
from pathlib import Path

from aiohttp import WSMsgType, web

from .live_session import MAX_RECORD

FILES = Path(__file__).resolve().with_suffix("")
STATE = FILES.parents[1] / "var/live-audio"
MIC_BYTES = 640  # 20 ms, mono s16le at 16 kHz
MAX_REPLY = 3840  # 80 ms at 24 kHz


def clock_ms():
    return time.monotonic_ns() // 1_000_000


def log_transport(record):
    path = STATE / "transport.jsonl"
    try:
        if path.exists() and path.stat().st_size >= 5_000_000:
            path.replace(STATE / "transport.previous.jsonl")
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_APPEND | os.O_NOFOLLOW, 0o600)
        with os.fdopen(fd, "a") as log:
            log.write(json.dumps(record) + "\n")
    except OSError:
        print("Audio timing log unavailable.", flush=True)


@dataclass
class Activation:
    code: bytes
    writer: asyncio.StreamWriter
    deadline: asyncio.Timeout
    tries: int = 5
    playback: bool = False
    browser: web.WebSocketResponse | None = None
    started: int = field(default_factory=clock_ms)
    last: int = 0
    packets: int = 0
    max_gap: int = 0
    reply_samples: int = 0
    paired_us: int = 0
    ticket: bytes = field(default=b"", repr=False)
    viewer: web.WebSocketResponse | None = None
    records: asyncio.Queue = field(default_factory=lambda: asyncio.Queue(maxsize=96))
    queued_bytes: int = 0


class Relay:
    def __init__(self, record=None):
        self.active: Activation | None = None
        self.record = record
        self.sources = set()

    def mark(self, activation, event):
        if self.record:
            self.record(
                dict(
                    at=int(time.time()),
                    mono_ms=clock_ms(),
                    link=activation.started,
                    event=event,
                    mic_packets=activation.packets,
                    max_gap_ms=activation.max_gap,
                    reply_samples=activation.reply_samples,
                )
            )

    async def desktop(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """The private Unix socket carries one code, then length-prefixed playback or a zero flush."""
        activation = None
        try:
            code = await asyncio.wait_for(reader.readexactly(8), 3)
            if not code.isdigit() or self.active is not None:
                return
            writer.transport.set_write_buffer_limits(high=MIC_BYTES * 10)
            async with asyncio.timeout(90) as deadline:
                activation = self.active = Activation(code, writer, deadline)
                self.mark(activation, "armed")
                while True:
                    size = int.from_bytes(await reader.readexactly(2), "big")
                    if size == 0xFFFF and activation.browser and activation.playback:
                        version, code, stream, serial = struct.unpack(
                            ">BBII", await reader.readexactly(10)
                        )
                        phases = ("start", "pause", "resume", "discard", "aside")
                        if version != 1 or code >= len(phases) or not serial:
                            return
                        async with asyncio.timeout(1):
                            await activation.browser.send_json(
                                dict(type="playback", phase=phases[code], stream=stream, serial=serial)
                            )
                        continue
                    if size > MAX_REPLY or size % 2 or activation.browser is None:
                        return
                    data = await reader.readexactly(size)
                    async with asyncio.timeout(1):
                        if size:
                            await activation.browser.send_bytes(data)
                            if not activation.reply_samples:
                                self.mark(activation, "first_reply")
                            activation.reply_samples += size // 2
                        else:
                            await activation.browser.send_str("clear")
                            self.mark(activation, "clear")
                            activation.reply_samples = 0
        except (asyncio.IncompleteReadError, OSError, TimeoutError):
            pass
        finally:
            writer.close()
            if activation and self.active is activation:
                self.active = None
                self.mark(activation, "closed")
                if activation.viewer is not None:
                    await activation.viewer.close()
                if activation.browser is not None:
                    await activation.browser.close()

    async def browser(self, request: web.Request):
        if not request.secure or request.headers.get("Origin") != f"https://{request.host}":
            raise web.HTTPForbidden()
        # aiohttp rejects frames at the limit. Require exactly MIC_BYTES below.
        ws = web.WebSocketResponse(max_msg_size=MIC_BYTES + 1, compress=False, timeout=1)
        await ws.prepare(request)
        owner = None
        try:
            async with asyncio.timeout(8):
                hello = await ws.receive()
            active = self.active
            if not active or active.writer.is_closing():
                await ws.send_str("offline")
            elif active.browser is not None:
                await ws.send_str("busy")
            elif hello.type != WSMsgType.TEXT or not secrets.compare_digest(
                hello.data.encode(), active.code
            ):
                active.tries -= 1
                if not active.tries:
                    active.writer.close()
                await ws.send_str("invalid")
            else:
                # Claim before yielding. Only a new local mic click can arm another browser.
                owner = active
                owner.browser = ws
                owner.playback = request.query.get("playback") == "1"
                owner.deadline.reschedule(None)
                owner.paired_us = time.monotonic_ns() // 1000
                self.mark(owner, "paired")
                await ws.send_str("ready")
                if request.query.get("session") == "1":
                    owner.ticket = secrets.token_urlsafe(32).encode()
                    await ws.send_json({"type": "session", "ticket": owner.ticket.decode()})
                loop = asyncio.get_running_loop()
                due = 0
                while not owner.writer.is_closing():
                    async with asyncio.timeout(3 if due else 30):
                        msg = await ws.receive()
                    if owner.playback and msg.type == WSMsgType.TEXT and len(msg.data) <= 160:
                        try:
                            event = json.loads(msg.data)
                            if (
                                not isinstance(event, dict)
                                or set(event) != {"phase", "stream", "serial", "samples"}
                                or event.get("phase")
                                not in (
                                    "pause",
                                    "resume",
                                    "drained",
                                )
                            ):
                                break
                            values = {key: event[key] for key in ("stream", "serial", "samples")}
                            if not all(type(v) is int and 0 <= v <= 0xFFFFFFFF for v in values.values()):
                                break
                        except (KeyError, ValueError):
                            break
                        if self.record:
                            self.record(
                                {"event": "playback_" + event["phase"], "mono_ms": clock_ms(), **values}
                            )
                        continue
                    if msg.type != WSMsgType.BINARY or len(msg.data) != MIC_BYTES:
                        self.mark(owner, "browser_end")
                        break
                    now = loop.time()
                    due = max(due, now) + 0.0195  # Small margin for device clock drift.
                    if due - now > 0.4:
                        self.mark(owner, "backlog")
                        break
                    owner.writer.write(msg.data)
                    async with asyncio.timeout(0.5):
                        await owner.writer.drain()
                    tick = clock_ms()
                    if owner.last:
                        owner.max_gap = max(owner.max_gap, tick - owner.last)
                    owner.last = tick
                    owner.packets += 1
                    if owner.packets == 1 or owner.packets % 50 == 0:
                        self.mark(owner, "mic")
                        owner.max_gap = 0
        except (OSError, TimeoutError):
            if owner:
                self.mark(owner, "transport_error")
        finally:
            if owner:
                # Drop unsent input on disconnect, even if the app stopped reading.
                owner.ticket = b""
                owner.writer.transport.abort()
            await ws.close()
        return ws

    async def events(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter):
        """One-way, owner-only Unix stream. Never replay a turn across pairing boundaries."""
        self.sources.add(writer)
        try:
            while line := await reader.readline():
                owner = self.active
                if not owner or (not owner.ticket and owner.viewer is None) or owner.writer.is_closing():
                    continue
                if owner.records.full() or owner.queued_bytes + len(line) > 5_000_000:
                    continue
                # The prefix and the data are sent together. Avoid JSON decoding a
                # large screenshot on the audio relay's event loop.
                started, sep, payload = line.partition(b" ")
                if (
                    not sep
                    or not started.isdigit()
                    or len(started) > 20
                    or int(started) < owner.paired_us
                    or not payload.startswith(b"{")
                ):
                    continue
                owner.records.put_nowait(payload)
                owner.queued_bytes += len(payload)
        except (OSError, ValueError):
            pass
        finally:
            self.sources.discard(writer)
            writer.close()

    async def log_browser(self, request: web.Request):
        if not request.secure or request.headers.get("Origin") != f"https://{request.host}":
            raise web.HTTPForbidden()
        ws = web.WebSocketResponse(max_msg_size=96, compress=False, timeout=1)
        await ws.prepare(request)
        sender = None
        try:
            hello = await ws.receive(timeout=8)
            owner = self.active
            if (
                not owner
                or not owner.ticket
                or owner.writer.is_closing()
                or owner.browser is None
                or owner.browser.closed
                or hello.type != WSMsgType.TEXT
                or not secrets.compare_digest(hello.data.encode(), owner.ticket)
            ):
                await ws.close(code=1008)
                return ws
            owner.ticket = b""
            owner.viewer = ws
            await ws.send_str("ready" if self.sources else "waiting")

            async def forward():
                try:
                    while owner is self.active and not owner.writer.is_closing():
                        data = await owner.records.get()
                        owner.queued_bytes -= len(data)
                        async with asyncio.timeout(3):
                            await ws.send_str(data.decode())
                except (OSError, TimeoutError, UnicodeError):
                    await ws.close()

            sender = asyncio.create_task(forward())
            # The diagnostic connection is strictly read-only after the ticket.
            await ws.receive()
        except (OSError, TimeoutError):
            pass
        finally:
            if sender:
                owner.viewer = None
                sender.cancel()
                with suppress(asyncio.CancelledError):
                    await sender
            await ws.close()
        return ws


def application(relay: Relay):
    @web.middleware
    async def lan_only(request, handler):
        if not request.remote or not ipaddress.ip_address(request.remote).is_private:
            raise web.HTTPForbidden()
        return await handler(request)

    app = web.Application(middlewares=[lan_only])

    async def page(request):
        return web.FileResponse(
            FILES / (request.path[1:] or "index.html"),
            headers={
                "Cache-Control": "no-store",
                "Permissions-Policy": "microphone=(self), camera=()",
                "Content-Security-Policy": (
                    "default-src 'self'; connect-src 'self' wss:; "
                    "style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'"
                ),
            },
        )

    for path in ("/", "/audio.js", "/player.js", "/mic.js", "/session.js", "/session.css"):
        app.router.add_get(path, page)
    app.router.add_get("/audio", relay.browser)
    app.router.add_get("/session", relay.log_browser)
    return app


def tls(addresses: list[str]):
    """Keep the temporary private key only long enough to load the TLS context."""
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    names = ",".join(["DNS:localhost", "IP:127.0.0.1", *(f"IP:{ip}" for ip in addresses)])
    with tempfile.TemporaryDirectory(dir=STATE) as tmp:
        key, cert = Path(tmp) / "key.pem", Path(tmp) / "cert.pem"
        subprocess.run(
            [
                "openssl",
                "req",
                "-x509",
                "-newkey",
                "rsa:2048",
                "-nodes",
                "-days",
                "1",
                "-subj",
                "/CN=Doppio Live",
                "-addext",
                f"subjectAltName={names}",
                "-addext",
                "basicConstraints=critical,CA:FALSE",
                "-addext",
                "extendedKeyUsage=serverAuth",
                "-keyout",
                key,
                "-out",
                cert,
            ],
            check=True,
            stderr=subprocess.DEVNULL,
        )
        context.load_cert_chain(cert, key)
        der = ssl.PEM_cert_to_DER_cert(cert.read_text())
        print("TLS SHA-256", hashlib.sha256(der).hexdigest())
    return context


async def serve(port, minutes, context):
    relay = Relay(log_transport)
    runner = web.AppRunner(application(relay), access_log=None, shutdown_timeout=1)
    await runner.setup()
    try:
        await web.TCPSite(runner, "0.0.0.0", port, ssl_context=context).start()
        async with (
            await asyncio.start_unix_server(relay.desktop, STATE / "native.sock"),
            await asyncio.start_unix_server(relay.events, STATE / "trace.sock", limit=MAX_RECORD),
        ):
            print(f"Listening on 0.0.0.0:{port} for {minutes} minutes. Ctrl+C to stop.", flush=True)
            try:
                await asyncio.sleep(minutes * 60)
            finally:
                # Server.__aexit__ waits for active clients on Python 3.13.
                if relay.active:
                    relay.active.writer.transport.abort()
                for source in relay.sources:
                    source.close()
    finally:
        await runner.cleanup()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--port", type=int, default=8765)
    parser.add_argument("--minutes", type=int, default=120)
    args = parser.parse_args()
    STATE.mkdir(mode=0o700, parents=True, exist_ok=True)
    with (STATE / "server.lock").open("a") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        interfaces = subprocess.check_output(["/sbin/ifconfig", "-a"], text=True)
        addresses = [
            ip
            for ip in re.findall(r"\binet ([0-9.]+)", interfaces)
            if ipaddress.ip_address(ip).is_private and not ipaddress.ip_address(ip).is_loopback
        ]
        for ip in addresses:
            print(f"https://{ip}:{args.port}/")
        try:
            asyncio.run(serve(args.port, args.minutes, tls(addresses)))
        except KeyboardInterrupt:
            pass


if __name__ == "__main__":
    main()
