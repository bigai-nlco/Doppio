"""Run only inside an isolated Blender. No paths, code or host events from a model."""

import json
import math
import re
import struct
import sys
import time
from pathlib import Path

import bpy
from bpy_extras.view3d_utils import location_3d_to_region_2d

NATIVE = "--native-input" in sys.argv
ROOT = Path(sys.argv[sys.argv.index("--") + 1])
KEYS = {
    "g": "G",
    "s": "S",
    "r": "R",
    "x": "X",
    "y": "Y",
    "z": "Z",
    "tab": "TAB",
    "enter": "RET",
    "minus": "MINUS",
    "period": "PERIOD",
}
KEYS.update(
    dict(zip("0123456789", "ZERO ONE TWO THREE FOUR FIVE SIX SEVEN EIGHT NINE".split(), strict=True))
)
prefs = bpy.context.preferences
prefs.use_preferences_save = False
prefs.view.show_splash = False
prefs.view.use_save_prompt = False
prefs.filepaths.use_auto_save_temporary_files = False
START = time.monotonic()
pending = None
queue = []
cursor = None
cube = bpy.context.scene.objects["Cube"]
baseline = {o.as_pointer(): o.matrix_world.copy() for o in bpy.context.scene.objects if o != cube}


def publish(payload):
    path = ROOT / "result.tmp"
    path.write_text(json.dumps(payload))
    path.replace(ROOT / "result.json")


def scene(window, area, region):
    context = bpy.context
    center = location_3d_to_region_2d(
        region, area.spaces.active.region_3d, cube.matrix_world.translation
    )
    objects = context.scene.objects
    others = {o.as_pointer(): o.matrix_world for o in objects if o != cube}
    with context.temp_override(window=window, area=area, region=region):
        if bpy.ops.screen.screenshot(filepath=str(ROOT / "view.png"), check_existing=False) != {
            "FINISHED"
        }:
            raise RuntimeError("No window")
    with (ROOT / "view.png").open("rb") as view:
        width, height = struct.unpack(">II", view.read(24)[16:24])
    return dict(
        parts=[(list(o.location), list(o.scale)) for o in objects if o.type == "MESH"],
        size=[width, height],
        viewport=[region.x, region.y, region.width, region.height],
        mode=context.mode,
        selected=cube.select_get(),
        active=context.view_layer.objects.active == cube,
        only=all(not o.select_get() for o in objects if o != cube),
        intact=len(objects) == 3
        and baseline == others
        and len(cube.data.vertices) == 8
        and len(cube.data.polygons) == 6,
        location=list(cube.location),
        scale=list(cube.scale),
        rotation=[math.degrees(x) for x in cube.rotation_euler],
        center=[(center.x + region.x) / width, 1 - (center.y + region.y) / height],
        modal=any(op.bl_idname.startswith("TRANSFORM_OT_") for op in window.modal_operators),
    )


def tick():
    global cursor, pending
    try:
        if time.monotonic() - START > 300:
            bpy.ops.wm.quit_blender()
            return None
        (window,) = bpy.context.window_manager.windows
        area = next(a for a in window.screen.areas if a.type == "VIEW_3D")
        region = next(r for r in area.regions if r.type == "WINDOW")
        if cursor is None:
            cursor = (region.x + region.width // 2, region.y + region.height // 2)
            if NATIVE:
                return 0.45
            window.event_simulate(type="MOUSEMOVE", value="NOTHING", x=cursor[0], y=cursor[1])
            return 0.45
        if queue:
            event = queue.pop(0)
            window.event_simulate(**event)
            area.tag_redraw()
            return 0.06 if queue else 0.23
        if pending is not None:
            publish({"id": pending, "scene": scene(window, area, region)})
            pending = None
            return 0.04
        file = ROOT / "input.json"
        if not file.exists():
            return 0.04
        entry = json.loads(file.read_bytes())
        file.unlink()
        pending = entry["id"]
        if entry["kind"] == "quit":
            bpy.ops.wm.quit_blender()
            return None
        if entry["kind"] == "observe":
            return 0.04
        if NATIVE:
            raise ValueError("Observation only")
        if entry["kind"] == "number":
            digits = entry["digits"]
            if not re.fullmatch(r"-?[0-9]{1,5}(?:\.[0-9]{1,4})?", digits) or not any(
                op.bl_idname.startswith("TRANSFORM_OT_") for op in window.modal_operators
            ):
                publish({"id": pending, "blocked": True})
                pending = None
                return 0.04
            for char in digits:
                kind = KEYS[{"-": "minus", ".": "period"}.get(char, char)]
                queue.append(dict(type=kind, value="PRESS", unicode=char, x=cursor[0], y=cursor[1]))
                queue.append(dict(type=kind, value="RELEASE", x=cursor[0], y=cursor[1]))
            return 0.01
        if entry["kind"] == "key":
            key = entry["key"]
            kind = KEYS[key]
            char = (
                key if key.isdigit() or key in {"-", "."} else {"minus": "-", "period": "."}.get(key, "")
            )
        elif entry["kind"] == "click":
            with (ROOT / "view.png").open("rb") as view:
                width, height = struct.unpack(">II", view.read(24)[16:24])
            x = round(width * entry["x"])
            y = round(height * (1 - entry["y"]))
            if not (
                region.x + 5 < x < region.x + region.width - 5
                and region.y + 5 < y < region.y + region.height - 5
            ):
                publish({"id": pending, "blocked": True})
                pending = None
                return 0.04
            cursor = (x, y)
            queue.append(dict(type="MOUSEMOVE", value="NOTHING", x=x, y=y))
            kind = "RIGHTMOUSE" if entry.get("button") == "right" else "LEFTMOUSE"
            char = ""
        else:
            raise ValueError("Unsupported event")
        queue.append(dict(type=kind, value="PRESS", unicode=char, x=cursor[0], y=cursor[1]))
        queue.append(dict(type=kind, value="RELEASE", x=cursor[0], y=cursor[1]))
        if entry["kind"] == "click" and entry.get("button") == "double":
            queue.extend(queue[-2:])
        return 0.01
    except Exception as exc:
        publish({"id": pending, "failure": type(exc).__name__})
        return None


bpy.app.timers.register(tick, first_interval=0.8)
