"""Exercise the real controller against generated windows. No host input or capture."""

import argparse
import asyncio
import base64
import io
import json

from PIL import Image, ImageDraw

from .field_workflow import surface
from .session import Controller

FRONT = "1" * 16
TARGET = "2" * 16
OTHER = "3" * 16


def image_with_button(*buttons):
    jpeg, controls = surface(buttons or ("Add Layer Mask", "Layers"))
    with Image.open(io.BytesIO(jpeg)) as sheet:
        draw = ImageDraw.Draw(sheet)
        draw.text((60, 230), "Project: Orchid 472", font_size=40, fill="black")
        out = io.BytesIO()
        sheet.save(out, format="JPEG", quality=95)
        return out.getvalue(), controls


async def trial(source=False):
    rows = []
    live = {}
    details = {}
    async with Controller(source=source) as client:

        async def window(key, front, contents, app, duplicate=False):
            client.seq += 1
            entries = [
                {"name": "Notes", "key": FRONT, "front": front == FRONT},
                {"name": app, "key": TARGET, "front": front == TARGET},
            ]
            if duplicate:
                entries.append({"name": app, "key": OTHER, "front": front == OTHER})
            entries.sort(key=lambda entry: not entry["front"])
            client.channel = "surface-" + key
            live.clear()
            live.update(
                app="example." + (app if key != FRONT else "notes"),
                target=key,
                window=client.channel,
                foreground=front == key,
                windows=entries,
            )
            await client.send(
                "frame", seq=client.seq, **live, image=base64.b64encode(contents[0]).decode()
            )
            await client.send("controls", window=client.channel, seq=client.seq, items=contents[1])

        async def begin(app, duplicate=False):
            await client.start(control=True, continuous=True, pace="fast", effort="none", voice=False)
            await window(FRONT, FRONT, surface(["Unrelated"]), app, duplicate)

        async def select(instruction, present, app, contents, expected=TARGET):
            async def pulse():
                while True:
                    await asyncio.sleep(0.15)
                    client.seq += 1
                    await client.send("frame", seq=client.seq, **live)

            client.seq += 1
            first = client.seq
            await client.send("frame", seq=client.seq, **live)
            await client.send("say", text=instruction)
            sensor = asyncio.create_task(pulse())
            try:
                event = await client.wait("target_window", "question", "idle", "action", limit_s=20)
            finally:
                sensor.cancel()
                await asyncio.gather(sensor, return_exceptions=True)
            details.update(
                stage=event["event"], matched=event.get("key") == expected, present=event.get("present")
            )
            if not (
                event.get("key") == expected
                and event.get("present") is present
                and event.get("window") == client.channel
                and first <= event.get("seq", -1) <= client.seq
            ):
                raise RuntimeError("Wrong window request")
            await client.receipt(event, "")
            await window(expected, expected if present else FRONT, contents, app, expected == OTHER)

        async def assess(case, check):
            details.clear()
            start = client.elapsed()
            try:
                ok = bool(await check())
            except (TimeoutError, RuntimeError):
                ok = False
            rows.append({"case": case, "passed": ok, "ms": round(client.elapsed() - start), **details})
            return ok

        editor = image_with_button()

        async def read():
            await begin("GIMP")
            await select(
                "Read just the project name and number in the GIMP window. Keep it behind Notes.",
                False,
                "GIMP",
                editor,
            )
            reply = await client.wait("reply", "idle", "action", "question", limit_s=20)
            await client.wait("idle", limit_s=4)
            return "orchid" in reply.get("text", "").lower() and "472" in reply.get("text", "")

        async def guide():
            await select(
                "Bring that same editor to the front and circle its Add Layer Mask button.",
                True,
                "GIMP",
                editor,
            )
            overlay = await client.wait("overlay", "action", "question", "idle", limit_s=30)
            details["next"] = overlay["event"]
            if overlay.get("window") != client.channel:
                return False
            mark = any(
                m["shape"] == "ring" and 0.03 < m["x"] < 0.225 and 0.039 < m["y"] < 0.118
                for m in overlay["marks"]
            )
            await client.wait("idle", limit_s=4)
            await client.send("takeover", serial=1)
            cleared = await client.wait("overlay", "idle", limit_s=3)
            if cleared["event"] == "overlay":
                await client.wait("idle", limit_s=3)
            return mark and cleared.get("marks") == []

        async def button():
            await begin("QuickTime Player")
            panel = surface(["Next"])
            await select(
                "Press the Next button in QuickTime Player once in the background. Keep Notes in front.",
                False,
                "QuickTime Player",
                panel,
            )
            event = await client.wait("action", "question", "idle", limit_s=22)
            details["next"] = event.get("action", {}).get("op", event["event"])
            return (
                event.get("routine")
                and event.get("action") == {"op": "press", "id": panel[1][0]["id"]}
                and event["window"] == client.channel
            )

        async def ambiguous():
            await begin("Preview", duplicate=True)
            await client.send(
                "say", text="Read the project name and number in Preview in the background."
            )
            response = await client.wait(
                "reply", "question", "idle", "action", "target_window", limit_s=20
            )
            details["stage"] = response["event"]
            if response["event"] != "reply" or not response["text"].strip() or "?" in response["text"]:
                return False
            end = await client.wait("idle", "action", "target_window", "question", limit_s=3)
            return end["event"] == "idle"

        async def clarify():
            await select(
                "The second one.", False, "Preview", image_with_button("Zoom In"), expected=OTHER
            )
            result = await client.wait("reply", "idle", "action", "question", limit_s=20)
            return "orchid" in result.get("text", "").lower() and "472" in result.get("text", "")

        if await assess("read_background", read):
            await assess("show_guide_clear", guide)
        else:
            rows.append({"case": "show_guide_clear", "passed": False, "skipped": True})
        await assess("background_button", button)
        if await assess("ambiguous", ambiguous):
            await assess("ordinal_answer", clarify)
        else:
            rows.append({"case": "ordinal_answer", "passed": False, "skipped": True})
    return {
        "generated_windows": True,
        "host_actions": 0,
        "passed": sum(r["passed"] for r in rows),
        "rows": rows,
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    report = asyncio.run(trial(**vars(parser.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != len(report["rows"])))
