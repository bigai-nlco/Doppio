"""Self-check isolated tasks, or explicitly opt into configured model calls."""

import argparse
import asyncio
import json

from doppio.config import load
from doppio.providers.live import LiveModels as DesktopModels

from ..local_replay import browser
from . import SESSION_TASKS, TASKS
from .runner import trial


async def run(args):
    tasks = (
        SESSION_TASKS
        if args.session
        else [task for task in TASKS if not args.tasks or task.name in args.tasks]
    )
    if args.list:
        if args.browser_use:
            print("browser.autonomous_2048 5 online live")
            for task in TASKS:
                if "travel" in task.tags:
                    print(task.name, len(task.steps), *task.tags)
            return 0
        for task in tasks:
            print(task.name, len(task.steps), *task.tags)
        return 0
    failed = 0
    async with browser() as host:
        if args.browser_use:
            from .board import evaluate

            for n in range(args.runs or 1):
                async with DesktopModels(load()) as models:
                    result = await evaluate(host, models)
                print(json.dumps(dict(mode="live", run=n + 1, **result)), flush=True)
                failed += not result["passed"]
            tasks = [t for t in tasks if "travel" in t.tags]
        for task in tasks:
            for n in range(args.runs or (2 if args.selfcheck else 1)):
                if args.live:
                    async with DesktopModels(load()) as models:
                        result = await trial(host, task, models)
                else:
                    result = await trial(host, task)
                print(
                    json.dumps(dict(mode="live" if args.live else "selfcheck", run=n + 1, **result)),
                    flush=True,
                )
                failed += not result["passed"]
    return int(bool(failed))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group(required=True)
    modes.add_argument("--selfcheck", action="store_true", help="Run reference actions, no models")
    modes.add_argument(
        "--live", action="store_true", help="Use real configured providers. May incur charges."
    )
    modes.add_argument("--list", action="store_true")
    subset = parser.add_mutually_exclusive_group()
    subset.add_argument("--tasks", nargs="+", choices=[task.name for task in TASKS])
    subset.add_argument("--session", action="store_true", help="Only the session regression cases")
    subset.add_argument(
        "--browser-use",
        action="store_true",
        help="Public game in disposable online Chrome, requires --live",
    )
    parser.add_argument("--runs", type=int, choices=range(1, 21))
    args = parser.parse_args()
    if args.browser_use and not (args.live or args.list):
        parser.error("--browser-use requires explicit --live")
    raise SystemExit(asyncio.run(run(args)))
