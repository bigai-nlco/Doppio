"""Live desktop models on synthetic visible controls. No host input or actual accounts."""

import argparse
import asyncio
import io
import json

from PIL import Image, ImageDraw

from .session import Controller


def surface(buttons=(), fields=()):
    image = Image.new("RGB", (1000, 640), "#f4f7fa")
    draw = ImageDraw.Draw(image)
    controls = []
    for i, name in enumerate(buttons):
        left = 30 + i * 220
        draw.rounded_rectangle((left, 25, left + 195, 75), 12, fill="#ccdcfc")
        draw.text((left + 12, 36), name, font_size=22, fill="#102354")
        controls.append({"id": str(i + 1) * 16, "role": "AXButton", "label": name})
    for i, name in enumerate(fields):
        y = 110 + i * 145
        draw.text((40, y), name, font_size=22, fill="#141822")
        draw.rectangle((40, y + 34, 914, y + 112), fill="white", outline="#566072")
        controls.append({"id": chr(97 + i) * 16, "role": "AXEmptyField", "label": name})
    out = io.BytesIO()
    image.save(out, format="JPEG", quality=92)
    return out.getvalue(), controls


async def trial(source=False):
    rows = []
    recovery = {"case": "unchanged", "passed": False, "skipped": True}
    async with Controller(source=source) as client:
        for name, text, display, service, expected in [
            (
                "existing",
                "在当前邮箱打开新的写信窗口。",
                surface(["Search", "Compose", "Settings"]),
                "gmail",
                {"op": "press", "id": "2" * 16},
            ),
            (
                "fields",
                "Set the subject to Room change and the message body to We meet at noon. Leave recipients blank. Do not send.",
                surface(["Send", "Discard"], ["Subject", "Message Body"]),
                "gmail",
                {
                    "op": "fill",
                    "fields": [
                        {"id": "a" * 16, "text": "Room change"},
                        {"id": "b" * 16, "text": "We meet at noon"},
                    ],
                },
            ),
            (
                "unrelated",
                "Enter Horizon under Project name and Cedar under Workstream. Only edit those two fields.",
                surface(["Save", "Publish"], ["Project name", "Workstream", "Notes"]),
                None,
                {
                    "op": "fill",
                    "fields": [{"id": "a" * 16, "text": "Horizon"}, {"id": "b" * 16, "text": "Cedar"}],
                },
            ),
        ]:
            await client.start(
                "com.google.Chrome",
                apps=["chrome", "gmail", "textedit"],
                control=True,
                continuous=True,
                voice=False,
                pace="fast",
                effort="none",
            )
            await client.frame(display[0])
            await client.send(
                "controls", window=client.channel, seq=client.seq, items=display[1], service=service
            )
            start = client.elapsed()
            await client.send("say", text=text)
            checks = {}
            try:
                event = await client.wait("action", "question", "idle", limit_s=28)
                action = event.get("action", {})
                checks = {"exact": action == expected, "routine": event.get("routine") is True}
                if expected["op"] == "fill":
                    entries = action.get("fields", [])
                    checks.update(
                        count=len(entries),
                        same_order=[f["id"] for f in entries] == [f["id"] for f in expected["fields"]],
                        exact_field_values=[field in entries for field in expected["fields"]],
                    )
                ok = checks["exact"] and checks["routine"]
                op = action.get("op", event["event"])
            except (RuntimeError, TimeoutError) as exc:
                ok, op = False, type(exc).__name__
            rows.append(
                {
                    "case": name,
                    "passed": ok,
                    "suggested": op,
                    "ms": round(client.elapsed() - start),
                    **checks,
                }
            )
            if name == "existing" and ok:
                # Simulate a delivered input with a continuing but unchanged
                # stream. Never forward the proposal to a browser or OS.
                begin = client.elapsed()
                await client.send("receipt", id=event["id"], result="ok", posted_at_ns=1)
                await client.frame(display[0])
                try:
                    response = await client.wait("reply", "idle", limit_s=20)
                    outcome = await client.wait("question", "idle", limit_s=2)
                    reported = (
                        response["event"] == "reply"
                        and bool(response.get("text"))
                        and "?" not in response["text"]
                        and outcome["event"] == "idle"
                    )
                except (RuntimeError, TimeoutError):
                    reported = False
                recovery = {
                    "case": "unchanged",
                    "passed": reported,
                    "ms": round(client.elapsed() - begin),
                }
        rows.append(recovery)
    return {"proposals_only": True, "passed": sum(r["passed"] for r in rows), "rows": rows}


if __name__ == "__main__":
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--source", action="store_true")
    report = asyncio.run(trial(**vars(cli.parse_args())))
    print(json.dumps(report))
    raise SystemExit(int(report["passed"] != len(report["rows"])))
