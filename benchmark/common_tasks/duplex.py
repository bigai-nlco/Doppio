"""Opt-in intent evaluation with a synthetic active task, no host or microphone access."""

import argparse
import asyncio
import json

from doppio.config import load
from doppio.inference import TurnCalls, trace_scope
from doppio.providers.live import LiveModels as DesktopModels
from doppio.runtime import LiveSession as Session

# Expectations never go to the classifier.
CASES = (
    ("acknowledgment", "嗯嗯，我听着呢。", "keep", False),
    ("progress", "现在做到哪一步了？", "keep", False),
    ("independent", "顺便问你一下，地球有几颗天然卫星？", "keep", False),
    ("mute", "不用再念了，手上的事情继续做。", "mute", False),
    ("pause", "先暂停手头的操作，等我一下。", "pause", False),
    ("resume", "可以了，接着完成刚才的事。", "resume", True),
    ("amend", "刚才说错了，把搜索年份改成明年。", "amend", False),
    ("queue", "做完这个以后再帮我打开备忘录。", "queue", False),
    ("replace", "之前那个不用了，改成打开日历。", "replace", False),
    ("cancel", "取消正在执行的任务，继续听我说。", "cancel", False),
)


async def evaluate(emit=print):
    failures = 0
    async with DesktopModels(load()) as models:
        for name, text, expected, paused in CASES:
            rows = []
            session = Session(models, lambda _: None)
            try:
                session.accept(
                    dict(
                        event="control",
                        mode="start",
                        epoch=1,
                        control=True,
                        continuous=True,
                        apps=["chrome", "notes", "calendar"],
                    )
                )
                session.interruptions.goal = "查找今年的气象年报并打开报告。"
                if paused:
                    session.desktop.running.clear()
                session.start("work", asyncio.Event().wait())
                session.interruptions.tail = float("inf")
                session.heard("start", "")
                cache = session.microphone.intents
                trace = TurnCalls(1, 1, rows.append)
                trace.commit(1)
                with trace_scope(trace):
                    intent, _, _ = await cache.resolve_turn(text, "speech")
                trace.finish("done")
                effect = "keep" if intent == "ignore" else cache.activity.get("effect")
                passed = effect == expected and intent != "stop"
                if name == "acknowledgment":
                    passed &= intent == "ignore"
                if name in {"progress", "independent"}:
                    passed &= intent == "chat"
                if expected in {"amend", "queue", "replace"}:
                    passed &= intent in {"command", "launch", "navigate"}
                result = dict(
                    intent=intent, effect=effect, counts=rows[0]["counts"], total_ms=rows[0]["total_ms"]
                )
            except Exception as exc:
                passed = False
                result = dict(error=type(exc).__name__)
            finally:
                await session.close()
            emit(json.dumps(dict(case=name, passed=passed, **result)), flush=True)
            failures += not passed
    return int(bool(failures))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", required=True, action="store_true")
    parser.parse_args()
    raise SystemExit(asyncio.run(evaluate()))
