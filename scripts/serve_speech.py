"""Run disposable SGLang-Omni workers in the foreground on a user-owned GPU host."""

import argparse
import asyncio
import base64
import contextlib
import io
import ipaddress
import os
import shlex
import signal
import socket
import wave
from pathlib import Path

import aiohttp
from aiohttp import web

ASR = "Qwen/Qwen3-ASR-1.7B"
CUSTOM = "Qwen/Qwen3-TTS-12Hz-1.7B-CustomVoice"
BASE = "Qwen/Qwen3-TTS-12Hz-1.7B-Base"
LOCAL = "127.0.0.1"


def options(argv=None):
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--sglang-dir", type=Path, default=Path.cwd(), help="sglang-omni checkout")
    p.add_argument("--host", default=LOCAL, help="bind IPv4 address (default localhost)")
    p.add_argument("--asr-port", type=int, default=8000)
    p.add_argument("--tts-port", type=int, default=8001)
    p.add_argument("--only", choices=("asr", "tts"))
    p.add_argument("--asr-gpu", help="CUDA_VISIBLE_DEVICES for recognition")
    p.add_argument("--tts-gpu", help="CUDA_VISIBLE_DEVICES for synthesis")
    p.add_argument("--asr-config", type=Path, help="optional ASR pipeline YAML")
    p.add_argument("--asr-model-path", type=Path, help="local Qwen3-ASR checkpoint directory")
    p.add_argument("--tts-model-path", type=Path, help="local CustomVoice or Base checkpoint directory")
    p.add_argument("--reference-wav", type=Path, help="use Base with an authorized voice sample")
    p.add_argument("--reference-text-file", type=Path, help="optional UTF-8 transcript of that sample")
    p.add_argument("--dry-run", action="store_true", help="show commands without loading models")
    args = p.parse_args(argv)
    if args.host == "localhost":
        args.host = LOCAL
    try:
        ipaddress.IPv4Address(args.host)
    except ValueError:
        p.error("Use localhost or a literal IPv4 bind address.")
    if not all(1 <= x <= 65535 for x in [args.asr_port, args.tts_port]):
        p.error("Ports must be in 1..65535.")
    if not args.only and args.asr_port == args.tts_port:
        p.error("Use distinct ASR and TTS ports.")
    if args.reference_text_file and not args.reference_wav:
        p.error("--reference-text-file needs --reference-wav.")
    if args.reference_wav and args.only == "asr":
        p.error("Voice references require TTS.")
    args.sglang_dir = args.sglang_dir.resolve()
    return args


def command(args, role, internal_port=None):
    host = args.host
    config = None
    if role == "asr":
        model, port = ASR, args.asr_port
        if args.asr_config:
            config = args.asr_config.resolve()
    else:
        model, port = CUSTOM, args.tts_port
        filename = "qwen3_tts_1_7b_customvoice.yaml"
        if args.reference_wav:
            host, port, model = LOCAL, internal_port, BASE
            filename = "qwen3_tts_1_7b.yaml"
        config = args.sglang_dir / "examples" / "configs" / filename
    checkpoint = getattr(args, role + "_model_path")
    source = str(checkpoint.resolve()) if checkpoint else model
    cmd = ["sgl-omni", "serve", "--model-path", source, "--model-name", model]
    if config:
        cmd += ["--config", str(config)]
    if role == "asr":
        cmd += ["--enable-realtime"]
    return [*cmd, "--host", host, "--port", str(port)]


def reference(args):
    # Keep audio and transcript out of arguments, logs and the Mac configuration.
    with args.reference_wav.open("rb") as f:
        audio = f.read(8_000_001)
    if len(audio) > 8_000_000:
        raise ValueError("Use a WAV under 8 MB.")
    with wave.open(io.BytesIO(audio)) as f:
        if not 0 < f.getnframes() <= 30 * f.getframerate():
            raise ValueError("Use a non-empty WAV up to 30 seconds.")
    item = {"audio_path": "data:audio/wav;base64," + base64.b64encode(audio).decode("ascii")}
    if args.reference_text_file:
        with args.reference_text_file.open(encoding="utf8") as f:
            text = f.read(4097).strip()
        if not 0 < len(text) <= 4096:
            raise ValueError("Use a transcript of 1 to 4096 characters.")
        item["text"] = text
    return item


