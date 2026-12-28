"""Isolate local waits, the native clock and image preparation without a network or device."""

import asyncio
import base64
import io
import json
import time
from collections import Counter
from contextlib import asynccontextmanager
from functools import lru_cache

import yaml
from PIL import Image

from doppio.config import Config
from doppio.domain.actions import Plan, Wait
from doppio.providers.choices import Choices
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session

from .decision_replay import PARENT, SCREENS, TEMPLATE

OBSERVATIONS = ("clock", "control", "region", "progress", "timeout", "fixed", "vision", "narrow")


@lru_cache(maxsize=2)
def generated(height):
    image = Image.effect_noise((1536, height), 55).convert("RGB")
    buf = io.BytesIO()
    image.save(buf, format="JPEG", quality=80)
    return base64.b64encode(buf.getvalue()).decode()


class Response:
    def __init__(self, answers):
        self.answers = answers
        self.content = self

    async def iter_chunked(self, _size):
        yield json.dumps({"answers": self.answers}).encode()


class LocalChoices(Choices):
    """Exercise real image normalization, payload construction and decision parsing."""

    @asynccontextmanager
    async def post(self, path, body, headers, **kwargs):
        votes = dict(
            direct_scope="outcome",
            direct_target="button",
            button_goal="outcome",
            routing="general",
            pick="a0",
            scope_a0="routine",
            check_a0="allow",
            intent="command",
            composition="single",
        )
        answers = {}
        for key, q in body["questions"].items():
            vote = votes[key]
            answers[key] = dict(choice=vote, probabilities={k: int(k == vote) for k in q["criteria"]})
        if not body.get("assets"):
            await asyncio.sleep(self.delay)
        yield Response(answers)


class ObservationSteps:
    """Exactly one operation followed by a second observation, without inference time."""

    def __init__(self, config, metric, name):
        self.config, self.metric, self.name = config, metric, name
        self.plans = 0
        self.last = {}

    async def reason(self, state, *args, **kwargs):
        self.plans += 1
        self.last = state
        if self.plans > 1:
            return Plan(alternatives=[{"op": "done"}])
        op = {"op": "wait", "ms": 400 if self.name == "progress" else 150}
        if self.name == "clock":
            op = dict(op="click", x=0.2, y=0.3)
        elif "until" in Wait.model_fields and self.name != "fixed":
            if self.name in ("region", "progress"):
                kind = "region_stable" if self.name == "progress" else "region_changed"
                op["until"] = dict(kind=kind, x=0.1, y=0.1, width=0.6, height=0.7)
            else:
                op["until"] = dict(kind="control_available", role="AXButton", label=PARENT["label"])
        return Plan(alternatives=[op], more=True)

    async def select(self, plan, *args):
        return plan.alternatives[0]


async def observe(name, decision_ms):
    config = Config.model_validate(yaml.safe_load(TEMPLATE.read_text()))
    config.decision.images = True
    counts = Counter()

    def record(key, value):
        counts[key] += 1

    visual = name in ("vision", "narrow")
    if visual:
        models = DesktopModels(config, record)
        models._decision = LocalChoices(None, config.decision, 2, record, config.runtime.min_probability)
        models._decision.delay = decision_ms / 1000
    else:
        models = ObservationSteps(config, record, name)
    queue = asyncio.Queue()
    session = Session(models, queue.put_nowait)
    # Scripted waits and capture timing start with a known goal. Image cases measure routing too.
    session.intents.preselected_goal = not visual

    def send(event, **values):
        session.accept(dict(event=event, epoch=1, **values))

    def view(seq):
        if visual:
            image = generated(210 if name == "narrow" else 864)
        else:
            image = SCREENS[seq - 1] if seq <= len(SCREENS) else ""
        send(
            "frame",
            app="example.document",
            window="w",
            seq=seq,
            image=image,
            captured_at_ns=seq * 100_000_000 if image else None,
        )
        buttons = [PARENT] if visual or (name == "control" and seq > 1) else []
        send("controls", seq=seq, window="w", items=buttons)

    send(
        "control",
        mode="start",
        control=True,
        continuous=visual,
        pace="fast",
        apps=["chrome"] if visual else [],
    )
    view(1)
    while not queue.empty():
        queue.get_nowait()
    handles = []
    posted = False
    passed = False
    try:
        start = time.monotonic()
        send("say", text="Convert this document" if visual else "Inspect the view")
        if not visual and name != "clock":
            arrivals = (0.03, 0.11, 0.27) if name == "progress" else (0.03,)
            for seq, delay in enumerate(arrivals, start=2):
                handles.append(asyncio.get_running_loop().call_later(delay, view, seq))
        async with asyncio.timeout(3):
            while True:
                event = await queue.get()
                if event["event"] == "action":
                    if visual:
                        passed = (
                            event["action"] == {"op": "press", "id": PARENT["id"]}
                            and event.get("routine") is True
                        )
                        break
                    if posted or name != "clock" or event["action"]["op"] != "click":
                        break
                    posted = True
                    send(
                        "receipt",
                        id=event["id"],
                        result="ok",
                        info="Input posted.",
                        posted_at_ns=120_000_000,
                    )
                    view(2)
                if event["event"] in ("error", "idle", "question"):
                    if event["event"] == "idle" and not visual and models.plans == 2:
                        expected = {
                            "control": "observed",
                            "region": "observed",
                            "progress": "observed",
                            "timeout": "timeout",
                        }
                        passed = (name == "clock") == posted
                        if name == "progress":
                            passed &= (
                                session.desktop.frame.seq == 4
                                and session.desktop.frame.image == SCREENS[2]
                            )
                        if "until" in Wait.model_fields:
                            passed &= models.last.get("wait_result") == expected.get(name)
                            passed &= models.last.get("capture_after_input_ms") == (
                                80 if posted else None
                            )
                    break
    except TimeoutError:
        passed = False
    finally:
        elapsed = (time.monotonic() - start) * 1000
        for handle in handles:
            handle.cancel()
        await session.close()
    return dict(
        passed=passed and not counts["job_error"],
        elapsed_ms=elapsed,
        decisions=counts["decision_started"],
        plans=counts["reasoning_started"] if visual else models.plans,
        resolutions=counts["reasoning_escalation"],
        clarifications=0,
        images=counts["decision_visual"],
        warm=counts["review_image_reused"],
    )
