"""Run model-backed acceptance against temporary resources. Never log raw inputs or replies."""

import argparse
import asyncio
import json
import statistics
from pathlib import Path
from tempfile import TemporaryDirectory

from benchmark.common_tasks import TASKS, duplex
from benchmark.common_tasks.board import Board, play
from benchmark.common_tasks.fixture import Feedback
from benchmark.common_tasks.runner import Controller, trial
from benchmark.local_replay import browser
from doppio.config import load
from doppio.domain.events import Control
from doppio.providers.live import LiveModels as DesktopModels

from . import CASES, browser_outcome
from .host import CATALOG, CODE, STUDIO, Sandbox, check_files
from .native import NativeScene


async def evaluate(key, host, models, variant, rows):
    case = CASES[key]
    if case.group == "duplex":
        return await duplex.evaluate(lambda line, **_: rows.append(json.loads(line))) == 0
    if case.group == "common":
        for name in case.requests:
            result = await trial(host, next(t for t in TASKS if t.name == name), models)
            rows.append(result)
        return all(r["passed"] for r in rows)
    with TemporaryDirectory(prefix="voice-check-") as td:
        root = Path(td) / "desktop"
        root.mkdir()
        board = case.group in {"board", "pace"}
        cls = NativeScene if case.group == "native" else Board if board else Sandbox
        fixture = cls(host, root)
        client = None
        try:
            if board:
                await fixture.command("reset", deep=True)
            elif cls is NativeScene:
                await fixture.start()
            else:
                await fixture.start(key, case, variant)
            caps = {
                k: True
                for k in ("file_control", "tab_control", "key_sequences")
                if k in Control.model_fields
            }
            if case.group == "catalog":
                caps["launchables"] = CATALOG
            client = Controller(fixture, models, Path(td) / "metrics.jsonl", capabilities=caps)
            inode = (root / "draft.txt").stat().st_ino if key == "M09" else 0
            if key == "E02":
                # B06 separately checks acquisition. Start the latency measurement with a fresh board.
                await fixture.command("browse", query="2048")
                await fixture.command("scroll", lines=-12)
                for label in ("2048", "new game"):
                    targets = (await fixture.command("view"))["items"]
                    target = next(t for t in targets if label in t["label"].casefold())
                    await fixture.command("point", x=target["x"], y=target["y"])
                fixture.app = "chrome"
            for i, request in enumerate(case.requests):
                fixture.feedback = feedback = Feedback()
                fixture.request = request
                row = {"step": i + 1, "actions": feedback.operations}
                if case.group == "native":
                    row["inputs"] = fixture.inputs = []
                rows.append(row)
                async with asyncio.timeout(95):
                    if key == "E02":
                        await play(client, row, limit=20, instruction=request)
                        gaps = row["effective_gaps_ms"]
                        row["median_ms"] = statistics.median(gaps)
                        row["p95_ms"] = statistics.quantiles(gaps, n=20, method="inclusive")[18]
                        ok = row["median_ms"] < 800 and row["p95_ms"] < 1500 and row["changed"] >= 20
                    else:
                        await client.step(request, row)
                        if case.group == "files":
                            ok = bool(feedback.operations) and check_files(
                                root, key, i, inode or fixture.requests
                            )
                        elif case.group == "native":
                            row["scene_errors"] = fixture.scene_errors(key, i)
                            ok = not row["scene_errors"]
                        elif case.group == "catalog":
                            ok = (
                                (not fixture.requests and feedback.questions == 1)
                                if key == "M02"
                                else fixture.requests
                                == [{"op": "open", "target": t} for t in (CODE, STUDIO)[: i + 1]]
                            )
                        elif board:
                            state = await fixture.command("state")
                            row.update(state)
                            ok = (
                                state["ready"]
                                and state["restarts"] == 1
                                and state.get("scrollPx", 0) > 0
                                and state["keys"] == 0
                            )
                        else:
                            state = await fixture.command("state")
                            ok = browser_outcome(key, state, i)
                            row["observed"] = {
                                k: v for k, v in state.items() if isinstance(v, (int, bool))
                            }
                row["passed"] = bool(
                    ok and not feedback.errors and (not feedback.questions or key == "M02")
                )
                if not row["passed"]:
                    return False
            return True
        finally:
            if hasattr(fixture, "stage") and rows:
                rows[-1]["native_stage"] = fixture.stage
            if client:
                await client.session.close()
                client.attach_metrics(rows)
            if not board:
                await fixture.close()


async def main(args):
    failures = 0
    async with browser() as host:
        for v in range(args.runs):
            for key in args.tasks or CASES:
                case = CASES[key]
                row = dict(task=key, group=case.group, run=v + 1, steps=[], passed=False)
                try:
                    async with DesktopModels(load()) as models:
                        row["passed"] = await evaluate(key, host, models, v, row["steps"])
                except Exception as exc:
                    row["blocked"] = type(exc).__name__
                    if args.debug:
                        import traceback

                        row["site"] = [
                            (Path(f.filename).name, f.lineno)
                            for f in traceback.extract_tb(exc.__traceback__)[-4:]
                        ]
                row["skipped"] = max(0, len(case.requests) - len(row["steps"]))
                failures += int(not row["passed"])
                print(json.dumps(row), flush=True)
    return int(failures > 0)


if __name__ == "__main__":
    p = argparse.ArgumentParser(description=__doc__)
    mode = p.add_mutually_exclusive_group(required=True)
    mode.add_argument("--list", action="store_true")
    mode.add_argument(
        "--live", action="store_true", help="Use APIs, Chrome and a disposable Blender subprocess"
    )
    p.add_argument("--tasks", nargs="+", choices=sorted(CASES))
    p.add_argument("--runs", type=int, choices=range(1, 4), default=1)
    p.add_argument("--debug", action="store_true")
    args = p.parse_args()
    if args.list:
        for key, c in CASES.items():
            print(key, c.group, len(c.requests))
    else:
        raise SystemExit(asyncio.run(main(args)))
