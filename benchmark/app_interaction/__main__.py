"""Opt in to real application interaction. Only the live mode contacts providers."""

import argparse
import asyncio
import base64
import json
import plistlib
import re
import secrets
import time
from contextlib import AsyncExitStack

from benchmark.local_replay import browser
from doppio.config import load
from doppio.domain.events import MESSAGES
from doppio.inference import TurnCalls
from doppio.metrics import Metrics
from doppio.providers.live import LiveModels as DesktopModels
from doppio.runtime import LiveSession as Session

from .blender import APP, BUNDLE, CASES, REFERENCES, NativeWindow, checks, reference_steps

CHROME = "c" * 16

LAUNCH = "blender.launch"
DESTINATION = "app_0000000000000001"
WINDOW = "a" * 16


class Blocked(Exception):
    pass


def event_for(action):
    """The sandbox has no file, menu, terminal, text, modifier or global input primitive."""
    if (
        action["op"] == "click"
        and action.get("button") in {"left", "right", "double"}
        and set(action) == {"op", "button", "x", "y"}
    ):
        return "click", dict(x=action["x"], y=action["y"], button=action["button"])
    if (
        action["op"] == "key"
        and not action.get("modifiers")
        and action.get("key") in {*"gsrxyz0123456789", "minus", "period", "enter", "tab"}
    ):
        return "key", dict(key=action["key"])
    if action["op"] == "type" and re.fullmatch(r"-?[0-9]{1,5}(?:\.[0-9]{1,4})?", action.get("text", "")):
        return "number", dict(digits=action["text"])
    raise Blocked("unsupported_event")


