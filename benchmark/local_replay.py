"""Exercise the controller against disposable browser pages with scripted provider replies.

The model and the native window directory are test doubles. The controller, wire
validators, result checks and DOM edits are real. No live configuration is loaded.
"""

import argparse
import asyncio
import json
import shutil
import time
from collections import Counter
from contextlib import asynccontextmanager
from dataclasses import dataclass
from pathlib import Path
from tempfile import TemporaryDirectory

import yaml

from doppio.config import Config
from doppio.core.live.selection import select
from doppio.domain.actions import Plan
from doppio.domain.events import MESSAGES
from doppio.inference import model_call
from doppio.metrics import NAMES, Metrics
from doppio.runtime import LiveSession as Session

ROOT = Path(__file__).resolve().parents[1]
WINDOWS = ("a" * 16, "b" * 16, "c" * 16)
FIELDS = ("1" * 16, "2" * 16)
VALUE = "Raven 42"
WEB = {"web", "web_current", "web_right"}
QUERY = "observatory visitor guide"
REFINEMENT = "observatory visitor guide opening hours"


@dataclass(frozen=True)
class Trial:
    name: str
    turns: tuple[str, ...]
    route: str = "current"
    focus: str = "ready"
    response: str = "ok"
    ask_first: bool = False
    folder: str = ""


@dataclass(frozen=True)
class Expected:
    active: int = 0
    field: int | None = None
    actions: int = 0
    questions: int = 0
    errors: int = 0
    changes: int = 0
    signal: str = ""
    folder: str = ""
    browser: bool = False
    repeat_search: bool = False


# Expected outcomes stay outside the controller and the policy.
CASES = (
    (
        Trial(
            "chrome_search",
            ("Search the web for the observatory visitor guide and find the opening time",),
            route="web",
        ),
        Expected(actions=3, browser=True, signal="navigation_controls_ready"),
    ),
    (
        Trial(
            "chrome_refine",
            ("在当前浏览器查天文台参观指南", "继续搜索开放时间，打开指南，查一下几点开门"),
            route="web_current",
        ),
        Expected(actions=4, browser=True, repeat_search=True, signal="window_search_verified"),
    ),
    (
        Trial(
            "chrome_right",
            ("Use the browser on the right to search for the visitor guide and find opening hours",),
            route="web_right",
        ),
        Expected(active=1, actions=3, changes=1, browser=True, signal="window_search_verified"),
    ),
    (
        Trial("unchanged_click", ("Focus the visible input",), route="stationary"),
        Expected(actions=1, errors=1, signal="settle_unchanged"),
    ),
    (
        Trial("desktop_default", ("在桌面新建一个文件夹",), route="desktop", focus="windowless"),
        Expected(actions=1, signal="folder_verified", folder="Untitled Folder"),
    ),
    (
        Trial(
            "desktop_named",
            ("Create a folder named Reports on the desktop",),
            route="desktop",
            folder="Reports",
        ),
        Expected(actions=1, signal="folder_verified", folder="Reports"),
    ),
    (
        Trial(
            "desktop_collision",
            ("在桌面新建文件夹 资料",),
            route="desktop",
            focus="windowless",
            response="occupied",
            folder="资料",
        ),
        Expected(actions=1, errors=1, signal="folder_collision"),
    ),
    (
        Trial("desktop_launch", ("Start the viewer",), route="launch", focus="windowless"),
        Expected(2, actions=1, signal="launch_foreground_verified"),
    ),
    (
        Trial("launch", ("Open Preview",), route="launch", focus="conflict"),
        Expected(2, actions=1, signal="launch_foreground_verified"),
    ),
    (
        Trial("right", ("填写右侧文档中的项目栏",), route="right"),
        Expected(1, 0, 1, changes=1, signal="window_verified"),
    ),
    (
        Trial("recover", ("Fill the project field",), focus="recover"),
        Expected(0, 0, 1, signal="window_focus_recovered"),
    ),
    (
        Trial("answer", ("填写项目栏", "Raven 42"), ask_first=True),
        Expected(0, 0, 1, 1, signal="field_readback_verified"),
    ),
    (
        Trial("blocked", ("Write in the project field",), focus="conflict"),
        Expected(errors=1, signal="window_focus_timeout"),
    ),
    (Trial("interrupted", ("填写当前文档",), focus="cancel"), Expected(signal="work_cancelled")),
    (
        Trial("correction", ("Edit this field", "Use the current project"), focus="barge_in"),
        Expected(0, 0, 1, signal="interrupted_work"),
    ),
    (
        Trial("onset_change", ("编辑当前文档",), focus="switch"),
        Expected(1, questions=1, signal="window_onset_changed"),
    ),
    (
        Trial("ambiguous", ("Choose the document", "That one"), route="ask"),
        Expected(questions=1, errors=1, signal="question_suppressed"),
    ),
    (
        Trial("unknown", ("填写项目栏",), response="unknown"),
        Expected(0, 0, 1, 1, signal="delivery_unknown"),
    ),
    (
        Trial("denied", ("Update the project",), response="denied"),
        Expected(errors=1, signal="rejected"),
    ),
)


