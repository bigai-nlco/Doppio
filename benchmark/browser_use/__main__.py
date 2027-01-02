"""Run real Chrome in separate temporary profiles. Only --live contacts providers."""

import argparse
import asyncio
import json
import os
import time
from contextlib import AsyncExitStack
from tempfile import TemporaryDirectory

from benchmark.common_tasks import TASKS
from benchmark.common_tasks.board import STEPS
from benchmark.common_tasks.board import evaluate as board_trial
from benchmark.common_tasks.runner import trial
from benchmark.local_replay import browser
from benchmark.voice_tasks import CASES
from benchmark.voice_tasks.__main__ import evaluate as voice_trial
from doppio.config import load
from doppio.providers.live import LiveModels as DesktopModels

BOARD = "browser.autonomous_2048"
COMMON = {task.name: task for task in TASKS if task.name.startswith(("browser.", "context."))}
VOICE = {
    key: case
    for key, case in CASES.items()
    if case.group
    in {"tabs", "page", "nested", "board", "common", "pace", "gesture", "canvas", "download"}
}
SUITES = {
    "web": [BOARD, *(name for name, task in COMMON.items() if "travel" in task.tags)],
    "context": [name for name, task in COMMON.items() if "travel" not in task.tags],
    "interaction": list(VOICE),
}


async def scenario(key, live, run):
    # Separate Node and Chrome lifetimes. A slow close or late receipt cannot
    # supply another task's reset, first screenshot or independent score.
    count = len(COMMON[key].steps if key in COMMON else STEPS if key == BOARD else VOICE[key].requests)
    started = time.monotonic()
    result = dict(task=key, run=run + 1, mode="live" if live else "selfcheck", steps=[], passed=False)
    try:
        with TemporaryDirectory(prefix="db-", dir="/private/tmp") as root:
            old = os.environ.get("DOPPIO_BROWSER_TMP")
            try:
                os.environ["DOPPIO_BROWSER_TMP"] = root
                async with AsyncExitStack() as stack:
                    host = await stack.enter_async_context(browser())
                    policy = await stack.enter_async_context(DesktopModels(load())) if live else None
                    if key in COMMON:
                        result.update(await trial(host, COMMON[key], policy))
                    elif key == BOARD:
                        result.update(await board_trial(host, policy))
                    else:
                        result["group"] = VOICE[key].group
                        result["passed"] = await voice_trial(key, host, policy, run, result["steps"])
            finally:
                if old is None:
                    os.environ.pop("DOPPIO_BROWSER_TMP", None)
                else:
                    os.environ["DOPPIO_BROWSER_TMP"] = old
    except Exception as error:
        result.update(passed=False, blocked=type(error).__name__)
    result.setdefault("skipped", max(0, count - len(result["steps"])))
    result["wall_ms"] = round((time.monotonic() - started) * 1000, 2)
    return result


async def main(args):
    os.environ["DOPPIO_TEST_CHROME_EXTENSION"] = "1"
    tasks = args.tasks or [
        key for group in args.groups for key in SUITES[group] if args.live or key in COMMON
    ]
    failed = 0
    for run in range(args.runs):
        for key in tasks:
            row = await scenario(key, args.live, run)
            print(json.dumps(row), flush=True)
            failed += not row["passed"]
    return int(failed > 0)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--live", action="store_true")
    mode.add_argument("--selfcheck", action="store_true")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--groups", nargs="+", choices=SUITES, default=list(SUITES))
    group.add_argument("--tasks", nargs="+", choices=[BOARD, *COMMON, *VOICE])
    parser.add_argument("--runs", type=int, default=1, choices=range(1, 4))
    args = parser.parse_args()
    if not args.live and (
        any(k not in COMMON for k in args.tasks or ()) or args.groups == ["interaction"]
    ):
        parser.error("Interactive tasks need explicit --live")
    raise SystemExit(asyncio.run(main(args)))
