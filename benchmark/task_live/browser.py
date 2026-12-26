"""Use only a fresh headless Linux Chromium profile, with a self-contained data URL."""

import asyncio
import base64
import json
import os
import shutil
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

import aiohttp

W, H = 960, 600


class Tab:
    def __init__(self, ws):
        self.ws = ws
        self.index = 0

    async def call(self, method, **params):
        self.index += 1
        await self.ws.send_json(dict(id=self.index, method=method, params=params))
        while True:
            response = await self.ws.receive_json(timeout=6)
            if response.get("id") == self.index:
                if "error" in response:
                    raise RuntimeError("browser operation failed")
                return response["result"]

    async def js(self, expression):
        res = await self.call("Runtime.evaluate", expression=expression, returnByValue=True)
        if "exceptionDetails" in res:
            raise ValueError("local fixture script failed")
        return res["result"].get("value")

    async def read(self):
        return await self.js("inspectReport()")

    async def click(self, x, y):
        for t in ["mousePressed", "mouseReleased"]:
            await self.call(
                "Input.dispatchMouseEvent", type=t, x=x * W, y=y * H, button="left", clickCount=1
            )

    async def manual(self, label):
        await self.js(
            "Array.from(document.querySelectorAll('button')).find(b=>b.textContent==="
            + json.dumps(label)
            + ").click()"
        )

    async def reset(self, page):
        await self.js("resetReport(" + str(page) + ")")

    async def shot(self):
        return (await self.call("Page.captureScreenshot", format="jpeg", quality=92))["data"]


@asynccontextmanager
async def browser():
    prof = Path.home() / "snap/chromium/common" / ("doppio-eval-" + uuid.uuid4().hex)
    if not prof.parent.is_dir():
        raise RuntimeError("This runner requires Linux Chromium snap initialized for the current user.")
    prof.mkdir(mode=0o700)
    proc = None
    try:
        proc = await asyncio.create_subprocess_exec(
            "chromium",
            "--headless",
            "--no-first-run",
            "--disable-background-networking",
            "--disable-extensions",
            "--disable-sync",
            "--no-default-browser-check",
            "--host-resolver-rules=MAP * ~NOTFOUND",
            "--user-data-dir=" + str(prof),
            "--remote-debugging-port=0",
            "--remote-debugging-address=127.0.0.1",
            "about:blank",
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
            env={
                k: v
                for k, v in os.environ.items()
                if k in ("PATH", "HOME", "LANG", "USER", "XDG_RUNTIME_DIR", "LOGNAME")
            },
        )
        async with asyncio.timeout(20):
            while not (prof / "DevToolsActivePort").exists():
                if proc.returncode is not None:
                    raise RuntimeError("browser exited")
                await asyncio.sleep(0.1)
        port = int((prof / "DevToolsActivePort").read_text().splitlines()[0])
        async with aiohttp.ClientSession(trust_env=False) as s:
            async with s.get(f"http://127.0.0.1:{port}/json/list") as res:
                tabs = await res.json()
            link = next(t["webSocketDebuggerUrl"] for t in tabs if t["type"] == "page")
            if not link.startswith(f"ws://127.0.0.1:{port}/"):
                raise RuntimeError("Unexpected browser endpoint")
            async with s.ws_connect(link) as ws:
                tab = Tab(ws)
                await tab.call(
                    "Emulation.setDeviceMetricsOverride",
                    width=W,
                    height=H,
                    deviceScaleFactor=1,
                    mobile=False,
                )
                html = Path(__file__).with_name("report.html").read_text()
                await tab.call(
                    "Page.navigate",
                    url="data:text/html;base64," + base64.b64encode(html.encode()).decode(),
                )
                await asyncio.sleep(0.35)
                if (await tab.read())[:3] != ["All", "Q1", "Table"]:
                    raise RuntimeError("Unexpected report initial state")
                yield tab
    finally:
        if proc is not None and proc.returncode is None:
            proc.terminate()
            try:
                await asyncio.wait_for(proc.wait(), 6)
            except TimeoutError:
                proc.kill()
                await proc.wait()
        shutil.rmtree(prof)
