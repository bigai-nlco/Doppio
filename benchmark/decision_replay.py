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
from doppio.providers.choices import Abstained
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
TRANSITIONS = (
    ("range", "local"),
    ("tool", "local"),
    ("dialog", "local"),
    ("dialog", "route_abstention"),
    ("dialog", "opening"),
    ("range", "resolve"),
    ("dialog", "redraw"),
    ("dialog", "preflight"),
    ("dialog", "uncertain"),
    ("tool", "superseded"),
    ("dialog", "planned_goal"),
)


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
        if self.page in {"review", "validation"} and self.scenario in {
            "review_redraw",
            "validation_redraw",
        }:
            return SCREENS[1], [dict(DIALOG, label=PARENT["label"])]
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
    for scenario, planned in product(("review_redraw", "validation_redraw"), (False, True)):
        yield DialogFixture(scenario), planned


class FixedDecisions:
    """Return only choices available in this source revision. Fail on unexpected calls."""

    def __init__(self, case, decision_ms, reason_ms, *, dialog=None, planned=False, transition=None):
        self.case = case
        self.decision_ms = decision_ms
        self.reason_ms = reason_ms
        self.counts = Counter()
        self.dialog = dialog
        self.planned = planned
        self.transition = transition
        self.redraw = None

    async def ask(self, state, questions, image, fmt):
        self.counts["decision"] += 1
        self.counts["images"] += int(bool(image))
        if self.transition == "superseded" and self.redraw and "completion" in questions:
            self.redraw()
            self.redraw = None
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
            window="w0",
            visibility="inspect",
            distinction="front",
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
            blocked="yes",
            safe="allow",
            pick="a0",
            goal=goal,
            next_button="b0",
            after_press="inspect",
            completion="complete" if not self.dialog or self.dialog.finished else "inspect",
        )
        if self.dialog and "previous_button" in state:
            distinct = self.dialog.page == "destination" or (
                self.dialog.page == "review"
                and self.dialog.scenario in {"review_redraw", "validation_redraw"}
            )
            answers["matches"] = "yes" if distinct else "no"
        for key in questions:
            if key.startswith(("check_b", "check_a")):
                answers[key] = "allow"
            if key.startswith(("scope_b", "scope_a")):
                answers[key] = "routine"
        result = {k: answers[k] for k in questions}
        if self.transition == "route_abstention" and "routing" in questions:
            del result["routing"]
            raise Abstained(result)
        if self.transition == "planned_goal" and "goal" in questions:
            # A second, method-conditioned goal question would be inconclusive.
            del result["goal"]
            raise Abstained(result)
        if any(v not in questions[k]["criteria"] for k, v in result.items()):
            raise AssertionError("Invalid fixture decision")
        if self.redraw and "next_button" in questions:
            self.redraw()
            self.redraw = None
        if self.transition == "resolve" and "distinction" in questions:
            # The full duplicate-window menu has an unresolved distinction.
            del result["distinction"]
            raise Abstained(result)
        return result

    async def resolve(self, state, questions, image, fmt):
        self.counts["resolutions"] += 1
        await asyncio.sleep(self.reason_ms / 1000)
        route = dict(window="w0", visibility="inspect", distinction="front")
        if self.transition == "route_abstention":
            route["routing"] = "general"
        if self.transition == "planned_goal":
            route["goal"] = "outcome"
        if not questions.keys() <= route.keys():
            raise AssertionError("Unexpected resolution")
        return {key: route[key] for key in questions}

    async def reason(self, state, image, **kwargs):
        if state.get("verification") == "unconfirmed_input" and not image:
            self.counts["clarify"] += 1
            await asyncio.sleep(self.reason_ms / 1000)
            return Plan(alternatives=[Finish(op="ask")], say="Did the document change?")
        refreshed = self.transition == "redraw" and self.dialog.page == "review"
        if (self.case != "indexed" and not self.planned and not refreshed) or not image:
            raise AssertionError("Unexpected planning request")
        self.counts["reason"] += 1
        self.counts["images"] += 1
        await asyncio.sleep(self.reason_ms / 1000)
        target = DIALOG if refreshed else PARENT
        return Plan(alternatives=[Press(op="press", id=target["id"])], more=True)