def reference_app(http, upstream, sample):
    """Base takes references per request. Expose only Doppio's PCM operation."""

    async def speak(request):
        try:
            data = await request.json()
        except ValueError:
            raise web.HTTPBadRequest() from None
        if (
            not isinstance(data, dict)
            or data.get("model") != BASE
            or not isinstance(data.get("input"), str)
            or not 0 < len(data["input"].strip()) <= 5000
            or data.get("response_format") != "pcm"
            or data.get("stream") is not True
            or not isinstance(data.get("language", ""), str)
        ):
            raise web.HTTPBadRequest()
        # Reconstruct the request so a client cannot supply a path, URL or voice reference.
        body = dict(
            model=BASE,
            voice="default",
            input=data["input"],
            stream=True,
            stream_format="audio",
            response_format="pcm",
            references=[sample],
        )
        if data.get("language"):
            body["language"] = data["language"]
        async with http.post(upstream + "/v1/audio/speech", json=body, allow_redirects=False) as res:
            if res.status != 200 or res.content_type not in {
                "audio/pcm",
                "audio/raw",
                "audio/l16",
                "application/octet-stream",
            }:
                raise web.HTTPBadGateway()
            response = web.StreamResponse(headers={"Content-Type": "audio/pcm"})
            await response.prepare(request)
            async for chunk in res.content.iter_any():
                await response.write(chunk)
            return response

    app = web.Application(client_max_size=65536)
    app.router.add_post("/v1/audio/speech", speak)
    return app


async def ready(http, role, url):
    """Require the actual ASR acknowledgement. Batch-only listeners are not ready."""
    if role == "asr":
        async with http.ws_connect(url + "/v1/realtime?intent=transcription") as ws:
            session = {"turn_detection": {"type": "server_vad"}, "decode_interval_ms": 600}
            await ws.send_json({"type": "session.update", "session": session})
            ack = await ws.receive_json()
            vad = ack.get("session", {}).get("turn_detection") or {}
            return ack.get("type") == "session.updated" and vad.get("type") == "server_vad"
    async with http.get(url + "/health", allow_redirects=False) as response:
        return response.status == 200


async def cleanup(children):
    for sig in (signal.SIGTERM, signal.SIGKILL):
        for proc in children.values():
            with contextlib.suppress(ProcessLookupError):
                os.killpg(proc.pid, sig)
        try:
            async with asyncio.timeout(15):
                await asyncio.gather(*(p.wait() for p in children.values()))
            return
        except TimeoutError:
            continue


async def run(args):
    roles = [args.only] if args.only else ["asr", "tts"]
    if args.host != LOCAL:
        print("Warning: unauthenticated speech services. Restrict network access.", flush=True)
    if args.dry_run:
        for role in roles:
            print(shlex.join(command(args, role, "<private-port>")))
        if args.reference_wav:
            print(f"Fixed reference adapter on {args.host}:{args.tts_port}")
        return
    sample = reference(args) if args.reference_wav else None
    children = {}
    runner = None
    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    loop.add_signal_handler(signal.SIGTERM, stop.set)
    try:
        async with aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=90)) as http:
            for role in roles:
                if stop.is_set():
                    return
                port = getattr(args, role + "_port")
                with socket.socket() as check:
                    check.bind((args.host, port))
                    if role == "tts" and sample:
                        with socket.socket() as private:
                            private.bind((LOCAL, 0))
                            internal = private.getsockname()[1]
                    else:
                        internal = None
                cmd = command(args, role, internal)
                env = os.environ.copy()
                if gpu := getattr(args, role + "_gpu"):
                    env["CUDA_VISIBLE_DEVICES"] = gpu
                children[role] = await asyncio.create_subprocess_exec(
                    *cmd, cwd=args.sglang_dir, env=env, start_new_session=True
                )
                address = LOCAL if internal or args.host == "0.0.0.0" else args.host
                url = f"http://{address}:{internal or port}"
                deadline = loop.time() + 1200
                while True:
                    if stop.is_set():
                        return
                    if any(p.returncode is not None for p in children.values()):
                        raise RuntimeError("A speech worker exited during startup.")
                    if loop.time() >= deadline:
                        raise RuntimeError(f"{role} did not become ready within 20 minutes.")
                    with contextlib.suppress(aiohttp.ClientError, TimeoutError):
                        async with asyncio.timeout(4):
                            if await ready(http, role, url):
                                break
                    await asyncio.sleep(1)
                if internal:
                    runner = web.AppRunner(
                        reference_app(http, url, sample), access_log=None, handler_cancellation=True
                    )
                    await runner.setup()
                    await web.TCPSite(runner, args.host, port).start()
                scheme = "ws" if role == "asr" else "http"
                print(f"{role.upper()} ready at {scheme}://{args.host}:{port}/v1", flush=True)
            while not stop.is_set():
                if any(p.returncode is not None for p in children.values()):
                    raise RuntimeError("A speech worker exited. Shutting down the remaining workers.")
                await asyncio.sleep(0.5)
    finally:
        if runner:
            await runner.cleanup()
        await cleanup(children)
        loop.remove_signal_handler(signal.SIGTERM)


if __name__ == "__main__":
    try:
        asyncio.run(run(options()))
    except KeyboardInterrupt:
        pass
    except (ValueError, wave.Error, EOFError):
        raise SystemExit("Check the WAV and its optional transcript.") from None
    except OSError:
        raise SystemExit(
            "Check the SGLang-Omni installation, input files and available ports."
        ) from None
    except RuntimeError as error:
        raise SystemExit(str(error)) from None
