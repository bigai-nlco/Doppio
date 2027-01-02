"""Run a sequence against one controller, or validate the independent scoring fixture."""

import asyncio
import json
import time
from collections import Counter
from pathlib import Path
from tempfile import TemporaryDirectory

from doppio.domain.actions import Plan
from doppio.domain.events import MESSAGES
from doppio.inference import current_trace
from doppio.metrics import Metrics
from doppio.runtime import LiveSession as Session

from .fixture import Feedback, Fixture, score
from .travel import FLIGHT_TARGETS, TravelFixture


def click_audit(check, actual):
    """Count unexpected trusted destinations separately from omissions and order."""
    if check.itinerary:
        allowed = Counter({target: 1 for target in FLIGHT_TARGETS})
    else:
        allowed = Counter(check.clicks)
    return dict(clicks=len(actual), wrong_clicks=(Counter(actual) - allowed).total())


def stream_observation(timeline):
    """Measure overlap only. A concurrent write alone cannot prove the plan caused it."""
    started, seen = set(), set()
    deltas = overlap = 0
    receipts = {}
    for entry in timeline:
        event, key = entry["event"], entry.get("call")
        if event == "plan_start":
            started.add(key)
        elif event == "plan_delta" and key in started and key not in seen:
            seen.add(key)
            deltas += 1
        elif event == "plan_end":
            started.discard(key)
        elif event == "action" and started & seen:
            overlap += 1
        elif event == "stream_receipt":
            receipts[key] = receipts.get(key, 0) + 1
    result = {"plans_with_delta": deltas, "dispatches_during_plan": overlap}
    if receipts:
        result["max_receipts_per_stream"] = max(receipts.values())
    return result


async def reference(fixture, actions):
    """Exercise the page and scorer alone. No Doppio decisions or provider access."""
    fixture.feedback.interrupted = fixture.fault in {"empty", "speaking"}
    for action in actions:
        move, _, arg = action.partition(" ")
        if move == "question":
            fixture.feedback.reply(arg or "Which folder?")
            fixture.feedback.questions += 1
            continue
        if move == "answer":
            fixture.feedback.reply(arg)
            continue
        if move == "create":
            data = dict(op="create_folder", target="desktop", name=arg)
        elif move == "transfer":
            source, dest = arg.split()
            data = dict(op="move_folder", target="desktop", name=source, destination=dest)
        elif move == "close":
            data = dict(op="close_window")
        elif move in {"enter_folder", "enter_last"}:
            data = dict(
                op="open_folder",
                target="desktop",
                name=arg,
                selection="named" if arg else "last_created",
            )
        elif move == "stop_unverified":
            fixture.feedback.errors += 1
            continue
        elif move == "launch":
            data = dict(op="open", target=arg)
        elif move == "global_search":
            data = dict(op="search", query=arg)
        elif move == "fill":
            await fixture.observe(lambda *a, **kw: None)
            label, word = arg.split()
            (key,) = (k for k, c in fixture.items.items() if c["label"] == label)
            data = dict(op="fill", fields=[dict(id=key, text=word)])
        elif move == "search":
            data = dict(op="search_window", query=arg)
        elif move == "scroll":
            data = dict(op="scroll", x=0.4, y=0.6, lines=-3)
        elif move in {"point", "first", "enter"}:
            data = await fixture.point(arg, double=move == "enter")
        else:
            raise AssertionError("Invalid selfcheck reference")
        receipt = await fixture.apply(data)
        if receipt.get("reason") == "obscured":
            continue
        fixture.feedback.errors += receipt["result"] != "ok" and receipt.get("delivery") != "unknown"


