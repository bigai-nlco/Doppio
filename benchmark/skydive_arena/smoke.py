"""Loopback fixtures for one unscored browser check. No inference or transcription."""

import asyncio
import base64
import json
import os
import tempfile
from contextlib import asynccontextmanager
from pathlib import Path

from aiohttp import WSMsgType, web


class Probe:
    """Exercise the real service protocols with one Start click and no game actions."""

    def __init__(self):
        self.env = {}
        self.started = False
        self.saw_image = False
        self.remembered = asyncio.Event()
        self.heard = asyncio.Event()
        self.blocks = self.audible = 0

    async def decide(self, request):
        data = await request.json()
        ref = data["state"].get("observation")
        asset = data.get("assets", {}).get(ref, {})
        if asset.get("type") == "image" and asset.get("data_base64"):
            self.saw_image = True
        votes = dict(routing="general", direct_target="plan", direct_scope="other", completion="done")
        answers = {}
        for key, question in data["questions"].items():
            choice = votes.get(key)
            if choice not in question["criteria"]:
                raise web.HTTPBadRequest()
            answers[key] = dict(
                choice=choice, probabilities={k: int(k == choice) for k in question["criteria"]}
            )
        memory = data["state"].get("session_memory", {}).get("execution", {})
        if any(e.get("op") == "click" for e in memory.get("recent_effects", [])):
            self.remembered.set()
        return web.json_response({"answers": answers})

    async def plan(self, request):
        await request.read()
        if self.started:
            raise web.HTTPBadRequest()
        self.started = True
        # One fixture point on Start in the pinned viewport. Never inspect the game.
        delta = json.dumps({"actions": [dict(op="click", x=0.50, y=0.69)]})
        events = [
            dict(type="response.output_text.delta", delta=delta),
            dict(type="response.completed", response=dict(status="completed")),
        ]
        return web.Response(
            text="".join("data: " + json.dumps(e) + "\n\n" for e in events),
            content_type="text/event-stream",
        )

    async def listen(self, request):
        ws = web.WebSocketResponse(max_msg_size=65536)
        await ws.prepare(request)
        update = await ws.receive_json()
        if update.get("type") != "session.update" or request.query.get("intent") != "transcription":
            await ws.close()
            return ws
        await ws.send_json(dict(type="session.updated", session=update["session"]))
        async for message in ws:
            if message.type != WSMsgType.TEXT:
                break
            record = message.json()
            block = base64.b64decode(record["audio"], validate=True)
            if record.get("type") != "input_audio_buffer.append" or len(block) != 640:
                await ws.close()
                break
            self.blocks += 1
            if any(block):
                self.audible += 1
                self.heard.set()
        return ws

    def report(self, result):
        # Never expose a fixture's score as a model result.
        if result["status"] != "scored":
            return result
        if not (self.started and self.saw_image and self.remembered.is_set() and self.heard.is_set()):
            return dict(game=result["game"], status="incomplete", reason="offline checks")
        return dict(
            game=result["game"],
            status="checked",
            blocks=self.blocks,
            audible_blocks=self.audible,
            decision_image=self.saw_image,
            remembered_click=True,
        )


@asynccontextmanager
async def loopback():
    """Give the service a temporary local-only profile, independent of operator settings."""
    probe = Probe()
    app = web.Application(client_max_size=5 * 1024 * 1024)
    app.add_routes(
        [
            web.post("/v1/systemone", probe.decide),
            web.post("/v1/responses", probe.plan),
            web.get("/v1/realtime", probe.listen),
        ]
    )
    server = web.AppRunner(app, access_log=None)
    await server.setup()
    try:
        await web.TCPSite(server, "127.0.0.1", 0).start()
        address = f"127.0.0.1:{server.addresses[0][1]}"
        http = dict(base_url="http://" + address, model="stub")
        profile = dict(
            local_only=True,
            decision=dict(**http, images=True),
            reasoning=http,
            tts=dict(**http, wire="sglang"),
            asr=dict(base_url="ws://" + address, model="stub", wire="sglang", language="zh"),
        )
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "offline.yaml"
            path.write_text(json.dumps(profile), encoding="utf-8")
            # Scope the profile to this child. Never inherit provider variables
            # or replace the parent environment while the game is running.
            probe.env = {
                key: value
                for key, value in os.environ.items()
                if key.upper() in {"SYSTEMROOT", "PATH", "TEMP", "TMP", "TMPDIR", "LANG"}
            }
            probe.env.update(
                DOPPIO_CONFIG=str(path),
                DOPPIO_ENV=str(path.with_suffix(".empty")),
                PYTHONUTF8="1",
            )
            yield probe
    finally:
        await server.cleanup()
