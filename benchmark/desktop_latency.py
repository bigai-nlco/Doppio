"""Measure controller wall time and model calls on disposable, deterministic observations."""

import argparse
import asyncio
import json
import math
from collections import defaultdict
from pathlib import Path
from statistics import median

from benchmark.decision_replay import DIALOG, DialogFixture, replay
from benchmark.observation_replay import OBSERVATIONS, observe

SCENARIOS = (
    "stable",
    "opening",
    "redraw",
    "wizard",
    "superseded",
    "resolve",
    "planned_goal",
    "uncertain",
    "menu",
)
REQUESTS = ("decisions", "plans", "resolutions", "clarifications", "images")


class Menu(DialogFixture):
    def view(self):
        image, controls = super().view()
        if self.page == "review":
            controls.extend(
                dict(DIALOG, id=key * 16, label=label)
                for key, label in zip("1234", ("Back", "Cancel", "Help", "Options"), strict=True)
            )
        return image, controls


async def measure(name, decision_ms, reason_ms):
    if name in OBSERVATIONS:
        return await observe(name, decision_ms)
    case = {"superseded": "tool", "resolve": "range"}.get(name, "dialog")
    dialog = None
    if name == "wizard":
        dialog = DialogFixture("wizard", modal=False)
    elif name == "menu":
        dialog = Menu()
    transition = None if name == "stable" or dialog else name
    return await replay(case, decision_ms, reason_ms, dialog=dialog, transition=transition)


def summarize(rows):
    times = sorted(r["elapsed_ms"] for r in rows)
    return {
        "n": len(rows),
        "passed": sum(r["passed"] for r in rows),
        "warm": sum(r.get("warm", 0) for r in rows),
        "p50": median(times),
        "p95": times[math.ceil(len(times) * 0.95) - 1],
        **{k: sum(r[k] for r in rows) for k in REQUESTS},
    }


def compare(before, after, tolerance_ms):
    if before["n"] != after["n"] or before["passed"] != before["n"]:
        raise ValueError("Incomplete baseline")
    keys = ["p50"] + (["p95"] if after["n"] >= 100 else [])
    return [
        *[name for name in REQUESTS if after[name] > before[name]],
        *[key for key in keys if after[key] > before[key] + tolerance_ms],
    ]


async def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--runs", type=int, default=1, choices=range(1, 101), metavar="1..100")
    parser.add_argument("--decision-ms", type=int, default=40)
    parser.add_argument("--reason-ms", type=int, default=150)
    parser.add_argument("--baseline", type=Path)
    parser.add_argument("--tolerance-ms", type=float, default=5)
    selection = parser.add_mutually_exclusive_group()
    selection.add_argument("--scenario", action="append", choices=SCENARIOS + OBSERVATIONS)
    selection.add_argument(
        "--observations",
        action="store_true",
        help="Exercise waits, native capture timing and image normalization",
    )
    args = parser.parse_args()
    if not (
        0 <= args.decision_ms <= 1000
        and 0 <= args.reason_ms <= 5000
        and 0 <= args.tolerance_ms < math.inf
    ):
        parser.error("Invalid delay or tolerance")
    baseline = json.loads(args.baseline.read_text()) if args.baseline else None
    settings = {"decision_ms": args.decision_ms, "reason_ms": args.reason_ms}
    cases = args.scenario or (OBSERVATIONS if args.observations else SCENARIOS)
    if baseline is not None and (
        baseline["delays"] != settings or set(cases) != baseline["cases"].keys()
    ):
        parser.error("Match baseline delays and scenarios")
    samples = defaultdict(list)
    for _ in range(args.runs):
        for name in cases:
            samples[name].append(await measure(name, **settings))
    results = {name: summarize(rows) for name, rows in samples.items()}
    failed = {}
    for name, result in results.items():
        regressions = (
            compare(baseline["cases"][name], result, args.tolerance_ms) if baseline is not None else []
        )
        if result["passed"] != result["n"]:
            regressions.append("behavior")
        if regressions:
            failed[name] = regressions
    print(json.dumps({"delays": settings, "cases": results, "regressions": failed}, indent=2))
    if failed:
        raise SystemExit(1)


if __name__ == "__main__":
    asyncio.run(main())
