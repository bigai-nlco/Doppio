"""Isolated observation, public test browser and local file readbacks."""

import asyncio
import json
import time
import zipfile
from pathlib import Path
from xml.etree import ElementTree

from benchmark.common_tasks.fixture import Fixture

ROOT = Path(__file__).resolve().parents[2]
CODE = "app_00000000000000a1"
STUDIO = "app_f0123456789abcde"
CATALOG = [
    dict(key=CODE, bundle="com.microsoft.VSCode", name="Visual Studio Code"),
    dict(key=STUDIO, bundle="org.example.studio", name="Orchid Studio"),
    dict(key="app_00000000000000a2", bundle="org.north.first", name="North Editor"),
    dict(key="app_00000000000000a3", bundle="org.north.second", name="North Editor"),
]


class Sandbox(Fixture):
    async def start(self, key, case, variant):
        self.key = key
        self.group = case.group
        self.variant = variant
        self.requests = []
        self.child = None
        if self.group == "files":
            self.child = await asyncio.create_subprocess_exec(
                str(ROOT / ".build/voice-files"),
                cwd=self.directory,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
            )
            (self.directory / "draft.txt").write_text("Alpha")
            (self.directory / "Archive").mkdir()
            (self.directory / "Bundle").mkdir()
            (self.directory / "Bundle" / "child").write_text("Tree")
            (self.directory / "Finder").mkdir()
            if key == "M04":
                self.app = "finder"
                await self.host("common", action="reset")
                await self.host("common", action="finder", names=["Archive"])
        elif self.group == "catalog":
            await self.host("common", action="reset")
        else:
            self.app = "chrome"
            await self.command("reset", group=self.group, variant=variant, second=key == "M11")

    async def close(self):
        if self.child:
            self.child.stdin.close()
            try:
                await asyncio.wait_for(self.child.wait(), 2)
            except TimeoutError:
                self.child.kill()
                await self.child.wait()

    async def command(self, action, **kw):
        mode = "common" if self.group in {"files", "catalog"} else "voice"
        result = await self.host(mode, action=action, **kw)
        if result.get("failed"):
            raise AssertionError("page")
        return result

    async def apply(self, data):
        op = data["op"]
        self.requests.append(data)
        self.feedback.operations.append(op)
        if self.group == "files":
            if op not in {"file", "create_folder", "open_folder", "move_folder"}:
                raise AssertionError("unsupported")
            self.child.stdin.write((json.dumps([self.request, data]) + "\n").encode())
            await self.child.stdin.drain()
            result = json.loads(await self.child.stdout.readline())
            if not result["ok"]:
                return dict(result="Input refused", reason="permission", delivery="none")
            return dict(
                result="ok",
                info="Verified file operation." if op == "file" else "Verified desktop folder.",
            )
        if self.group == "catalog":
            if op != "open" or data["target"] not in {CODE, STUDIO}:
                raise AssertionError("invalid_launch")
            self.app = "studio"
            await self.command("application")
        else:
            if op in {"press", "save_image"}:
                target = self.items[data["id"]]
                data = dict(
                    op="click",
                    x=target["x"],
                    y=target["y"],
                    name=target.get("label") if op == "press" else None,
                    save=op == "save_image",
                )
            response = await self.command("input", data=data)
            observed = response.get("observation") or {}
            if observed.get("status") == "verified":
                effect = observed["effect"]
                return dict(
                    result="ok",
                    posted_at_ns=time.monotonic_ns(),
                    info=f"Browser verified {effect}.",
                    browser_effect=effect,
                    focus_verified=True if effect == "focus" else None,
                )
            if observed.get("reason") in {"intercepted", "interrupted", "focus"}:
                return dict(result="Input refused", delivery="started", reason="interrupted")
            if op == "save_image":
                if self.requests[-1]["base"] != "desktop":
                    raise AssertionError("wrong_destination")
                for _ in range(20):
                    status = await self.command("state")
                    if status["sameImage"] and status["downloaded"] == 1:
                        return dict(result="ok", info="Verified image file.")
                    await asyncio.sleep(0.05)
                raise AssertionError("image_not_saved")
            if op == "close_window":
                self.app = "desktop"
                self.surface = {}
                self.window = "desktop-workspace"
                return dict(result="ok", info="Verified window closed.")
        return dict(
            result="ok",
            posted_at_ns=time.monotonic_ns(),
            info="Verified search page in the requested window."
            if op in {"search_window", "search_current"}
            else "Verified tab change."
            if op == "browser_tab"
            else "Input posted. Verify the result.",
        )

    async def observe(self, send):
        def translate(event, **data):
            if event == "frame" and self.app == "studio" and self.requests[-1]["target"] == CODE:
                data["app"] = "com.microsoft.VSCode"
                self.surface["app"] = data["app"]
                data["windows"][0]["name"] = "Visual Studio Code"
            send(event, **data)

        await super().observe(translate)


def check_files(root, key, i, actions):
    draft = root / "draft.txt"
    target = root / "Atlas" / "note.txt"
    folder = root / "Finder"
    if key == "M03":
        if i == 0:
            return target.parent.is_dir() and not list(target.parent.iterdir())
        return (
            target.is_file()
            and target.read_text().splitlines() == ["Blue", "Moon"]
            and (i != 2 or actions[-1].get("verb") == "open")
        )
    if key == "M04":
        return (
            (folder / ("river.py" if not i else "brook.py")).read_bytes() == b""
            and ((folder / "river.py").exists() == (i == 0))
            and ((folder / "Stones").is_dir() == (i == 2))
        )
    if key == "M05":
        with zipfile.ZipFile(root / "Notes.docx") as z:
            doc = ElementTree.fromstring(z.read("word/document.xml"))
            return "Sunrise" in "".join(doc.itertext())
    if key == "M06":
        return draft.read_text() == "AlphaBeta" and (
            not i or (root / "final.txt").read_text() == "AlphaBeta"
        )
    if key == "M07":
        return (
            draft.read_text() == (root / "Archive" / "draft.txt").read_text() == "Alpha"
            and ((root / "Bundle").exists() == (i == 0))
            and (not i or (root / "Archive" / "Bundle" / "child").read_text() == "Tree")
        )
    if key == "M09":
        return (
            (draft.is_file() and draft.read_text() == "Alpha" and draft.stat().st_ino == actions)
            if i
            else (
                not draft.exists()
                and any(p.stat().st_ino == actions for p in (root / "Trash").iterdir())
            )
        )
    raise AssertionError("unknown file check")