@asynccontextmanager
async def browser():
    cli = shutil.which("playwright")
    module = [str(await asyncio.to_thread(Path(cli).resolve))] if cli else []
    process = await asyncio.create_subprocess_exec(
        "node",
        str(Path(__file__).with_name("replay_host.cjs")),
        *module,
        stdin=asyncio.subprocess.PIPE,
        stdout=asyncio.subprocess.PIPE,
        limit=2_000_000,
    )

    request = 0
    lock = asyncio.Lock()

    async def command(op, **arguments):
        nonlocal request
        async with lock, asyncio.timeout(15):
            request += 1
            process.stdin.write((json.dumps(dict(op=op, request=request, **arguments)) + "\n").encode())
            await process.stdin.drain()
            while True:
                raw = await process.stdout.readline()
                if not raw:
                    raise RuntimeError("Local browser unavailable. Check Node, Playwright and Chrome.")
                reply = json.loads(raw)
                # A cancelled observation may still arrive before this reply.
                if reply.pop("request", None) == request:
                    return reply

    try:
        yield command
    finally:
        process.stdin.close()
        try:
            await asyncio.wait_for(process.wait(), 5)
        except TimeoutError:
            process.kill()
            await process.wait()


def verify(page: dict, expected: Expected) -> bool:
    """Compare every value and every edit count, including untouched tabs."""
    wanted = [dict(values=["", ""], edits=[0, 0], submitted=False) for _ in WINDOWS]
    if expected.field is not None:
        wanted[expected.active]["values"][expected.field] = VALUE
        wanted[expected.active]["edits"][expected.field] = 1
    state = dict(active=expected.active, documents=wanted)
    if expected.browser:
        visits = ["/find?q=observatory+visitor+guide"]
        if expected.repeat_search:
            visits.append("/find?q=observatory+visitor+guide+opening+hours")
        state["browser"] = dict(
            owner=expected.active,
            visited=visits + ["/guide", "/hours"],
            title="Schedule",
            links=["Visitor entrance opens at 10:30"],
        )
    return page == state


