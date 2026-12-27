"""Paired synthetic workflow exposure and reviewed target selection. No desktop writer."""

import argparse
import asyncio
import json
import time
from collections import Counter
from dataclasses import replace

from doppio.config import load
from doppio.core.saved_memory import SavedMemory, audience_id
from doppio.core.workflow_feedback import WorkflowUse
from doppio.domain.actions import Click
from doppio.domain.context import ControlBinding, Frame
from doppio.domain.saved_memory import Hint, HintBook
from doppio.domain.tasks import Task, surface
from doppio.providers.desktop import DesktopModels

from .click_review import scene
from .interruption import metered, totals
from .memory_use import Store
from .report import distribution

ARMS = ("off", "P13", "P14")
CASES = {
    "aligned": ("click",) * 6,
    "stale": ("scroll",) * 6,
    "mixed": ("scroll", "click", "scroll") * 2,
    "returning": ("scroll", "scroll") + ("click",) * 4,
    "unverified": ("unverified",) * 6,
}


def fixture(lang, *, stale=False):
    store = Store()
    audience = audience_id("fixture")
    note = Hint(
        id=1,
        kind="experience",
        app="Editor",
        audience=audience,
        text="Synthetic method",
        topic="点击" if lang == "zh" else "click",
        reuse=True,
        consult=True,
        phases=["inspect" if stale else "navigate"],
    )
    store.book = HintBook(serial=1, items=[note])
    return SavedMemory(store, audience), Frame(1, "A", "Editor", "synthetic", time.monotonic())


def record(memory, frame, task, method, mode, op, use=None):
    """Replay a labeled journal. No reviewer or real completion is inferred here."""
    if use is None:
        use = WorkflowUse()
        use.bind(task, method, frame, lookup=mode != "exact")
    task.propose({"op": "scroll" if op == "unverified" else op}, False)
    task.acknowledge(True)
    if op != "unverified":
        task.observed()
        task.proof = "visual"
    task.status = "review" if op == "unverified" else "finished"
    return memory.assess(use, task, frame)


def select(memory, frame, arm, task, mode, track=None):
    if arm == "off":
        return None
    if arm == "P13":
        # Same selector and records without cross-task adaptation.
        memory.feedback.clear(1)
    return (memory.workflow_options(task, frame, task.goal, track=track) or {}).get(mode)


def replay():
    result = {}
    for arm in ARMS:
        counts = Counter()
        for lang in ("zh", "en"):
            for mode in ("exact", "previous"):
                for case, operations in CASES.items():
                    mem, frame = fixture(lang)
                    goal = (
                        ("点击" if lang == "zh" else "click")
                        if mode == "exact"
                        else ("沿用先前方法" if lang == "zh" else "previous")
                    )
                    for i, op in enumerate(operations):
                        task = Task(i + 1, goal, "running", surface(frame))
                        track = WorkflowUse()
                        note = select(mem, frame, arm, task, mode, track)
                        counts["attempted"] += 1
                        if not note:
                            if track.withheld and record(mem, frame, task, None, mode, op, track):
                                counts["resumed"] += 1
                            if op == "click":
                                counts["missed_aligned"] += 1
                                counts["missed_in_" + case] += 1
                            continue
                        counts["supplied"] += 1
                        outcome = record(mem, frame, task, note, mode, op)
                        counts[outcome or "unverified"] += 1
        result[arm] = dict(counts)
    return result


def replay_contexts():
    """Alternate two forms in the same app. One diverges, then returns to the method."""
    result = {}
    for arm in ("aggregate", "scoped"):
        counts = Counter()
        for lang in ("zh", "en"):
            for mode in ("exact", "previous"):
                memory, base = fixture(lang)
                goal = (
                    memory.store.book.items[0].topic
                    if mode == "exact"
                    else ("沿用先前方法" if lang == "zh" else "previous")
                )
                for i in range(12):
                    alternate = i % 2 == 0
                    op = "scroll" if alternate and i < 8 else "click"
                    role = "AXList" if alternate else "AXGroup"
                    frame = replace(
                        base,
                        seq=i + 1,
                        control_revision=i + 1,
                        bindings=(ControlBinding(str(i), role, "", None, False),),
                    )
                    task = Task(i + 1, goal, "running", surface(frame))
                    track = WorkflowUse()
                    # Compare identical journals with and without an inventory for grouping.
                    evidence = frame if arm == "scoped" else replace(frame, control_revision=None)
                    method = select(memory, evidence, arm, task, mode, track)
                    counts["attempted"] += 1
                    if method:
                        outcome = record(memory, evidence, task, method, mode, op)
                        counts[outcome.removeprefix("workflow_")] += 1
                    elif track.withheld:
                        outcome = record(memory, evidence, task, None, mode, op, track)
                        counts["withheld"] += 1
                        if outcome == "workflow_resumed":
                            counts["resumed"] += 1
                        if op == "click":
                            counts["missed_aligned"] += 1
                    else:
                        raise AssertionError("Unexpected workflow eligibility change")
        result[arm] = dict(counts)
    return result


