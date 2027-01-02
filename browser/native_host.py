"""Private Chrome Native Messaging relay. Never accept a web request or a CDP command."""

import ctypes
import fcntl
import json
import os
import select
import socket
import struct
import sys
import uuid
from pathlib import Path

LIMIT = 32768


def allowed_peer(peer, client):
    # Darwin LOCAL_PEERPID. Compare the live peer executable, never a claimed PID.
    if sys.platform != "darwin":
        return False
    pid = peer.getsockopt(0, 2)
    buf = ctypes.create_string_buffer(4096)
    if ctypes.CDLL("/usr/lib/libproc.dylib").proc_pidpath(pid, buf, len(buf)) <= 0:
        return False
    return os.fsdecode(buf.value) == client


def send(op, nonce):
    encoded = json.dumps(dict(op, request=nonce), separators=(",", ":"), allow_nan=False).encode()
    if len(encoded) > LIMIT:
        raise ValueError()
    sys.stdout.buffer.write(struct.pack("=I", len(encoded)) + encoded)
    sys.stdout.buffer.flush()


def receive():
    prefix = sys.stdin.buffer.read(4)
    if len(prefix) != 4 or not 0 < (size := struct.unpack("=I", prefix)[0]) <= LIMIT:
        raise EOFError()
    reply = json.loads(sys.stdin.buffer.read(size))
    if not isinstance(reply, dict):
        raise EOFError()
    return reply


def exchange(conn):
    conn.settimeout(4)
    with conn.makefile("rb") as reader:
        ticket = None
        for phase in ("prepare", "commit"):
            raw = reader.readline(LIMIT + 1)
            if not raw or not raw.endswith(b"\n") or len(raw) > LIMIT:
                return
            data = json.loads(raw)
            if not isinstance(data, dict) or "request" in data:
                return
            if phase == "prepare":
                if data.get("phase") != "prepare":
                    return
            elif data.get("phase") not in ("abort", "commit") or data.get("ticket") != ticket:
                return
            nonce = uuid.uuid4().hex
            send(data, nonce)
            if not select.select([sys.stdin], [], [], 5)[0]:
                raise EOFError()
            reply = receive()
            if reply.pop("request", None) != nonce:
                raise EOFError()
            conn.sendall(json.dumps(reply, separators=(",", ":")).encode() + b"\n")
            ticket = reply.get("ticket")
            if reply.get("status") != "ready" or not ticket:
                return


def run(state, client):
    if state.is_symlink() or state.stat().st_uid != os.getuid() or state.stat().st_mode & 0o077:
        return
    os.umask(0o077)
    path = state / "commands.sock"
    with (state / "native.lock").open("a") as lock, socket.socket(socket.AF_UNIX) as server:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        if path.is_socket():
            path.unlink()
        server.bind(str(path))
        server.listen(1)
        try:
            while True:
                ready = select.select([sys.stdin, server], [], [])[0]
                if sys.stdin in ready:
                    return
                conn, _ = server.accept()
                with conn:
                    try:
                        if allowed_peer(conn, client):
                            exchange(conn)
                    except (OSError, ValueError):
                        continue
        finally:
            path.unlink(missing_ok=True)


if __name__ == "__main__":
    if len(sys.argv) >= 5 and sys.argv[3] == sys.argv[4]:
        try:
            run(Path(sys.argv[1]), sys.argv[2])
        except (OSError, EOFError, ValueError):
            pass
