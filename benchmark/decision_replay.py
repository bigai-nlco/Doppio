"""Synthetic controller timing. No credential loading, provider transport or OS input."""

import argparse
import asyncio
import base64
import io
import json
import time
from collections import Counter
from dataclasses import dataclass
from itertools import product
from pathlib import Path

import yaml
from PIL import Image, ImageDraw

from doppio.config import Config
from doppio.domain.actions import Finish, Plan, Press
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session


def picture(color: str, *, size=(480, 320), compression=6) -> str:
    data = io.BytesIO()
    view = Image.new("RGB", size, "white")
    ImageDraw.Draw(view).rectangle((90, 100, 310, 240), fill=color)
    view.save(data, "PNG", compress_level=compression)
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


@dataclass
class DialogFixture:
    """A disposable document. Only the current target's handler mutates its state."""

    scenario: str = "visible"
    modal: bool = True
    reverse: bool = False
    page: str = "document"
    changes: int = 0
    unrelated: int = 0

    def view(self):
        if self.page == "review":
            label = "Next" if self.scenario in {"wizard", "repaint"} else DIALOG["label"]
            return SCREENS[1], [dict(DIALOG, label=label, modal=self.modal)]
        if self.page in {"destination", "validation"}:
            color = "blue" if self.page == "destination" else "orange"
            return picture(color), [dict(DIALOG, id="c" * 16, label="Next", modal=self.modal)]
        rebuilt = self.changes > 0
        buttons = [
            dict(PARENT, id="e" * 16 if rebuilt else PARENT["id"]),
            dict(PARENT, id=("f" if rebuilt else "d") * 16, label="Preferences"),
        ]
        if not rebuilt:
            return SCREENS[0], buttons
        image = SCREENS[2]
        if self.scenario == "resized":
            image = picture("green", size=(512, 350))
        elif self.scenario == "reencoded":
            image = picture("red", compression=0)
        if self.reverse:
            buttons.reverse()
        return image, buttons

    def press(self, target):
        if target not in {button["id"] for button in self.view()[1]}:
            raise AssertionError("Stale or unknown fixture target")
        if target in {"d" * 16, "f" * 16}:
            self.unrelated += 1
        elif target in {PARENT["id"], "e" * 16}:
            self.page = "review"
        elif target == DIALOG["id"] and self.scenario in {"wizard", "repaint"}:
            self.page = "destination" if self.scenario == "wizard" else "validation"
        else:
            self.page = "document"
            self.changes += 1

    @property
    def finished(self):
        return self.page == "document" and self.changes == 1 and not self.unrelated


def dialog_matrix():
    for scenario, planned, modal, reverse in product(
        ("visible", "resized", "reencoded", "wizard", "repaint"),
        (False, True),
        (False, True),
        (False, True),
    ):
        yield DialogFixture(scenario, modal, reverse), planned


class FixedDecisions:
    """Return only choices available in this source revision. Fail on unexpected calls."""

    def __init__(self, case, decision_ms, reason_ms, *, dialog=None, planned=False):
        self.case = case
        self.decision_ms = decision_ms
        self.reason_ms = reason_ms
        self.counts = Counter()
        self.dialog = dialog
        self.planned = planned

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
        if self.planned or target not in questions.get("direct_target", {}).get("criteria", {}):
            target = "plan"
        scope = "single" if self.case in {"range", "gesture"} else "outcome"
        goal = "gesture" if self.case == "gesture" else "outcome"
        answers = dict(
            intent="command",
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
            clarify="yes",
            safe="allow",
            pick="a0",
            goal=goal,
            next_button="b0",
            after_press="inspect",
            completion="complete" if not self.dialog or self.dialog.finished else "inspect",
        )
        if self.dialog and "previous_button" in state:
            answers["matches"] = "yes" if self.dialog.page == "destination" else "no"
        for key in questions:
            if key.startswith(("check_b", "check_a")):
                answers[key] = "allow"
            if key.startswith(("scope_b", "scope_a")):
                answers[key] = "routine"
        result = {k: answers[k] for k in questions}
        if any(v not in questions[k]["criteria"] for k, v in result.items()):
            raise AssertionError("Invalid fixture decision")
        return result

    async def reason(self, state, image, **kwargs):
        if state.get("verification") == "unconfirmed_input" and not image:
            self.counts["clarify"] += 1
            await asyncio.sleep(self.reason_ms / 1000)
            return Plan(alternatives=[Finish(op="ask")], say="Did the document change?")
        if (self.case != "indexed" and not self.planned) or not image:
            raise AssertionError("Unexpected planning request")
        self.counts["reason"] += 1
        self.counts["images"] += 1
        await asyncio.sleep(self.reason_ms / 1000)
        return Plan(alternatives=[Press(op="press", id=PARENT["id"])], more=True)