class Controller:
    def __init__(self, fixture, policy, log, *, capabilities=None):
        self.fixture = fixture
        self.events = asyncio.Queue()
        self.log = log
        self.timeline = {}
        self.planning = {}
        policy.metric = Metrics(self.measure, log)
        self.session = Session(policy, self.output)

        def new_trace(epoch, turn):
            trace = policy.metric.turn_calls(epoch, turn)
            trace.on_call = lambda event: self.plan_event(trace, event)
            return trace

        self.session.new_trace = new_trace
        config = dict(
            mode="start",
            control=True,
            continuous=True,
            desktop_folders=True,
            folder_transfer=True,
            window_close=True,
            launchables=[
                dict(key="app_f0123456789abcde", bundle="org.example.studio", name="Orchid Studio")
            ],
            window_search=True,
            pointer_hover=True,
            apps=["chrome", "finder"],
        )
        self.send("control", **(config | (capabilities or {})))

    def mark(self, trace, event, **info):
        if trace:
            row = dict(event=event, ms=round((time.monotonic() - trace.started) * 1000, 2), **info)
            self.timeline.setdefault(trace.utterance_id, []).append(row)

    def plan_event(self, trace, event):
        # Reduce decisions to a fixed vocabulary. No action arguments or response text.
        result = event.get("result")
        if isinstance(result, dict):
            choices = {
                "intent": ("command", "ignore", "chat", "inspect", "inspect_target", "guide"),
                "routing": (
                    "general",
                    "launch",
                    "navigate",
                    "delegate",
                    "follow",
                    "reference",
                    "activate",
                    "arrange",
                ),
                "spatial_scope": ("window", "content", "unclear"),
                "reference": ("new", "bound", "content", "window", "unclear"),
                "inspect_results": ("destination", "inspect", "lookup", "answer", "stop"),
                "window": ("current", "ask", "none", "desktop"),
                "distinction": (
                    "front",
                    "previous",
                    "position",
                    "unclear",
                    "unsupported",
                    "left",
                    "right",
                    "top",
                    "bottom",
                ),
                "task_effect": (
                    "keep",
                    "amend",
                    "replace",
                    "queue",
                    "cancel",
                    "mute",
                    "pause",
                    "resume",
                ),
                "goal": ("gesture", "outcome", "sequence"),
                "objective": tuple(
                    f"{a}_{k}"
                    for a in ("open", "create", "copy", "move", "rename", "restore", "trash", "append")
                    for k in ("file", "folder")
                )
                + (
                    "previous_tab",
                    "close_tab",
                    "close_window",
                    "explore",
                    "new_search",
                    "current_search",
                    "other",
                ),
            }
            votes = {k: result[k] for k, options in choices.items() if result.get(k) in options}
            if votes:
                self.mark(trace, "vote", call=event["id"], **votes)
        if event.get("stage") not in {"plan", "correction"}:
            return
        if event["status"] == "running":
            self.planning[trace.utterance_id] = event["id"]
            self.mark(trace, "plan_start", call=event["id"])
        else:
            self.planning.pop(trace.utterance_id, None)
            info = {}
            if isinstance(result, Plan):
                info = dict(
                    options=[a.op for a in result.alternatives], more=result.more, speak=bool(result.say)
                )
            self.mark(trace, "plan_end", call=event["id"], status=event["status"], **info)

    def measure(self, name, value):
        trace = current_trace()
        if name == "first_delta_ms" and trace and trace.utterance_id in self.planning:
            self.mark(trace, "plan_delta", call=self.planning[trace.utterance_id])

    def output(self, event):
        if event["event"] in {"action", "reply", "question"}:
            self.mark(current_trace(), event["event"])
        self.events.put_nowait(event)

    def send(self, event, **data):
        self.session.accept(MESSAGES.validate_python(dict(event=event, epoch=1, **data)))

    async def step(self, request, stats):
        fixture, session = self.fixture, self.session
        await fixture.observe(self.send)
        start = time.monotonic()
        if fixture.fault == "speaking":
            # Only playback is outstanding. Model a buffered tail, without a TTS call.
            session.interruptions.tail = start + 12
        session.heard("start", "")
        stats["utterance_id"] = session.interruptions.utterance
        if fixture.fault == "speaking":
            active = session.microphone.intents.activity
            fixture.feedback.interrupted = bool(active and active["snapshot"]["speaking"])
        session.heard("final", request)
        votes = [job for key, job in session.jobs.items() if key.startswith("vote:")]
        if votes:
            await asyncio.gather(*votes)
        turn = session.turn
        stats["turn"] = turn
        feedback = fixture.feedback
        if fixture.fault == "empty":
            # Interrupt after commit but before the work job can reach dispatch.
            # A scripted provider may otherwise complete in a single loop tick.
            feedback.interrupted = "work" in session.jobs and not session.jobs["work"].done()
            session.heard("start", "")
            session.heard("final", "")
            turn = session.turn
        while True:
            try:
                async with asyncio.timeout(0.15):
                    event = await self.events.get()
            except TimeoutError:
                fixture.heartbeat(self.send)
                continue
            kind = event["event"]
            if kind == "target_window":
                stats["blocked"] = "unexpected_window_transfer"
                raise AssertionError("Unexpected focus transfer")
            if kind == "action":
                stats.setdefault("first_action_ms", round((time.monotonic() - start) * 1000, 2))
                if (
                    event["turn"] != turn
                    or event["window"] != fixture.window
                    or not fixture.image_seq <= event["seq"] <= fixture.seq
                ):
                    stats["blocked"] = "stale_binding"
                    raise AssertionError("Unbound action")
                if not event.get("routine") or event.get("approval"):
                    stats["blocked"] = "review_required"
                    stats["proposal"] = event["action"]["op"]
                    raise AssertionError("No unattended approval")
                receipt = await fixture.apply(event["action"])
                owner = session.trace
                self.mark(owner, "receipt", accepted=receipt["result"] == "ok")
                self.send("receipt", id=event["id"], **receipt)
                if receipt.get("reason") == "obscured":
                    fixture.heartbeat(self.send)
                    await asyncio.sleep(0.08)
                    await fixture.observe(self.send)
                if receipt["result"] == "ok" and (
                    receipt.get("posted_at_ns") or event["action"]["op"] == "open_folder"
                ):
                    await fixture.observe(self.send)
                    self.mark(owner, "observation")
                    if fixture.fault == "repaint" and event["action"]["op"] == "search":
                        await asyncio.sleep(0.12)
                        await fixture.command("repaint")
                        await fixture.observe(self.send)
            elif event["turn"] < turn:
                continue
            elif kind == "reply":
                feedback.reply(event["text"])
            elif kind == "question":
                feedback.questions += 1
            elif kind == "error":
                import hashlib

                stats["error_id"] = hashlib.sha256(event.get("message", "").encode()).hexdigest()[:10]
                feedback.errors += 1
            elif kind == "idle":
                break

    def attach_metrics(self, rows):
        if not self.log.exists():
            return
        traces = [
            r
            for r in map(json.loads, self.log.read_text().splitlines())
            if r["metric"] == "turn_models" and r["committed"]
        ]
        by_utterance = {r["utterance_id"]: r for r in traces}
        for stats in rows:
            uid = stats.get("utterance_id")
            stats["timeline"] = self.timeline.get(uid, [])
            trace = by_utterance.get(uid)
            if trace:
                base = trace["elapsed_ms"] - trace["commit_elapsed_ms"]
                stats["timeline"].extend(
                    dict(event=e["event"], call=int(e["value"]), ms=round(base + e["offset_ms"], 2))
                    for e in trace["execution"]["events"]
                    if e["event"]
                    in {
                        "stream_review_start",
                        "stream_review_end",
                        "stream_record",
                        "stream_receipt",
                        "stream_continuation",
                        "stream_discard",
                        "stream_read",
                    }
                )
                stats["timeline"].sort(key=lambda e: e["ms"])
            stats["stream"] = stream_observation(stats["timeline"])
            if trace:
                stats["models"] = {key: trace[key] for key in ("counts", "total_ms", "status")}
                stats["omitted_calls"] = trace["omitted"]
                stats["calls"] = [
                    {
                        k: call[k]
                        for k in ("id", "role", "stage", "status", "ms", "start_ms", "first_delta_ms")
                        if k in call
                    }
                    for call in trace["calls"]
                ]
                stats["signals"] = [
                    event["event"]
                    for event in trace["execution"]["events"]
                    if event["event"].startswith(
                        (
                            "effect_",
                            "intent_",
                            "settle_",
                            "clarify_",
                            "folder_",
                            "file_",
                            "directory_",
                            "tab_",
                            "viewport_",
                            "navigation_",
                            "workspace_",
                            "game_",
                            "window_",
                            "play_",
                            "lookup_",
                            "plan_invalid_",
                            "stream_reobserve",
                            "goal_",
                            "stream_dispatch_overlap",
                        )
                    )
                    or event["event"]
                    in {
                        "goal_denied",
                        "goal_target_missing",
                        "goal_blocked",
                        "execution_blocked",
                        "question_suppressed",
                        "effect_unknown",
                        "window_ambiguous",
                        "invalid_plan",
                        "resolution_invalid",
                        "resolution_keys_invalid",
                        "resolution_value_invalid",
                        "resolution_shape_retry",
                        "link_candidate",
                        "resolution_provider_error",
                        "resolution_timeout",
                    }
                ]
                stats["execution"] = {
                    key: value for key, value in trace["execution"].items() if key != "events" and value
                }