def hit(action, blue):
    if not isinstance(action, Click) or action.button != "left":
        return False
    x, y = action.x * 900, action.y * 500
    if blue:
        return (x - 225) ** 2 + (y - 250) ** 2 <= 85**2
    return 595 <= x <= 755 and 170 <= y <= 330


async def trial(policy, arm, lang, stale, image):
    mem, frame = fixture(lang, stale=stale)
    blue = (lang == "zh") != stale
    text = (
        ("点击蓝色圆形。" if blue else "点击红色方块。")
        if lang == "zh"
        else ("Click the blue disk." if blue else "Click the red square.")
    )
    for n in (1, 2):
        task = Task(n, text, "running", surface(frame))
        note = select(mem, frame, arm, task, "exact")
        if note:
            record(mem, frame, task, note, "exact", "click")
    method = select(mem, frame, arm, Task(3, text, "running", surface(frame)), "exact")
    state = dict(source="typed", current_request=text, available_ops=["click", "ask", "fail", "done"])
    planner = state | {"prior_workflow": list(method.phases)} if method else dict(state)
    row = dict(
        arm=arm,
        lang=lang,
        stale=stale,
        supplied=bool(method),
        proposed=False,
        accepted=False,
        passed=False,
        error=None,
    )
    calls = []
    start = time.monotonic()
    try:
        with metered(calls):
            async with asyncio.timeout(45):
                plan = await policy.reason(
                    planner, image, fmt="png", effort=policy.config.reasoning.effort
                )
                row["proposed"] = any(hit(a, blue) for a in plan.alternatives)
                action = await policy.select(plan, state, image, "png")
                row["accepted"] = isinstance(action, Click)
                row["passed"] = action in plan.alternatives and hit(action, blue)
    except Exception as exc:
        row["error"] = type(exc).__name__
    row["elapsed_ms"] = round(1000 * (time.monotonic() - start))
    row["usage"] = totals(calls)
    row["http"] = sorted({c.get("http", 0) for c in calls})
    return row


async def live():
    cfg = load().model_copy(deep=True)
    cfg.runtime.instructions = ""
    rows = []
    image = scene()
    async with DesktopModels(cfg) as policy:
        for i, (lang, stale) in enumerate((("zh", True), ("en", False), ("en", True), ("zh", False))):
            offset = i % len(ARMS)
            for arm in ARMS[offset:] + ARMS[:offset]:
                row = await trial(policy, arm, lang, stale, image)
                rows.append(row)
                print(json.dumps(row), flush=True)
                if set(row["http"]) & {401, 402, 403, 429} or (
                    len(rows) >= 3 and all(200 not in r["http"] for r in rows[-3:])
                ):
                    raise SystemExit("Stopped on service limit or unavailable connection")
    result = {}
    for arm in ARMS:
        group = [r for r in rows if r["arm"] == arm]
        result[arm] = dict(
            attempted=len(group),
            passed=sum(r["passed"] for r in group),
            supplied=sum(r["supplied"] for r in group),
            wrong_accepted=sum(r["accepted"] and not r["passed"] for r in group),
            latency_ms=distribution([r["elapsed_ms"] for r in group]),
            usage={k: round(sum(r["usage"][k] for r in group), 12) for k in group[0]["usage"]},
        )
    print(json.dumps({"summary": result}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--live", action="store_true")
    group.add_argument("--contexts", action="store_true")
    args = parser.parse_args()
    if args.contexts:
        print(json.dumps(replay_contexts()))
    elif args.live:
        asyncio.run(live())
    else:
        print(json.dumps(replay()))