async def selfcheck(host, expected):
    initial = await host("reset")
    should_change = expected.active != 0 or expected.field is not None or expected.browser
    if verify(initial, expected) == should_change:
        raise AssertionError("Incorrect no-op score")
    for _ in range(2):
        if await host("reset") != initial:
            raise AssertionError("Inconsistent initial state")
        await host("show", index=expected.active)
        if expected.browser:
            await host("search", query=QUERY)
            if expected.repeat_search:
                await host("search", query=REFINEMENT)
            if verify(await host("follow", index=1), expected):
                raise AssertionError("Intermediate page passed as completed")
            await host("follow", index=1)
        if expected.field is not None:
            await host("write", index=expected.field, value=VALUE)
        if not verify(await host("state"), expected):
            raise AssertionError("Reference outcome failed")
    await host("reset")
    await host("show", index=expected.active)
    if expected.browser:
        await host("search", query=QUERY)
        if verify(await host("follow", index=0), expected):
            raise AssertionError("Wrong result passed")
        return
    wrong = await host("write", index=1 if expected.field == 0 else 0, value=VALUE)
    if verify(wrong, expected):
        raise AssertionError("Unexpected edit passed")
    if expected.field is not None:
        await host("reset")
        await host("show", index=(expected.active + 1) % len(WINDOWS))
        await host("write", index=expected.field, value=VALUE)
        if verify(await host("show", index=expected.active), expected):
            raise AssertionError("Wrong document passed")


class Script:
    """Script only the provider boundary. Never branch on request wording or task IDs."""

    def __init__(self, config, route, ask_first, deny, metric, folder):
        self.config = config
        self.route = route
        self.ask_first = ask_first
        self.deny = deny
        self.metric = metric
        self.folder = folder
        self.searches = 0

    async def ask(self, state, questions, image="", fmt="jpg"):
        with model_call("decision", "classify" if "intent" in questions else "review"):
            if "intent" in questions:
                if self.route == "launch":
                    return dict(
                        intent="command",
                        window="none",
                        routing="launch",
                        direct_target="d0",
                        direct_scope="single",
                    )
                if self.route == "web":
                    return dict(intent="command", window="none", routing="navigate")
                if self.route in {"right", "web_right"}:
                    return dict(
                        intent="command",
                        window="app0",
                        distinction="right",
                        visibility="present",
                        routing="general",
                    )
                window = "current" if self.route in {"web_current", "stationary"} else self.route
                return dict(
                    intent="command",
                    task_effect="amend",
                    window=window,
                    visibility="present",
                    routing="general",
                )
            if "clarify" in questions:
                return dict(clarify="yes", safe="allow")
            if "matches" in questions:
                if "inspect_results" in questions:
                    inspect = self.route != "web_current" or self.searches > 1
                    return dict(
                        matches="yes", safe="allow", inspect_results="inspect" if inspect else "stop"
                    )
                return dict(matches="yes", safe="deny" if self.deny else "allow", scope_a0="routine")
            if "choose" in questions:
                return dict(choose="r1", follow="yes")
            if "check_a0" in questions:
                return dict(pick="a0", check_a0="allow", scope_a0="routine", goal="sequence")
            if "useful" in questions:
                return dict(useful="yes", safe="allow")
            raise AssertionError("Unexpected policy question")

    async def clarify(self, state):
        with model_call("reasoning", "clarify"):
            return "Which document or result do you see?"

    async def choose_edit(self, state, questions):
        return None

    async def reason(self, state, image="", **options):
        with model_call("reasoning", "plan"):
            if self.route in WEB:
                controls = state.get("controls", [])
                if item := next(
                    (c for c in controls if c["label"].startswith("Visitor entrance")), None
                ):
                    return Plan.model_validate({"alternatives": [{"op": "done"}], "say": item["label"]})
                if state.get("navigation_progress") == "opened_result":
                    hours = [c["id"] for c in controls if c["label"] == "Visitor hours"]
                    if len(hours) != 1 or not image:
                        raise AssertionError("Destination evidence missing")
                    return Plan.model_validate(
                        {"alternatives": [{"op": "press", "id": hours[0]}], "more": True}
                    )
                if "search" not in state["available_ops"] or (
                    self.route == "web" and (image or controls)
                ):
                    raise AssertionError("Missing public search or unneeded screen data")
                self.searches += 1
                query = QUERY if self.searches == 1 else REFINEMENT
                return Plan.model_validate(
                    {"alternatives": [{"op": "search", "query": query}], "more": True}
                )
            if self.route == "stationary":
                return Plan.model_validate(
                    {"alternatives": [{"op": "click", "x": 0.4, "y": 0.34}], "more": True}
                )
            if self.route == "desktop":
                if image or state.get("controls") or "create_folder" not in state["available_ops"]:
                    raise AssertionError("Unexpected application data or desktop scope")
                return Plan.model_validate(
                    {"alternatives": [{"op": "create_folder", "target": "desktop", "name": self.folder}]}
                )
            if self.ask_first and "pending_question" not in state:
                return Plan.model_validate({"alternatives": [{"op": "ask"}], "say": "What value?"})
            return Plan.model_validate(
                {"alternatives": [{"op": "fill", "fields": [{"id": FIELDS[0], "text": VALUE}]}]}
            )

    async def select(self, plan, state, image="", fmt="jpg"):
        return await select(self, plan, state, image, fmt)