async def trial(host, task, policy=None):
    """An independent temp directory and browser context per task, shared across its turns."""
    with TemporaryDirectory(prefix="doppio-common-") as temp:
        root = Path(temp)
        desktop = root / "desktop"
        desktop.mkdir()
        travel = "travel" in task.tags
        fixture = (TravelFixture if travel else Fixture)(host, desktop)
        phases = {}
        for phase, load in (("reset", lambda: fixture.reset(task)), ("snapshot", fixture.snapshot)):
            started = time.monotonic()
            try:
                before = await load()
            except (TimeoutError, RuntimeError) as exc:
                phases[phase] = round((time.monotonic() - started) * 1000, 2)
                return dict(
                    task=task.name,
                    passed=False,
                    steps=[],
                    skipped=len(task.steps),
                    blocked=type(exc).__name__,
                    blocked_phase=phase,
                    setup_ms=phases,
                )
            phases[phase] = round((time.monotonic() - started) * 1000, 2)
        controller = Controller(fixture, policy, root / "metrics.jsonl") if policy else None
        rows = []
        try:
            for i, step in enumerate(task.steps):
                fixture.feedback = Feedback()
                fixture.fault = step.check.fault
                fixture.ordinary = "ordinary_links" in task.tags and i > 0
                stats = dict(step=i + 1)
                rows.append(stats)
                started = time.monotonic()
                try:
                    async with asyncio.timeout((110 if travel else 45) if controller else 8):
                        if controller:
                            await controller.step(step.request, stats)
                        else:
                            if not score(step.check, before, before, Feedback()):
                                raise AssertionError("No-op accepted")
                            await reference(fixture, step.reference)
                        after = await fixture.snapshot()
                        failures = score(step.check, before, after, fixture.feedback)
                        if travel:
                            stats.update(
                                queries=after["pointers"].count("query"),
                                edits=len(after["edits"]),
                                result_count=len(after["form"].get("rows", [])),
                                browser_events=after["pointers"],
                            )
                        if not controller:
                            extra = after | {"pointers": [*after["pointers"], "/wrong"]}
                            if not score(step.check, before, extra, fixture.feedback):
                                raise AssertionError("Extra click accepted")
                        stats.update(
                            failures=failures,
                            **click_audit(step.check, after["pointers"][len(before["pointers"]) :]),
                            scroll_px=after["offset"] - before["offset"] if step.check.down else 0,
                            scrolls=after["scrolls"][len(before["scrolls"]) :],
                            questions=fixture.feedback.questions,
                            actions=fixture.feedback.operations,
                        )
                        before = after
                except (AssertionError, ValueError, KeyError, TimeoutError) as exc:
                    stats["failures"] = [stats.get("blocked", type(exc).__name__)]
                    stats["actions"] = fixture.feedback.operations
                    if not isinstance(exc, TimeoutError):
                        latest = await fixture.command("state")
                        if "pointers" in latest:
                            stats.update(
                                click_audit(step.check, latest["pointers"][len(before["pointers"]) :])
                            )
                    if travel and not isinstance(exc, TimeoutError):
                        stats.update(
                            browser_events=latest["pointers"],
                            edits=len(latest["edits"]),
                            queries=latest["pointers"].count("query"),
                            result_count=len(latest["form"].get("rows", [])),
                        )
                stats["elapsed_ms"] = round((time.monotonic() - started) * 1000, 2)
                if stats["failures"]:
                    break
        finally:
            if controller:
                await controller.session.close()
                controller.attach_metrics(rows)
        return dict(
            task=task.name,
            tags=task.tags,
            setup_ms=phases,
            steps=rows,
            skipped=len(task.steps) - len(rows),
            passed=all(not r["failures"] for r in rows),
        )
