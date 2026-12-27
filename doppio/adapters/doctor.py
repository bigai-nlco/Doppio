"""Offline configuration check and explicitly requested provider checks."""

import asyncio
import time

from .. import batch
from ..config import SERVICES, config_path
from ..domain.decisions import question
from ..providers import elevenlabs, sglang
from ..services.session import describe
from ..speech import asr_session, socket, synthesize


async def doctor(models, live):
    print(f"Config   {config_path()}")

    async def probe(name):
        cfg = getattr(models.config, name)
        status = "configured"
        start = time.monotonic()
        try:
            if cfg.needs_key and not cfg.key:
                status = f"missing api_key or {cfg.key_env}"
            elif live:
                async with asyncio.timeout(40):
                    if name == "decision":
                        await models.ask(
                            {"word": "blue"},
                            {"color": question("Which color?", {"blue": "Blue", "red": "Red"})},
                        )
                    elif name == "reasoning":
                        await models.reason({"current_request": "Reply OK and finish."}, mode="guide")
                    elif name == "tts":
                        stream = synthesize(models.pool[name], cfg, "Hello.")
                        try:
                            if not await anext(stream):
                                raise ValueError("No PCM")
                        finally:
                            await stream.aclose()
                    elif cfg.wire == "batch":
                        await batch.transcribe(models.pool[name], cfg, bytes(16000))
                        await models.detector.warm()
                    elif cfg.wire == "elevenlabs":
                        async with elevenlabs.socket(models.pool[name], cfg):
                            pass
                    elif cfg.wire == "sglang":
                        async with sglang.socket(models.pool[name], cfg):
                            pass
                    else:
                        async with socket(models.pool[name], cfg, asr_session(cfg)):
                            pass
                status = f"connected ({(time.monotonic() - start) * 1000:.0f} ms)"
        except Exception as exc:
            status = describe(exc)
        print(f"{name:9} {cfg.model} · {cfg.base_url} · {status}")
        return status == "configured" or status.startswith("connected")

    return int(not all(await asyncio.gather(*(probe(n) for n in SERVICES))))