class Driver:
    def __init__(self, models, launch):
        self.events = asyncio.Queue()
        self.trace = []
        models.metric = Metrics(lambda *args: None)
        self.session = Session(models, self.events.put_nowait)
        self.session.new_trace = lambda epoch, turn: TurnCalls(epoch, turn, self.trace.append)
        self.source = None
        self.front = WINDOW
        self.seq = 0
        self.session.ready()
        self.window = "desktop-workspace" if launch else WINDOW
        with (APP.parents[1] / "Info.plist").open("rb") as info:
            if plistlib.load(info)["CFBundleIdentifier"] != BUNDLE:
                raise Blocked("unknown_application")
        self.send(
            "control",
            mode="start",
            control=True,
            continuous=True,
            key_sequences=True,
            apps=["finder", "chrome"],
            instructions=""
            if launch
            else "Only the active 3D viewport is available. The cursor starts inside it. Use unmodified keyboard gestures or clicks inside the viewport. Other panels and global shortcuts are unavailable.",
            launchables=[dict(key=DESTINATION, name=APP.parents[2].stem, bundle=BUNDLE)],
            pace="fast",
            effort="none",
        )

    def send(self, event, **body):
        self.session.accept(MESSAGES.validate_python(dict(event=event, epoch=1, **body)))

    def index(self, window, heartbeat=False):
        self.seq += 1
        if not heartbeat:
            self.view_seq = self.seq
        entries = []
        for key, name, side in [
            (WINDOW, "Blender", self.side),
            (CHROME, "Google Chrome", "left" if self.side == "right" else "right"),
        ]:
            entry = dict(key=key, name=name, front=key == self.front, relations=[side])
            if key == self.front:
                entry.update(focused=True, focus_evidence="matched")
                entries.insert(0, entry)
            else:
                entries.append(entry)
        data = {}
        if not heartbeat:
            data["image"] = (
                self.source if self.window == CHROME else base64.b64encode(window.jpeg()).decode()
            )
            data["captured_at_ns"] = time.monotonic_ns()
        self.send(
            "frame",
            seq=self.seq,
            app=BUNDLE if self.window == WINDOW else "com.google.Chrome",
            window=self.window,
            target=self.window,
            windows=entries,
            foreground=self.front == self.window,
            **data,
        )
        if not heartbeat:
            self.send("controls", seq=self.seq, window=self.window, items=[])

    def observe(self, window):
        if self.source:
            return self.index(window)
        self.view_seq = self.seq + 1
        self.seq += 1
        if not window:
            self.send(
                "frame",
                seq=self.seq,
                window=self.window,
                app="doppio.desktop",
                desktop=True,
                desktop_unavailable=True,
            )
            return
        self.window = WINDOW
        self.send(
            "frame",
            seq=self.seq,
            app=BUNDLE,
            window=WINDOW,
            target=WINDOW,
            windows=[
                dict(key=WINDOW, name="Blender", front=True, focused=True, focus_evidence="matched")
            ],
            captured_at_ns=time.monotonic_ns(),
            image=base64.b64encode(window.jpeg()).decode(),
        )
        self.send("controls", seq=self.seq, window=WINDOW, items=[])

    async def execute(self, window, stack, request, row):
        self.observe(window)
        while not self.events.empty():
            self.events.get_nowait()
        self.send("say", text=request)
        turn = self.session.turn
        while True:
            try:
                event = await asyncio.wait_for(self.events.get(), 0.4)
            except TimeoutError:
                if self.source:
                    self.index(window, heartbeat=True)
                continue
            if event.get("turn") != turn:
                continue
            kind = event["event"]
            if kind == "idle":
                return window
            if kind in {"question", "error", "pause", "fatal"}:
                raise Blocked(kind)
            if kind == "target_window" and self.source:
                key = event["key"]
                if (
                    event["window"] != self.window
                    or not self.view_seq <= event["seq"] <= self.seq
                    or key not in (WINDOW, CHROME)
                    or event["present"] != (key == WINDOW)
                    or key == WINDOW
                    and self.window != CHROME
                ):
                    raise Blocked("wrong_binding")
                if event["present"]:
                    self.front = key
                self.window = key
                row.setdefault("switches", []).append("work" if key == WINDOW else "read")
                self.send("receipt", id=event["id"], result="ok")
                self.observe(window)
                continue
            if kind != "action":
                continue
            row.setdefault("proposals", []).append(event["action"]["op"])
            if event["action"]["op"] == "click":
                row.setdefault("buttons", []).append(event["action"].get("button"))
            if (
                not event.get("routine")
                or event.get("approval")
                or event["window"] != self.window
                or not self.view_seq <= event["seq"] <= self.seq
                or (
                    self.source
                    and (self.window != WINDOW or self.front != WINDOW or not row.get("switches"))
                )
                or self.session.turn != turn
                or len(row["actions"]) >= 16
            ):
                raise Blocked("review_or_binding")
            action = event["action"]
            if not window:
                if action != {"op": "open", "target": DESTINATION}:
                    raise Blocked("wrong_launch")
                window = await stack.enter_async_context(NativeWindow())
            else:
                try:
                    if action["op"] == "keys":
                        # Adapter for the older internal-event positive control only.
                        parts = [
                            event_for({"op": "key", "key": k, "modifiers": []}) for k in action["keys"]
                        ]
                        if parts[0][1]["key"] not in {"g", "r", "s"} or parts[-1][1]["key"] != "enter":
                            raise Blocked("invalid_transform")
                        for part, params in parts[:-1]:
                            await window.exchange(part, **params)
                        kind, args = parts[-1]
                    else:
                        kind, args = event_for(action)
                    if kind == "number" and not window.scene["modal"]:
                        raise Blocked("no_transform")
                    if (
                        kind == "key"
                        and not window.scene["modal"]
                        and args["key"] not in {"g", "r", "s", "tab"}
                    ):
                        raise Blocked("no_transform")
                    await window.exchange(kind, **args)
                except Blocked:
                    self.send(
                        "receipt",
                        id=event["id"],
                        result="Input refused",
                        reason="permission",
                        delivery="none",
                    )
                    await asyncio.sleep(0)
                    raise
            row["actions"].append(action["op"])
            self.send(
                "receipt",
                id=event["id"],
                result="ok",
                posted_at_ns=time.monotonic_ns(),
                info="Input posted. Verify the result.",
            )
            self.observe(window)


async def reference(window, step, row):
    # The scripted positive control never runs as recovery for a live model.
    for event in step.reference:
        if event in {"empty", "center"}:
            x, y = (0.17, 0.34) if event == "empty" else window.scene["center"]
            await window.exchange("click", x=x, y=y)
            row["actions"].append("click")
        else:
            await window.exchange("key", key=event)
            row["actions"].append("key")


