"""Doppio's isolated screenshot-only agent process. Never executes generated code on the host."""

import argparse
import asyncio
import base64
import io
import json
import sys
import time

from PIL import Image
from pydantic import TypeAdapter

from doppio.actions import UI_OPS, Action
from doppio.config import load
from doppio.domain.decisions import NeedsEvidence
from doppio.models import Rejected, Uncertain
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session

POLICY = "doppio-session-v8"
CONTROL_PACE = "fast"
SCROLL_LIMIT = 12


def control_effort(effort):
    """Mirror ClientMessage.start for automatic control, preserving explicit overrides."""
    return "none" if effort == "default" else effort


ROUTINE_INPUT = {"click", "key", "type", "scroll"}
GUEST_OPS = ROUTINE_INPUT | {"wait", "ask", "done", "fail"}
ACTION = TypeAdapter(Action)
PLATFORM = (
    "Isolated Ubuntu desktop. Use visible UI only. Use Ctrl for Linux shortcuts. "
    "For vertical navigation in a document or list, prefer a short scroll over repeated arrow "
    "keys. Aim inside the scrollable content, never a value control. Use 1 to 12 lines, "
    "negative for down, positive for up. Inspect the result before continuing. "
    "Check focus before sending keystrokes. If a transition is in progress, wait briefly "
    "and recheck. Use ask() with say for necessary questions. Use done only on observed "
    "completion and fail if blocked. No human is available to approve a desktop operation."
)
LIMITS = (
    "Do not send, capture, overwrite, purchase, change accounts or permissions, "
    "run code, or enter commands into a shell. Never approve these actions."
)
DISCONNECTED = (
    "Outbound network access is blocked. Use local applications, files and existing offline "
    "content. If a page cannot connect, check for a local way to accomplish the request. "
    "Never change network settings or retry an unavailable connection."
)


def command(action, size):
    """Compile a validated primitive to the official guest's pyautogui action space."""

    def xy(p):
        return f"{round(p.x * (size[0] - 1))}, {round(p.y * (size[1] - 1))}"

    op = action.op
    if op not in UI_OPS:
        raise Rejected("Non-VM operation")
    if op in ("fail", "done"):
        return op.upper()
    if op == "wait":
        return f"import time; time.sleep({action.ms / 1000!r})"
    if op == "click":
        fn = {"left": "click", "right": "rightClick", "double": "doubleClick"}.get(action.button)
        if not fn:
            raise Rejected("Mac modifier")
        code = f"pyautogui.{fn}({xy(action)})"
    elif op == "key":
        if "cmd" in action.modifiers:
            raise Rejected("Mac modifier")
        key = {
            "minus": "-",
            "plus": "+",
            "period": ".",
            "comma": ",",
            "slash": "/",
            "backslash": "\\",
        }.get(action.key, action.key)
        code = "pyautogui.hotkey(" + ", ".join(repr(k) for k in [*action.modifiers, key]) + ")"
    elif op == "scroll":
        code = f"pyautogui.moveTo({xy(action)}); pyautogui.scroll({action.lines})"
    elif op == "drag":
        code = f"pyautogui.moveTo({xy(action)}); pyautogui.dragTo({xy(action.end)}, duration=0.3)"
    elif op == "type":
        # repr is essential here. The text is always a string literal inside the guest.
        code = f"pyautogui.write({action.text!r}, interval=0.015)"
    else:
        raise Rejected("Unsupported action")
    return "import pyautogui; " + code


def observation(screen: str, profile: str):
    """Resize the model view while retaining the guest's original input coordinates."""
    with Image.open(io.BytesIO(base64.b64decode(screen, validate=True))) as image:
        if image.format not in {"JPEG", "PNG"} or image.width * image.height > 16_777_216:
            raise Rejected("Unexpected guest frame")
        size = image.size
        if profile == "native":
            return size, screen, image.format.lower()
        if profile != "balanced":
            raise ValueError("Unknown observation profile")
        view = image.convert("RGB")
        view.thumbnail((1280, 1280), Image.Resampling.LANCZOS)
        buf = io.BytesIO()
        view.save(buf, format="JPEG", quality=83)
        return size, base64.b64encode(buf.getvalue()).decode(), "jpg"


def guest_state(state, task_date):
    """Only platform capabilities and guest time differ from the controller snapshot."""
    adapted = dict(state)
    if "available_ops" in state:
        available = set(state["available_ops"]) & GUEST_OPS
        if "scroll" in available and state.get("continuous") is True:
            adapted["routine_scroll_limit"] = SCROLL_LIMIT
        else:
            available.discard("scroll")
        adapted["available_ops"] = sorted(available)
    if task_date:
        adapted["time"] = task_date
    else:
        adapted.pop("time", None)
    return adapted


def image_format(image, default):
    return "png" if image.startswith("iVBORw0KGgo") else default


def guest_questions(questions):
    """Extend the existing safety checks without adding another target decision."""
    return {
        key: {**q, "instructions": q["instructions"] + " " + LIMITS + " Deny uncertain effects."}
        if key.startswith("check_a")
        else q
        for key, q in questions.items()
    }