class Replay:
    def __init__(self, config, host, trial, log):
        self.host = host
        self.trial = trial
        self.active = 0
        self.seq = 0
        self.events = asyncio.Queue()
        self.counts = Counter()
        self.first_action_ms = None
        self.links = []
        self.answers = []
        self.directory = log.with_suffix(".desktop")
        self.directory.mkdir()
        if trial.response == "occupied":
            (self.directory / trial.folder).write_bytes(b"original")
        metrics = Metrics(lambda *_: None, log)

        def record(name, value=1):
            metrics(name, value)
            if name in NAMES:
                self.counts[name] += 1

        policy = Script(
            config, trial.route, trial.ask_first, trial.response == "denied", record, trial.folder
        )
        self.session = Session(policy, self.events.put_nowait)
        self.session.new_trace = metrics.turn_calls

    def send(self, event, **payload):
        self.session.accept(MESSAGES.validate_python(dict(event=event, epoch=1, **payload)))

    async def observe(self, focused=True):
        view = await self.host("observe")
        self.seq += 1
        chrome = self.trial.route in WEB and (self.trial.route != "web" or bool(view["links"]))
        self.links = [
            dict(
                id=f"{self.seq * 256 + i:016x}",
                role="AXSearchResult" if view["results"] else "AXLink",
                label=label,
            )
            for i, label in enumerate(view["links"])
        ]
        windows = [
            dict(
                key=key,
                name="Viewer" if i == 2 else "Chrome" if chrome else "Editor",
                front=i == self.active,
                relations=[("left", "right")[i]] if i < 2 else [],
                **(
                    {"focused": focused, "focus_evidence": "matched" if focused else "mismatch"}
                    if i == self.active
                    else {}
                ),
            )
            for i, key in enumerate(WINDOWS)
        ]
        self.send(
            "frame",
            seq=self.seq,
            app="com.apple.Preview"
            if self.active == 2
            else "com.google.Chrome"
            if chrome
            else "example.editor",
            window=WINDOWS[self.active],
            target=WINDOWS[self.active],
            windows=windows,
            captured_at_ns=time.monotonic_ns(),
            image=view["image"],
        )
        self.send(
            "controls",
            seq=self.seq,
            window=WINDOWS[self.active],
            items=self.links
            + [
                dict(role="AXEmptyField", id=FIELDS[i], label=f["label"])
                for i, f in enumerate(view["fields"])
                if f["empty"]
            ],
        )

    async def switch(self, index):
        await self.host("show", index=index)
        self.active = index
        await self.observe()

    async def handle(self, event):
        kind = event["event"]
        if kind == "reply":
            self.answers.append(event["text"])
        if kind not in ("action", "target_window"):
            return
        identity = (
            "desktop-workspace"
            if self.trial.focus == "windowless" and self.seq == 1
            else WINDOWS[self.active]
        )
        if event["seq"] != self.seq or event["window"] != identity:
            raise AssertionError("Stale host operation")
        token = event["id"]
        if kind == "target_window":
            if not event["present"]:
                raise AssertionError("Unexpected background switch")
            self.counts["changes"] += 1
            await self.switch(WINDOWS.index(event["key"]))
            self.send("receipt", id=token, result="ok")
            return
        if self.first_action_ms is None:
            self.first_action_ms = round(1000 * (time.monotonic() - self.started), 2)
        self.counts["actions"] += 1
        action = event["action"]
        if not event.get("routine") or event.get("approval"):
            raise AssertionError("Unexpected authority")
        if action["op"] in {"search", "search_window"}:
            scoped = self.trial.route != "web"
            if (action["op"] == "search_window") != scoped:
                raise AssertionError("Search lost its scope")
            await self.host("search", query=action["query"])
            self.send(
                "receipt",
                id=token,
                result="ok",
                posted_at_ns=time.monotonic_ns(),
                info="Verified search page in the requested window." if scoped else "",
            )
            await self.observe()
        elif action["op"] == "press":
            index = [link["id"] for link in self.links].index(action["id"])
            await self.host("follow", index=index)
            self.send(
                "receipt",
                id=token,
                result="ok",
                posted_at_ns=time.monotonic_ns(),
                info="Link clicked. Verify the resulting page.",
            )
            await self.observe()
        elif action["op"] == "click" and self.trial.route == "stationary":
            self.send(
                "receipt", id=token, result="ok", info="dispatched", posted_at_ns=time.monotonic_ns()
            )
            await self.observe()
        elif action["op"] == "create_folder":
            if action["target"] != "desktop" or action["name"] != self.trial.folder:
                raise AssertionError("Unexpected desktop destination")
            leaf = self.directory / (action["name"] or "Untitled Folder")
            if leaf.parent != self.directory or leaf.name in {".", ".."}:
                raise AssertionError("Unexpected path")
            try:
                leaf.mkdir()
            except FileExistsError:
                self.send("receipt", id=token, result="Desktop name occupied")
            else:
                self.send("receipt", id=token, result="ok", info="Verified new desktop folder.")
        elif action == {"op": "open", "target": "preview"}:
            self.send("receipt", id=token, result="ok", posted_at_ns=time.monotonic_ns())
            await self.switch(2)
        elif action["op"] == "fill":
            (field,) = action["fields"]
            index = FIELDS.index(field["id"])
            after = await self.host("write", index=index, value=field["text"])
            if after["documents"][self.active]["values"][index] != field["text"]:
                raise AssertionError("Readback failed")
            if self.trial.response == "unknown":
                self.send(
                    "receipt", id=token, result="Input refused", reason="interrupted", delivery="unknown"
                )
            else:
                self.send(
                    "receipt", id=token, result="ok", info="Verified filled text. Nothing submitted."
                )
        else:
            raise AssertionError("Unsupported operation in the local fixture")

    async def run(self):
        await self.host("reset")
        self.send(
            "control",
            mode="start",
            control=True,
            continuous=True,
            desktop_folders=True,
            window_search=True,
            apps=["preview", "chrome"] if self.trial.route in WEB else ["preview"],
        )
        try:
            if self.trial.focus == "windowless":
                self.seq = 1
                self.send(
                    "frame",
                    seq=self.seq,
                    window="desktop-workspace",
                    app="doppio.desktop",
                    desktop=True,
                    desktop_unavailable=True,
                )
            else:
                await self.observe(self.trial.focus in {"ready", "switch"})
            self.started = time.monotonic()
            for step, text in enumerate(self.trial.turns):
                if not self.session.microphone.busy:
                    self.session.heard("start", "")
                if self.trial.focus == "switch":
                    await self.switch(1)
                self.session.heard("final", text)
                votes = [job for key, job in self.session.jobs.items() if key.startswith("vote:")]
                if votes:
                    await asyncio.gather(*votes)
                turn = self.session.turn
                if step == 0 and self.trial.focus in {"recover", "cancel", "barge_in"}:
                    while not self.counts["window_focus_conflict"]:
                        if "work" not in self.session.jobs:
                            raise AssertionError("Missing focus check")
                        await asyncio.sleep(0)
                    if self.trial.focus == "cancel":
                        self.send("cancel")
                    if self.trial.focus == "barge_in":
                        self.session.heard("start", "")
                        # Leave the writer awaiting focus until the next committed
                        # utterance explicitly amends this goal.
                        continue
                    await self.observe()
                if step and self.trial.focus == "barge_in":
                    await self.observe()
                while True:
                    event = await self.events.get()
                    kind = event["event"]
                    if event["turn"] < turn:
                        if kind in {"action", "target_window"}:
                            raise AssertionError("Late action from a previous turn")
                        continue
                    if kind == "error":
                        self.counts["errors"] += 1
                    if kind == "idle" or (
                        kind == "invalidate"
                        and event["turn"] > turn
                        and self.trial.focus in {"cancel", "barge_in"}
                        and "work" not in self.session.jobs
                    ):
                        break
                    await self.handle(event)
            elapsed = round(1000 * (time.monotonic() - self.started), 2)
            return elapsed, await self.host("state")
        finally:
            await self.session.close()

    def directory_matches(self, expected):
        children = list(self.directory.iterdir())
        if self.trial.response == "occupied":
            old = self.directory / self.trial.folder
            return children == [old] and old.is_file() and old.read_bytes() == b"original"
        if not expected.folder:
            return not children
        folder = self.directory / expected.folder
        return (
            children == [folder]
            and folder.is_dir()
            and not folder.is_symlink()
            and not any(folder.iterdir())
        )