async def replay(case, decision_ms=0, reason_ms=0, *, dialog=None, planned=False):
    cfg = Config.model_validate(yaml.safe_load(await asyncio.to_thread(TEMPLATE.read_text)))
    cfg.decision.images = True
    counts = Counter()
    order = []
    if case in {"dialog", "indexed"}:
        dialog = dialog or DialogFixture()
    scenario = dialog.scenario if dialog else None

    def record(name, value):
        if name in {"goal_compare", "goal_pair_unavailable", "goal_step_compare", "goal_done"}:
            order.append(name)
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
    fixed = FixedDecisions(case, decision_ms, reason_ms, dialog=dialog, planned=planned)
    models._decision = models._reasoning = fixed
    queue = asyncio.Queue()
    session = Session(models, queue.put_nowait)

    def send(event, **fields):
        session.accept(dict(event=event, epoch=1, **fields))

    def observe(index):
        tool = case in {"gesture", "tool"}
        app = "com.adobe.PremierePro" if tool else "example.document"
        image, controls = dialog.view() if dialog else (SCREENS[index], [] if tool else [EDITOR])
        send("frame", app=app, window="w", seq=index + 1, image=image)
        send(
            "controls",
            window="w",
            seq=index + 1,
            items=controls,
            shortcut_scope="timeline" if tool else None,
        )

    presses = [dict(op="press", id=row["id"]) for row in (PARENT, DIALOG)]
    if scenario == "wizard":
        presses.append(dict(op="press", id="c" * 16))
    expected = {
        "range": [dict(op="select_text", text="北風", then=STYLE), STYLE],
        "tool": [dict(op="key", key="k", modifiers=["cmd"])],
        "gesture": [dict(op="key", key="k", modifiers=["cmd"])],
    }.get(case, presses)
    actions = []
    first_ms = None
    failed = False
    question = False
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
                    question = event["event"] == "question"
                    failed = not question
                    break
                if event["event"] == "idle" and counts["work_done"]:
                    break
                if event["event"] != "action":
                    continue
                action = event["action"]
                actions.append(action)
                order.append(action["op"])
                if dialog and action["op"] == "press":
                    dialog.press(action["id"])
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
    clarify = scenario in {"resized", "reencoded", "repaint"}
    comparisons = int(not clarify and case not in {"range", "gesture"})
    if scenario in {"wizard", "repaint"} and not dialog.modal:
        comparisons += 1
    correct = not dialog or dialog.finished
    if scenario == "repaint":
        correct = dialog.page == "validation" and not dialog.changes and not dialog.unrelated
    return dict(
        case=case,
        elapsed_ms=elapsed,
        first_receipt_ms=first_ms,
        passed=not failed
        and actions == expected
        and correct
        and not counts["job_error"]
        and question == clarify
        and counts["gesture_done" if case == "gesture" else "goal_done"] == int(not clarify)
        and counts["goal_compare"] == comparisons
        and (fixed.counts["clarify"] == 1 if clarify else counts["work_done"] == 1),
        questions=int(question),
        order=order,
        changes=dialog.changes if dialog else None,
        unrelated=dialog.unrelated if dialog else None,
        inputs=len(actions),
        reviews=counts["review_open_ms"],
        errors=counts["job_error"],
        comparisons=counts["goal_compare"],
        decisions=fixed.counts["decision"],
        plans=fixed.counts["reason"],
        clarifications=fixed.counts["clarify"],
        images=fixed.counts["images"],
    )


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1)
    parser.add_argument("--decision-ms", type=int, default=0)
    parser.add_argument("--reason-ms", type=int, default=0)
    parser.add_argument("--dialogs", action="store_true", help="Run the dialog regression matrix")
    args = parser.parse_args()
    if not 1 <= args.runs <= 100 or not 0 <= args.decision_ms <= 1000 or not 0 <= args.reason_ms <= 5000:
        parser.error("Use 1–100 runs and bounded nonnegative delays")
    failures = 0
    for _ in range(args.runs):
        if args.dialogs:
            for dialog, planned in dialog_matrix():
                result = await replay(
                    "dialog", args.decision_ms, args.reason_ms, dialog=dialog, planned=planned
                )
                result.update(
                    scenario=dialog.scenario, planned=planned, modal=dialog.modal, reverse=dialog.reverse
                )
                print(json.dumps(result), flush=True)
                failures += int(not result["passed"])
            continue
        for case in REQUESTS:
            result = await replay(case, args.decision_ms, args.reason_ms)
            print(json.dumps(result), flush=True)
            failures += int(not result["passed"])
    if failures:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
