"""Interrupt a spoken background read with a visual request for the same window.

Only generated surfaces and Qwen input. The harness acknowledges window selection
and rejects every proposed desktop action. No desktop writer or sound devices.
"""

import argparse
import asyncio
import base64
import json

from .desktop_voice import sensors, spoken_clips
from .prepare_voice import words
from .session import Controller
from .window_tasks import FRONT, TARGET, image_with_button, surface


async def trial(source=False):
    prompts = (
        "请在后台看一下预览窗口，读出项目名称和编号，再详细介绍一下布局。不要切换窗口。",
        "等一下，把刚才那个窗口切到前面，用圆圈标出向左旋转的按钮。",
    )
    clips = await spoken_clips(prompts)
    views = {FRONT: surface(["Notes"]), TARGET: image_with_button("Rotate Left", "Share")}
    selected = front = FRONT
    last = None
    speaking = asyncio.Event()
    read_turn = None
    cutoff = None
    commits = []
    report = {
        "passed": False,
        "generated": True,
        "host_actions": 0,
        "proposals": 0,
        "unexpected_actions": [],
        "exact_transcripts": 0,
        "late_pcm": 0,
        "stage": "start",
    }

    def observe(event):
        nonlocal cutoff
        if event["event"] == "utterance":
            if len(commits) < len(prompts) and words(event["text"]) == words(prompts[len(commits)]):
                report["exact_transcripts"] += 1
            commits.append(event["turn"])
        elif event["event"] == "action":
            report["proposals"] += 1
            report["unexpected_actions"].append(
                {"op": event["action"]["op"], "routine": event.get("routine") is True}
            )
        elif event["event"] == "pcm" and event["turn"] == read_turn:
            speaking.set()
            if cutoff is not None:
                report["late_pcm"] += 1
        elif event["event"] == "pcm_end" and event["turn"] == read_turn:
            report["first_reply_finished"] = True
        elif event["event"] == "invalidate" and speaking.is_set() and cutoff is None:
            cutoff = event["at_ms"]

    async with Controller(source=source, observer=observe) as client:

        async def publish():
            nonlocal last
            image, controls = views[selected]
            view = (selected, front)
            client.seq += 1
            client.channel = "generated-" + selected
            directory = [
                {"name": "Notes", "key": FRONT, "front": front == FRONT},
                {"name": "预览", "key": TARGET, "front": front == TARGET},
            ]
            directory.sort(key=lambda entry: not entry["front"])
            await client.send(
                "frame",
                app="example.notes" if selected == FRONT else "example.preview",
                windows=directory,
                window=client.channel,
                seq=client.seq,
                target=selected,
                foreground=selected == front,
                image="" if last == view else base64.b64encode(image).decode(),
            )
            if last != view:
                await client.send("controls", window=client.channel, seq=client.seq, items=controls)
            last = view

        async def route(transcript, show):
            nonlocal selected, front
            event = await client.wait("target_window", "question", "reply", "idle", limit_s=15)
            if (
                event["event"] != "target_window"
                or event["turn"] != transcript["turn"]
                or event["key"] != TARGET
                or event["present"] is not show
            ):
                raise RuntimeError("Incorrect window selection")
            await client.receipt(event, "")
            selected = TARGET
            if show:
                front = TARGET
            return round(event["at_ms"] - transcript["at_ms"])

        await client.start(
            mic=True, control=True, continuous=True, voice=True, pace="fast", effort="none"
        )
        try:
            async with sensors(client, publish=publish) as raw:
                report["stage"] = "read"
                raw.extend(clips[0])
                first = await client.wait("utterance", limit_s=25)
                read_turn = first["turn"]
                report["select_ms"] = await route(first, False)
                reply = await client.wait("reply", "question", "idle", limit_s=22)
                text = reply.get("text", "").casefold()
                report["matched"] = "orchid" in text and ("472" in text or "四七二" in text)
                report["read_ms"] = round(reply["at_ms"] - first["at_ms"])
                report["stage"] = "speak"
                await asyncio.wait_for(speaking.wait(), 20)
                report["stage"] = "interrupt"
                start = client.elapsed()
                raw.extend(clips[1])
                second = await client.wait("utterance", limit_s=20)
                if cutoff is None or cutoff < start or report.get("first_reply_finished"):
                    return report
                report["interrupt_from_clip_ms"] = round(cutoff - start)
                report["stage"] = "present"
                report["present_ms"] = await route(second, True)
                report["stage"] = "annotate"
                overlay = await client.wait("overlay", "idle", "question", limit_s=25)
                report["ring_ms"] = round(overlay["at_ms"] - second["at_ms"])
                report["on_button"] = (
                    overlay.get("window") == client.channel
                    and overlay["turn"] == second["turn"]
                    and any(
                        m["shape"] == "ring" and 0.03 < m["x"] < 0.225 and 0.039 < m["y"] < 0.118
                        for m in overlay.get("marks", [])
                    )
                )
                report["stage"] = "clear"
                await client.send("takeover", serial=1)
                cleared = await client.wait("overlay", limit_s=3)
                report["cleared"] = cleared["turn"] > second["turn"] and cleared.get("marks") == []
                report["stage"] = "complete"
                report["passed"] = (
                    commits == [read_turn, second["turn"]]
                    and report["matched"]
                    and report["on_button"]
                    and report["cleared"]
                    and not report["late_pcm"]
                    and not report["proposals"]
                )
        except (TimeoutError, RuntimeError) as error:
            report["error"] = type(error).__name__
    return report


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", action="store_true")
    result = asyncio.run(trial(**vars(parser.parse_args())))
    print(json.dumps(result))
    raise SystemExit(int(not result["passed"]))