async def replay(case, decision_ms=0, reason_ms=0, *, dialog=None, planned=False, transition=None):
    planned = planned or transition == "planned_goal"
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
            "dialog_rebound",
            "button_rebound",
            "foreground_resolved",
            "review_superseded",
            "goal_intent_reused",
        }:
            counts[name] += 1

    models = DesktopModels(cfg, record)
    fixed = FixedDecisions(
        case, decision_ms, reason_ms, dialog=dialog, planned=planned, transition=transition
    )
    models._decision = models._reasoning = fixed
    queue = asyncio.Queue()
    session = Session(models, queue.put_nowait)

    def send(event, **fields):
        session.accept(dict(event=event, epoch=1, **fields))

    seq = 0

    def observe(index, *, redraw=False):
        nonlocal seq
        seq += 1
        tool = case in {"gesture", "tool"}
        app = "com.adobe.PremierePro" if tool else "example.document"
        image, controls = dialog.view() if dialog else (SCREENS[index], [] if tool else [EDITOR])
        route = {}
        if transition in {"local", "resolve", "route_abstention"}:
            route = dict(
                target="a" * 16,
                windows=[dict(key=key * 16, name="Studio", front=key == "a") for key in "ab"],
            )
        send(
            "frame", app=app, window="w", seq=seq, image=picture("orange") if redraw else image, **route
        )
        send(
            "controls",
            window="w",
            seq=seq,
            items=controls,
            shortcut_scope="timeline" if tool else None,
        )

    presses = [dict(op="press", id=row["id"]) for row in (PARENT, DIALOG)]
    if scenario == "validation_redraw":
        presses.pop()
    if scenario == "wizard":
        presses.append(dict(op="press", id="c" * 16))
    expected = {
        "range": [dict(op="select_text", text="北風", then=STYLE), STYLE],
        "tool": [dict(op="key", key="k", modifiers=["cmd"])],
        "gesture": [dict(op="key", key="k", modifiers=["cmd"])],
    }.get(case, presses)
    actions = []
    if scenario in {"review_redraw", "validation_redraw"}:

        def repaint_prompt():
            if scenario == "validation_redraw":
                dialog.page = "validation"
            observe(1, redraw=True)

        fixed.redraw = repaint_prompt
    elif transition in {"redraw", "superseded"}:
        fixed.redraw = lambda: observe(1, redraw=True)
    refused = 0
    opening = None

    def finish_opening():
        nonlocal opening
        opening = None
        observe(1)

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
                if event["event"] == "reply":
                    counts["reply"] += 1
                if event["event"] in {"error", "question"}:
                    question = event["event"] == "question"
                    failed = not question
                    break
                if event["event"] == "idle" and counts["work_done"]:
                    break
                if event["event"] != "action":
                    continue
                action = event["action"]
                if (
                    opening is not None
                    or actions + [action] != expected[: len(actions) + 1]
                    or not event.get("routine")
                    or event.get("approval")
                ):
                    failed = True
                    break
                if transition in {"preflight", "uncertain"} and not refused:
                    refused += 1
                    order.append("refused")
                    send(
                        "receipt",
                        id=event["id"],
                        result="View changed before dispatch"
                        if transition == "preflight"
                        else "Control activation unconfirmed",
                    )
                    observe(0, redraw=True)
                    continue
                actions.append(action)
                order.append(action["op"])
                if dialog and action["op"] == "press":
                    dialog.press(action["id"])
                info = {"select_text": "Exact selection verified.", "style_text": "Style verified."}.get(
                    action["op"], "Input posted."
                )
                send("receipt", id=event["id"], result="ok", info=info)
                if first_ms is None:
                    first_ms = round((time.monotonic() - start) * 1000, 2)
                if transition == "opening" and len(actions) == 1:
                    # The AX prompt arrives ahead of its last animation frame.
                    # Publish the final view only while this step remains active.
                    observe(1, redraw=True)
                    opening = asyncio.get_running_loop().call_later(0.10, finish_opening)
                else:
                    observe(len(actions))
    except TimeoutError:
        failed = True
    finally:
        if opening:
            opening.cancel()
        elapsed = round((time.monotonic() - start) * 1000, 2)
        await session.close()
    blocked = scenario in {"resized", "reencoded", "repaint", "validation_redraw"}
    comparisons = int(not blocked and case not in {"range", "gesture"})
    if transition == "superseded":
        comparisons += 1
    if scenario in {"wizard", "repaint"} and not dialog.modal:
        comparisons += 1
    correct = not dialog or dialog.finished
    if scenario in {"repaint", "validation_redraw"}:
        correct = dialog.page == "validation" and not dialog.changes and not dialog.unrelated
    passed = (
        not failed
        and actions == expected
        and correct
        and not counts["job_error"]
        and not question
        and counts["reply"] == int(blocked)
        and counts["gesture_done" if case == "gesture" else "goal_done"] == int(not blocked)
        and counts["goal_compare"] == comparisons
        and fixed.counts["clarify"] == 0
        and counts["work_done"] == 1
    )
    if scenario in {"review_redraw", "validation_redraw"}:
        passed = passed and order.count("goal_step_compare") == 2 and counts["dialog_rebound"] == 1
    if transition == "uncertain":
        passed = bool(
            refused
            and not actions
            and not dialog.changes
            and not counts["goal_done"]
            and not counts["job_error"]
            and counts["reply"] == 1
            and not question
            and counts["work_done"] == 1
        )
    return dict(
        case=case,
        elapsed_ms=elapsed,
        first_receipt_ms=first_ms,
        passed=passed,
        transition=transition,
        refused=refused,
        rebounds=counts["dialog_rebound"] + counts["button_rebound"],
        superseded=counts["review_superseded"],
        retained=counts["goal_intent_reused"],
        foreground=counts["foreground_resolved"],
        resolutions=fixed.counts["resolutions"],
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
    matrix = parser.add_mutually_exclusive_group()
    matrix.add_argument("--dialogs", action="store_true", help="Run the dialog regression matrix")
    matrix.add_argument(
        "--transitions", action="store_true", help="Run routing, redraw and delivery races"
    )
    args = parser.parse_args()
    if not 1 <= args.runs <= 100 or not 0 <= args.decision_ms <= 1000 or not 0 <= args.reason_ms <= 5000:
        parser.error("Use 1–100 runs and bounded nonnegative delays")
    failures = 0
    for _ in range(args.runs):
        if args.transitions:
            for case, transition in TRANSITIONS:
                result = await replay(case, args.decision_ms, args.reason_ms, transition=transition)
                print(json.dumps(result), flush=True)
                failures += int(not result["passed"])
            continue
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