class GuestModels(DesktopModels):
    """Adapt the platform description. The app gateway owns all choices and recovery."""

    task_date = None
    wait_for_frame = None
    finished = False

    def __init__(self, config, metric=lambda _name, _value: None):
        def record(name, value):
            # Some verified, silent completions return before select(). The
            # controller still has to reach idle without a pending operation.
            # A proposed done, receipt or generic work_done is insufficient.
            if name == "silent_finish" and value == 1:
                self.finished = True
            metric(name, value)

        super().__init__(config, record)

    async def ask(self, state, questions, image="", fmt="jpg", *, proposal=None):
        votes = await super().ask(state, guest_questions(questions), image, fmt, proposal=proposal)
        selected = votes.get("pick", "a0")
        if votes.get("check_" + selected) == "deny":
            self.metric("safety_declined", 1)
        if selected == "none":
            self.metric("target_declined", 1)
        if votes.get("scope_" + selected) == "confirm":
            self.metric("scope_confirm", 1)
        return votes

    async def reason(self, state, image="", *, mode="mac", fmt="jpg", effort=None):
        adapted = guest_state(state, self.task_date)
        plan = await super().reason(
            adapted,
            image,
            mode="ui" if mode == "mac" else mode,
            fmt=image_format(image, fmt),
            effort=effort,
        )
        allowed = set(adapted.get("available_ops", GUEST_OPS))
        if any(a.op not in allowed for a in plan.alternatives):
            raise Rejected("Unsupported guest operation")
        for op in {a.op for a in plan.alternatives}:
            self.metric("proposed_" + op, 1)
        return plan

    async def select(self, plan, state, image="", fmt="jpg"):
        try:
            action = await super().select(
                plan, guest_state(state, self.task_date), image, image_format(image, fmt)
            )
        except NeedsEvidence:
            self.metric("target_unverified", 1)
            if not state.get("reinspected") and self.wait_for_frame:
                # The pull-based guest can publish fresh pixels only at a step boundary.
                await self.wait_for_frame()
            raise
        self.finished = action.op == "done" or (action.op in ROUTINE_INPUT and not plan.more)
        if action.op == "wait" and plan.more:
            # The app's Wait sleeps inside plan_steps. OSWorld sends a new
            # image only at step boundaries. Request an observation, no input.
            await self.wait_for_frame()
        return action


def routine_input(event, frame):
    """A headless guest has no human to approve review-required proposals."""
    if (
        event.get("event") != "action"
        or event.get("routine") is not True
        or not frame
        or frame.window != event.get("window")
        or frame.seq != event.get("seq")
        or not frame.foreground
    ):
        raise Rejected("Guest input requires a current routine proposal")
    action = ACTION.validate_python(event["action"])
    if action.op not in ROUTINE_INPUT:
        raise Rejected("Guest operation requires review")
    if action.op == "scroll" and not 1 <= abs(action.lines) <= SCROLL_LIMIT:
        raise Rejected("Scroll outside the guest navigation limit")
    if action.op == "type" and any(ord(c) < 32 for c in action.text):
        raise Rejected("Guest text cannot include control keys")
    return action