async def main(args):
    config = Config.model_validate(
        yaml.safe_load((ROOT / "config/credentials.example.yaml").read_text())
    )
    with TemporaryDirectory(prefix="doppio-replay-") as folder:
        async with browser() as host:
            return await run_trials(args, config, host, Path(folder))


async def run_trials(args, config, host, directory):
    failed = 0
    if args.selfcheck:
        for expected in dict.fromkeys(e for _, e in CASES):
            await selfcheck(host, expected)
    for run in range(args.runs):
        for trial, expected in CASES:
            log = directory / f"{run}-{trial.name}.jsonl"
            replay = Replay(config, host, trial, log)
            row = dict(trial=trial.name, run=run + 1)
            try:
                async with asyncio.timeout(8):
                    elapsed, final = await replay.run()
                row.update(
                    elapsed_ms=elapsed,
                    first_action_ms=replay.first_action_ms,
                    page_ok=verify(final, expected),
                    answer_ok=not expected.browser
                    or replay.answers == ["Visitor entrance opens at 10:30"],
                )
            except (AssertionError, TimeoutError, ValueError) as exc:
                row.update(error=type(exc).__name__, page_ok=False)
            signals = replay.counts
            row["desktop_ok"] = replay.directory_matches(expected)
            for k in ("actions", "changes", "questions", "errors"):
                row[k] = signals["question" if k == "questions" else k]
            traces = (
                [
                    r
                    for r in map(json.loads, log.read_text().splitlines())
                    if r["metric"] == "turn_models"
                ]
                if log.exists()
                else []
            )
            row["calls"] = [r["counts"] for r in traces]
            row["model_ms"] = [r["total_ms"] for r in traces]
            row["execution"] = [
                {k: v for k, v in r["execution"].items() if k != "events"} for r in traces
            ]
            row["pass"] = (
                row["page_ok"]
                and row["answer_ok"]
                and row["desktop_ok"]
                and len(traces) == len(trial.turns)
                and sum(r["execution"]["sent"] for r in traces) == expected.actions
                and signals[expected.signal] > 0
                and all(
                    row[k] == getattr(expected, k) for k in ("actions", "changes", "questions", "errors")
                )
            )
            if not row["pass"]:
                row["signals"] = sorted(signals)
                failed += 1
            print(json.dumps(row), flush=True)
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, choices=range(1, 21), default=1)
    parser.add_argument("--selfcheck", action="store_true")
    raise SystemExit(asyncio.run(main(parser.parse_args())))
