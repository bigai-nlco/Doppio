"""Synthetic controller timing. No credential loading, provider transport or OS input."""

import argparse
import asyncio
import base64
import io
import json
import time
from collections import Counter
from pathlib import Path

import yaml
from PIL import Image, ImageDraw

from doppio.config import Config
from doppio.domain.actions import Plan, Press
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session


def picture(color: str) -> str:
    data = io.BytesIO()
    view = Image.new("RGB", (480, 320), "white")
    ImageDraw.Draw(view).rectangle((90, 100, 310, 240), fill=color)
    view.save(data, "PNG")
    return base64.b64encode(data.getvalue()).decode()


TEMPLATE = Path(__file__).resolve().parents[1] / "config/credentials.example.yaml"
SCREENS = tuple(map(picture, ("red", "gold", "green")))
REQUESTS = {
    "dialog": "Convert this document",
    "indexed": "Produce a copy of this document",
    "range": 'Underline "北風"',
    "tool": "Split the targeted tracks at the playhead",
    "gesture": "Press Command K once",
}
PARENT = dict(role="AXButton", label="Convert", id="a" * 16)
DIALOG = dict(role="AXButton", label="Proceed", id="b" * 16, modal=True, enabled=True)
EDITOR = dict(role="AXFocusedField", label="Body", id="d" * 16)
STYLE = dict(op="style_text", style="underline", enabled=True)


class FixedDecisions:
    """Return only choices available in this source revision. Fail on unexpected calls."""

    def __init__(self, case, decision_ms, reason_ms):
        self.case = case
        self.decision_ms = decision_ms
        self.reason_ms = reason_ms
        self.counts = Counter()

    async def ask(self, state, questions, image, fmt):
        self.counts["decision"] += 1
        self.counts["images"] += int(bool(image))
        await asyncio.sleep(self.decision_ms / 1000)
        target = {
            "dialog": "button",
            "indexed": "visible",
            "range": "range",
            "tool": "tool",
            "gesture": "tool",
        }[self.case]
        if target not in questions.get("direct_target", {}).get("criteria", {}):
            target = "plan"
        scope = "single" if self.case in {"range", "gesture"} else "outcome"
        goal = "gesture" if self.case == "gesture" else "outcome"
        answers = dict(
            routing="general",
            direct_scope="other" if target == "plan" else scope,
            direct_target=target,
            button_goal="outcome",
            tool_goal=goal,
            table_tool="k7",
            table_span="s0",
            table_style="underline_on",
            table_extent="one",
            matches="yes",
            safe="allow",
            pick="a0",
            goal=goal,
            scope_a0="routine",
            check_a0="allow",
            next_button="b0",
            after_press="inspect",
            scope_b0="routine",
            check_b0="allow",
            completion="complete",
        )
        result = {k: answers[k] for k in questions}
        if any(v not in questions[k]["criteria"] for k, v in result.items()):
            raise AssertionError("Invalid fixture decision")
        return result

    async def reason(self, state, image, **kwargs):
        if self.case != "indexed" or not image:
            raise AssertionError("Unexpected planning request")
        self.counts["reason"] += 1
        self.counts["images"] += 1
        await asyncio.sleep(self.reason_ms / 1000)
        return Plan(alternatives=[Press(op="press", id=PARENT["id"])], more=True)


async def replay(case, decision_ms=0, reason_ms=0):
    cfg = Config.model_validate(yaml.safe_load(await asyncio.to_thread(TEMPLATE.read_text)))
    cfg.decision.images = True
    counts = Counter()

    def record(name, value):
        if name in {
            "goal_done",
            "gesture_done",
            "goal_compare",
            "job_error",
            "review_open_ms",
            "work_done",
        }:
            counts[name] += 1

    models = DesktopModels(cfg, record)
    fixed = FixedDecisions(case, decision_ms, reason_ms)
    models._decision = models._reasoning = fixed
    queue = asyncio.Queue()
    session = Session(models, queue.put_nowait)

    def send(event, **fields):
        session.accept(dict(event=event, epoch=1, **fields))

    def observe(index):
        tool = case in {"gesture", "tool"}
        app = "com.adobe.PremierePro" if tool else "example.document"
        controls = [] if tool else [EDITOR] if case == "range" else [DIALOG] if index == 1 else [PARENT]
        send("frame", app=app, window="w", seq=index + 1, image=SCREENS[index])
        send(
            "controls",
            window="w",
            seq=index + 1,
            items=controls,
            shortcut_scope="timeline" if tool else None,
        )

    presses = [dict(op="press", id=row["id"]) for row in (PARENT, DIALOG)]
    expected = {
        "range": [dict(op="select_text", text="北風", then=STYLE), STYLE],
        "tool": [dict(op="key", key="k", modifiers=["cmd"])],
        "gesture": [dict(op="key", key="k", modifiers=["cmd"])],
    }.get(case, presses)
    actions = []
    first_ms = None
    failed = False
    start = time.monotonic()
    try:
        send(
            "control",
            mode="start",
            control=True,
            continuous=True,
            pace="fast",
            apps=["chrome", "preview"],
        )
        observe(0)
        start = time.monotonic()
        send("say", text=REQUESTS[case])
        async with asyncio.timeout(20):
            while True:
                event = await queue.get()
                if event["event"] in {"error", "question"}:
                    failed = True
                    break
                if event["event"] == "idle" and counts["work_done"]:
                    break
                if event["event"] != "action":
                    continue
                action = event["action"]
                actions.append(action)
                if (
                    actions != expected[: len(actions)]
                    or not event.get("routine")
                    or event.get("approval")
                ):
                    failed = True
                    break
                info = {"select_text": "Exact selection verified.", "style_text": "Style verified."}.get(
                    action["op"], "Input posted."
                )
                send("receipt", id=event["id"], result="ok", info=info)
                if first_ms is None:
                    first_ms = round((time.monotonic() - start) * 1000, 2)
                observe(len(actions))
    except TimeoutError:
        failed = True
    finally:
        elapsed = round((time.monotonic() - start) * 1000, 2)
        await session.close()
    return dict(
        case=case,
        elapsed_ms=elapsed,
        first_receipt_ms=first_ms,
        passed=not failed
        and actions == expected
        and counts["gesture_done" if case == "gesture" else "goal_done"] == 1
        and counts["goal_compare"] == int(case not in {"range", "gesture"})
        and counts["work_done"] == 1,
        inputs=len(actions),
        reviews=counts["review_open_ms"],
        errors=counts["job_error"],
        comparisons=counts["goal_compare"],
        decisions=fixed.counts["decision"],
        plans=fixed.counts["reason"],
        images=fixed.counts["images"],
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--decision-ms", type=int, default=0)
    parser.add_argument("--reason-ms", type=int, default=0)
    args = parser.parse_args()
    if not 1 <= args.runs <= 100 or not 0 <= args.decision_ms <= 1000 or not 0 <= args.reason_ms <= 5000:
        parser.error("Use 1–100 runs and bounded nonnegative delays")
    failures = 0
    for _ in range(args.runs):
        for case in REQUESTS:
            result = await replay(case, args.decision_ms, args.reason_ms)
            print(json.dumps(result), flush=True)
            failures += int(not result["passed"])
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