async def trial(name, live):
    launch = name == LAUNCH
    multi = name in REFERENCES
    steps = (
        reference_steps(name, secrets.choice((2, 3))) if multi else (None,) if launch else CASES[name]
    )
    rows = []
    async with AsyncExitStack() as stack:
        driver = None
        window = None
        if live:
            driver = Driver(await stack.enter_async_context(DesktopModels(load())), launch)
            stack.push_async_callback(driver.session.close)
        if not launch:
            window = await stack.enter_async_context(NativeWindow())
        if multi:
            host = await stack.enter_async_context(browser())
            if driver:
                driver.side = "left" if name == REFERENCES[0] else "right"
                driver.front = driver.window = CHROME if name == REFERENCES[0] else WINDOW
        for step in steps:
            if multi:
                page = await host("reference", ratio=step.scale[2])
                if not page.get("image"):
                    raise Blocked("reference_load")
                if driver:
                    driver.source = page["image"]
            started = time.monotonic()
            row = dict(actions=[], failures=[])
            rows.append(row)
            try:
                async with asyncio.timeout(75):
                    if live:
                        window = await driver.execute(
                            window, stack, step.request if step else "打开 Blender 应用。", row
                        )
                    elif launch:
                        window = await stack.enter_async_context(NativeWindow())
                        row["actions"].append("open")
                    else:
                        await reference(window, step, row)
                    if not window:
                        raise Blocked("no_window")
                    if launch:
                        await window.exchange("observe")
                        if not (
                            window.scene["intact"]
                            and len(window.jpeg()) > 1024
                            and row["actions"] == ["open"]
                        ):
                            raise Blocked("no_scene")
            except Blocked as err:
                row["failures"] = [str(err)]
            except TimeoutError:
                row["failures"] = ["timeout"]
            if driver and row["failures"]:
                if driver.session.trace and "work" in driver.session.jobs:
                    await asyncio.wait({driver.session.jobs["work"]}, timeout=0.1)
                if driver.session.trace:
                    driver.send("cancel")
                await asyncio.sleep(0)
            if step and window:
                await window.exchange("observe")
                row["scene_errors"] = checks(step, window.scene, row["actions"])
                row["failures"] = list(dict.fromkeys(row["failures"] + row["scene_errors"]))
            if driver and len(driver.trace) >= len(rows):
                trace = driver.trace[-1]
                row["counts"] = trace.get("counts", {})
                row["model_ms"] = trace.get("total_ms", {})
                row["outcome"] = trace.get("execution", {}).get("outcome")
                row["signals"] = [
                    e["event"]
                    for e in trace.get("execution", {}).get("events", [])
                    if e["event"].startswith(
                        (
                            "goal_",
                            "plan_invalid_",
                            "resolution_",
                            "input_",
                            "delivery_",
                            "execution_",
                            "reference_",
                            "window_",
                            "review_",
                            "decision_",
                            "correction_",
                            "job_",
                            "stream_",
                        )
                    )
                ]
            if multi:
                if not (await host("reference", check=True))["unchanged"]:
                    row["failures"].append("source_changed")
                if driver:
                    expected = ["work"] if name == REFERENCES[0] else ["read", "work"]
                    if row.get("switches") != expected or "reference_observed" not in row.get(
                        "signals", []
                    ):
                        row["failures"].append("unverified_reference")
            row["ms"] = round((time.monotonic() - started) * 1000)
            if row["failures"]:
                break
    return dict(
        task=name,
        steps=rows,
        skipped=len(steps) - len(rows),
        passed=all(not r["failures"] for r in rows),
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--selfcheck", action="store_true")
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--list", action="store_true")
    parser.add_argument("--tasks", nargs="+", choices=[LAUNCH, *CASES, *REFERENCES])
    args = parser.parse_args()
    failed = False
    for name in args.tasks or [LAUNCH, *CASES, *REFERENCES]:
        if args.list:
            print(
                name,
                len(reference_steps(name, 2))
                if name in REFERENCES
                else 1
                if name == LAUNCH
                else len(CASES[name]),
            )
            continue
        try:
            result = await trial(name, args.live)
        except (OSError, TimeoutError, RuntimeError, Blocked) as err:
            result = dict(task=name, passed=False, blocked=type(err).__name__)
        print(json.dumps(dict(mode="live" if args.live else "selfcheck", **result)), flush=True)
        failed |= not result["passed"]
    return int(failed)


if __name__ == "__main__":
    raise SystemExit(asyncio.run(main()))