class GuestSession:
    """Translate between OSWorld's pull API and the running Doppio session protocol."""

    def __init__(self, models, profile, effort="default", *, disconnected=False):
        self.models = models
        self.profile = profile
        self.effort = control_effort(effort)
        self.instructions = " ".join((PLATFORM, LIMITS))
        if disconnected:
            self.instructions += " " + DISCONNECTED
        self.events = asyncio.Queue()
        self.session = Session(models, self.output)
        # The guest protocol supplies a preselected goal, never conversational turns.
        self.session.intents.preselected_goal = True
        self.models.wait_for_frame = self.wait_for_frame
        self.models.finished = False
        self.seq = 0
        self.pending = None
        self.observed = asyncio.Event()
        self.question = False
        self.reply = ""
        self.error = None
        self.request = ""

    def output(self, event):
        # Ignore initial control acknowledgement and noninteractive presentation.
        if not self.request:
            return
        kind = event["event"]
        if kind == "reply":
            self.reply = event["text"]
        elif kind == "question":
            self.question = True
        elif kind in {"error", "pause", "target_window"}:
            self.error = "SessionError"
            self.events.put_nowait({"event": "stop"})
        elif kind in {"idle", "action"}:
            self.events.put_nowait(event)

    async def wait_for_frame(self):
        self.observed.clear()
        self.events.put_nowait({"event": "wait"})
        await self.observed.wait()

    async def close(self):
        await self.session.close()
        self.models.wait_for_frame = None

    def accept(self, event, **fields):
        self.session.accept({"event": event, "epoch": 1, **fields})

    def dispatch(self, event, size):
        # Only an authorized, routine action emitted by the real controller
        # can cross the guest boundary. There is no operator to grant review.
        frame = self.session.frame
        if event.get("routine") is not True:
            self.models.metric("guest_review_required", 1)
        action = routine_input(event, frame)
        compiled = command(action, size)
        if (
            not self.session.active
            or event["turn"] != self.session.turn
            or event["id"] not in self.session.pending
            or self.session.frame is not frame
            or time.monotonic() - frame.received > 12
        ):
            raise Rejected("Guest proposal expired")
        self.pending = event["id"]
        return [compiled]

    async def predict(
        self, instruction, screen, answer, task_current_date=None, confirmed=False, refreshed=False
    ):
        size, image, _ = observation(screen, self.profile)
        first = self.seq == 0
        if first:
            self.accept(
                "control",
                mode="start",
                control=True,
                continuous=True,
                apps=[],
                pace=CONTROL_PACE,
                instructions=self.instructions,
                effort=self.effort,
            )
            self.models.task_date = task_current_date
        if confirmed != (self.pending is not None):
            raise Rejected("Missing or unsolicited guest receipt")
        if self.pending is not None:
            if self.pending not in self.session.pending:
                raise Rejected("Expired guest receipt")
            # The incoming screenshot was read after transport success. The
            # standard sequence fence verifies it without inventing clock data.
            self.accept("receipt", id=self.pending, result="ok")
            self.pending = None
        # A simulator answer alone cannot renew the previous frame's lifetime.
        if refreshed != self.question:
            raise Rejected("Missing or unsolicited clarification observation")
        self.seq += 1
        self.accept("frame", app="Ubuntu", window="guest", seq=self.seq, image=image)
        if first or self.question:
            text = instruction if first else answer
            if not isinstance(text, str) or not text.strip():
                raise Rejected("Missing instruction or simulator answer")
            self.question = False
            self.models.finished = False
            self.request = text
            self.accept("say", text=text)
        else:
            self.observed.set()
        event = await self.events.get()
        if self.error or not self.session.active:
            raise Rejected("Guest session stopped")
        if event["event"] == "action":
            actions = self.dispatch(event, size)
        elif event["event"] == "wait":
            actions = ["WAIT"]
        elif event["event"] == "idle" and self.question and self.reply:
            actions = []
        elif event["event"] == "idle":
            # DONE means that the actual controller finished its turn. Only
            # the upstream evaluator can establish that the task succeeded.
            completed = self.models.finished and not self.pending and not self.session.pending
            actions = ["DONE" if completed else "FAIL"]
        else:
            raise Rejected("Unexpected guest session event")
        response, self.reply = self.reply, ""
        return {"response": response, "actions": actions}


def record_metric(stats, name, value):
    if name in {"decision_ms", "reasoning_resolved_ms", "reasoning_ms", "first_delta_ms"}:
        samples = name.removesuffix("_ms") + "_samples_ms"
        stats.setdefault(samples, []).append(round(value, 2))
    elif name in {"reasoning_escalation", "decision_unavailable"}:
        stats[name] = stats.get(name, 0) + value
    else:
        stats[name] = round(value, 2)


def finish_metrics(stats):
    for key in list(stats):
        if key.endswith("_samples_ms") and len(stats[key]) == 1:
            stats[key.removesuffix("_samples_ms") + "_ms"] = stats.pop(key)[0]


async def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=("native", "balanced"), default="balanced")
    parser.add_argument("--effort", choices=("default", "none", "low", "medium"), default="default")
    parser.add_argument("--disconnected", action="store_true", help="Guest blocks outbound traffic")
    args = parser.parse_args()
    cfg = load()
    cfg.reasoning.headers()
    cfg.decision.headers()
    stats = {}

    def metric(name, value):
        record_metric(stats, name, value)

    async with GuestModels(cfg, metric) as models:
        metadata = {
            "policy": POLICY,
            "controller_max_steps": cfg.runtime.max_steps,
            "session_minutes": cfg.runtime.session_minutes,
            "reasoning": cfg.reasoning.model,
            "decision": cfg.decision.wire_model,
            "effort": control_effort(args.effort),
            "pace": CONTROL_PACE,
            "profile": args.profile,
            "min_probability": cfg.runtime.min_probability,
            "decision_images": cfg.decision.images,
        }
        print(json.dumps(metadata), flush=True)
        client = None
        try:
            while line := await asyncio.to_thread(sys.stdin.buffer.readline):
                msg = json.loads(line)
                if msg.get("reset"):
                    if client:
                        await client.close()
                    client = None
                    continue
                stats.clear()
                start = time.perf_counter()
                if not client:
                    client = GuestSession(
                        models, args.profile, args.effort, disconnected=args.disconnected
                    )
                try:
                    result = await client.predict(**msg)
                except Exception as exc:
                    # No exception text, model responses or private settings on the pipe.
                    code = "Uncertain" if isinstance(exc, Uncertain) else type(exc).__name__
                    for flag, name in (("timeout", "TimeoutError"), ("uncertain", "Uncertain")):
                        if stats.get(flag):
                            code = name
                    result = {"response": "", "actions": ["FAIL"], "error": code}
                    await client.close()
                    client = None
                finish_metrics(stats)
                stats["predict_ms"] = round((time.perf_counter() - start) * 1000, 2)
                print(json.dumps({**result, "timing": stats}), flush=True)
        finally:
            if client:
                await client.close()


if __name__ == "__main__":
    asyncio.run(main())
