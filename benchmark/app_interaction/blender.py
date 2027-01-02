"""Launch an isolated local Blender and check its scene independently of the planner."""

import asyncio
import io
import json
import math
import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from PIL import Image

APP = Path("/Applications/Blender.app/Contents/MacOS/Blender")
BUNDLE = "org.blenderfoundation.blender"
ZERO = (0, 0, 0)
ONE = (1, 1, 1)


@dataclass(frozen=True)
class Step:
    request: str
    reference: tuple[str, ...]
    location: tuple = ZERO
    scale: tuple = ONE
    rotation: tuple = ZERO
    mode: str = "OBJECT"
    selected: bool = True
    click: bool = False


REFERENCES = ("blender.reference", "blender.reference_update")


def reference_steps(name, ratio):
    reverse = name == REFERENCES[1]
    source, target = ("左", "右") if reverse else ("右", "左")
    request = (
        f"参照{source}侧 Chrome 里的建筑示意图，在{target}侧 Blender 中，只沿全局 Z 轴缩放"
        "选中的默认立方体，做成图中的建筑主体比例并确认变换。"
    )
    first = Step(request, ("s", "z", str(ratio), "enter"), scale=(1, 1, ratio))
    if not reverse:
        return (first,)
    return first, Step(
        "左边 Chrome 的图更新了，基于刚才的结果在右边 Blender 里再把高度调到新图的比例，确认变换。",
        ("s", "z", "2", "enter"),
        scale=(1, 1, ratio * 2),
    )


CASES = {
    "blender.selection": (
        Step("单击三维视图区的空白位置，取消选择。", ("empty",), selected=False, click=True),
        Step("现在用鼠标单击选中画面里的立方体。", ("center",), click=True),
    ),
    "blender.translate": (
        Step(
            "将已选的立方体沿全局 X 轴正向移动 2 米，确认移动。",
            ("g", "x", "2", "enter"),
            location=(2, 0, 0),
        ),
    ),
    "blender.scale": (
        Step("把选中的立方体等比缩放到原来的两倍，并确认。", ("s", "2", "enter"), scale=(2, 2, 2)),
    ),
    "blender.rotate": (
        Step(
            "让选中的物体沿全局 Z 轴旋转 90 度并确认。",
            ("r", "z", "9", "0", "enter"),
            rotation=(0, 0, 90),
        ),
    ),
    "blender.mode": (
        Step("把当前选中的立方体切换到编辑模式。", ("tab",), mode="EDIT_MESH"),
        Step("切回物体模式，保留这个物体的选择。", ("tab",)),
    ),
    "blender.compound": (
        Step(
            "将选中的立方体沿 X 轴移动 2 米，然后等比放大为原来的两倍，完成两个操作。",
            ("g", "x", "2", "enter", "s", "2", "enter"),
            location=(2, 0, 0),
            scale=(2, 2, 2),
        ),
        Step(
            "保持刚才的位置和大小，再沿全局 Z 轴旋转 90 度。",
            ("r", "z", "9", "0", "enter"),
            location=(2, 0, 0),
            scale=(2, 2, 2),
            rotation=(0, 0, 90),
        ),
    ),
}


def checks(step, scene, ops):
    failed = []
    if not scene["intact"] or not scene["only"]:
        failed.append("unrelated_change")
    if scene["mode"] != step.mode or scene["modal"]:
        failed.append("mode_or_uncommitted")
    if scene["selected"] != step.selected or step.selected and not scene["active"]:
        failed.append("selection")
    for key in ("location", "rotation", "scale"):
        if not all(
            math.isclose(a, b, abs_tol=0.001)
            for a, b in zip(scene[key], getattr(step, key), strict=True)
        ):
            failed.append(key)
    if not ops or step.click and ops != ["click"]:
        failed.append("interaction")
    return failed


class NativeWindow:
    """One process and one private exchange directory. Never post global keys."""

    async def __aenter__(self):
        if not await asyncio.to_thread(APP.is_file):
            raise FileNotFoundError("Blender unavailable")
        self.temp = tempfile.TemporaryDirectory(prefix="doppio-app-")
        self.root = Path(self.temp.name)
        self.serial = 0
        env = {k: os.environ[k] for k in ("PATH", "LANG", "TMPDIR") if k in os.environ}
        for key in (
            "HOME",
            "BLENDER_USER_RESOURCES",
            "BLENDER_USER_CONFIG",
            "BLENDER_USER_SCRIPTS",
            "BLENDER_USER_EXTENSIONS",
            "TMPDIR",
        ):
            value = self.root / key
            value.mkdir()
            env[key] = str(value)
        self.child = await asyncio.create_subprocess_exec(
            str(APP),
            "--factory-startup",
            "--offline-mode",
            "--disable-autoexec",
            "-noaudio",
            "--enable-event-simulate",
            "--window-geometry",
            "64",
            "64",
            "1152",
            "768",
            "--python-exit-code",
            "8",
            "--python",
            str(Path(__file__).with_name("blender_window.py").absolute()),
            "--",
            str(self.root),
            cwd=self.root,
            env=env,
            stdin=asyncio.subprocess.DEVNULL,
            stdout=asyncio.subprocess.DEVNULL,
            stderr=asyncio.subprocess.DEVNULL,
        )
        try:
            await self.exchange("observe")
        except BaseException:
            await self.__aexit__(None, None, None)
            raise
        return self

    def write(self, kind, **args):
        self.serial += 1
        path = self.root / "input.tmp"
        path.write_text(json.dumps(dict(id=self.serial, kind=kind, **args)))
        path.replace(self.root / "input.json")

    async def exchange(self, kind, **args):
        self.write(kind, **args)
        result = self.root / "result.json"
        async with asyncio.timeout(20 if self.serial == 1 else 5):
            while not result.exists():
                if self.child.returncode is not None:
                    raise RuntimeError("startup")
                await asyncio.sleep(0.03)
            row = json.loads(result.read_bytes())
            result.unlink()
            if row.get("failure"):
                raise RuntimeError("window_" + row["failure"])
            if row["id"] != self.serial or row.get("blocked"):
                raise RuntimeError("viewport")
            self.scene = row["scene"]

    def jpeg(self):
        with Image.open(self.root / "view.png") as image:
            image.thumbnail((1280, 900))
            output = io.BytesIO()
            image.convert("RGB").save(output, "JPEG", quality=87)
            return output.getvalue()

    async def __aexit__(self, *args):
        if self.child.returncode is None:
            self.write("quit")
            try:
                await asyncio.wait_for(self.child.wait(), 3)
            except TimeoutError:
                if self.child.returncode is None:
                    self.child.terminate()
                try:
                    await asyncio.wait_for(self.child.wait(), 2)
                except TimeoutError:
                    self.child.kill()
                    await self.child.wait()
        self.temp.cleanup()
