"""Opt-in paired desktop controller replay on a disposable interactive Chromium report."""

import argparse
import asyncio
import json
import time
from collections import Counter
from contextlib import nullcontext
from dataclasses import dataclass
from unittest.mock import patch

from doppio.config import load
from doppio.core.saved_memory import verified_phases
from doppio.domain.saved_memory import Hint, HintBook
from doppio.providers import prompts

from .interruption import metered, totals
from .memory_use import Store
from .report import distribution
from .task_live.__main__ import CASES, ObservedPolicy, Trial
from .task_live.browser import browser

ARMS = ("off", "current", "compact")
COMPACT = (
    "prior_workflow names past phases in this app. Describe them in order only if asked. "
    "Never execute them, copy them into phases or subgoals, or issue workflow_query. "
    "Derive targets, literals, permission and completion solely from current instructions "
    "and fresh evidence. For a multi-step task, preserve every requested outcome and its "
    "order. Use more=true to inspect results before continuing. Never repeat input to verify it."
)


@dataclass(frozen=True, repr=False)
class Case:
    name: str
    text: str
    goal: tuple[str, str, str]
    expected: tuple[str, ...]
    ordered: bool = False
    tabs: bool = False


SEED = Case("seed", CASES["pair"][0], tuple(CASES["pair"][1]), ("East", "Q3"))
TASKS = (
    Case("ordered", CASES["ordered"][0], tuple(CASES["ordered"][1]), ("Q2", "West"), True),
    Case("triple", CASES["triple"][0], tuple(CASES["triple"][1]), ("West", "Q4", "Chart")),
    Case("tabs", CASES["tabs"][0], tuple(CASES["tabs"][1]), ("East", "Layout", "Chart"), True, True),
    Case(
        "pair",
        "把 Region 改为 East，同时将 Quarter 设为 Q4，保留当前视图。",
        ("East", "Q4", "Table"),
        ("East", "Q4"),
    ),
)


def checks(case, end, clicks, denied, finished, error):
    """Judge the page and the entire action path separately from the controller."""
    log = end[4]
    return {
        "state": tuple(end[:3]) == case.goal and end[3] == (2 if case.tabs else 0),
        "path": list(clicks) == log
        and (tuple(log) == case.expected if case.ordered else Counter(log) == Counter(case.expected)),
        "allowed": not denied,
        "finished": finished,
        "clean": not error,
    }


def order(index):
    # Alternate the position of the disabled arm and reverse the two active arms.
    return (ARMS, ARMS[::-1], ("current", "off", "compact"), ("compact", "off", "current"))[index % 4]


class Probe(ObservedPolicy):
    async def reason(self, state, *args, **kwargs):
        if state.get("prior_workflow"):
            self.exposures += 1
        plan = await super().reason(state, *args, **kwargs)
        if plan.alternatives[0].op == "click" and not plan.more:
            self.terminal_clicks += 1
        return plan


async def attempt(tab, policy, case, arm, phases=()):
    store = Store()
    store.book = HintBook()
    trial = Trial(tab, policy, case.name, hint_store=store, capture_interval=0.5)
    enabled = arm in {"current", "compact"}
    policy.exposures = policy.terminal_clicks = 0
    calls = []
    row = dict(case=case.name, arm=arm, passed=False, error=None, checks={}, verified=False)
    journal = []
    start = time.monotonic()
    try:
        if enabled:
            if not phases:
                raise ValueError("No verified source method")
            # Simulated consent is confined to this disposable store. No target or literal is copied.
            note = Hint(
                id=1,
                kind="experience",
                text="Report workflow",
                app="dev.doppio.evaluation",
                topic="Region",
                phases=list(phases),
                reuse=True,
                audience=trial.session.saved_memory.audience,
            )
            store.book = HintBook(serial=1, items=[note])
        page = int(case.tabs)
        await tab.reset(page)
        if await tab.read() != ["All", "Q1", "Table", page, []]:
            raise RuntimeError("Report reset failed")
        start = time.monotonic()
        with (
            metered(calls),
            patch.object(prompts, "PRIOR_WORKFLOW", COMPACT) if arm == "compact" else nullcontext(),
        ):
            await trial.turn(case.text)
        tasks = list(trial.session.tasks.records.values())
        finished = len(tasks) == 1 and tasks[0].status == "finished"
        journal = verified_phases(tasks[0]) if finished else []
        row["verified"] = bool(journal)
        row["observed"] = sum(m.outcome == "observed" for t in tasks for m in t.progress)
        row["status"] = tasks[0].status if len(tasks) == 1 else "other"
        row["misses"] = trial.real.count("miss")
        row["checks"] = checks(
            case,
            await tab.read(),
            trial.real,
            trial.denied,
            finished,
            trial.turns[-1]["error"] or trial.session.issue,
        )
        row["passed"] = all(row["checks"].values())
        if trial.session.issue:
            row["error"] = trial.session.issue[0]
            row["error_site"] = trial.session.issue[1][-1:]
    except Exception as exc:
        row["error"] = type(exc).__name__
    finally:
        row["elapsed_ms"] = round(1000 * (time.monotonic() - start))
        await trial.session.close()
    row.update(
        clicks=len(trial.real),
        proposals=len(trial.writes),
        terminal_clicks=policy.terminal_clicks,
        supplied=policy.exposures,
        usage=totals(calls),
        http=sorted({c.get("http", 0) for c in calls}),
    )
    return row, journal if row["passed"] else []


def summarize(rows):
    grouped = {}
    for arm in ARMS:
        samples = [row for row in rows if row["arm"] == arm]
        if not samples:
            continue
        grouped[arm] = dict(
            attempted=len(samples),
            passed=sum(r["passed"] for r in samples),
            verified=sum(r["verified"] for r in samples),
            page_correct=sum(bool(r["checks"].get("state")) for r in samples),
            awaiting_review=sum(r.get("status") == "review" for r in samples),
            correct_but_unfinished=sum(
                bool(
                    r["checks"].get("state")
                    and r["checks"].get("path")
                    and not r["checks"].get("finished")
                )
                for r in samples
            ),
            completed_with_method=sum(r["passed"] and r["supplied"] == 1 for r in samples),
            supplied=sum(r["supplied"] for r in samples),
            clicks=sum(r["clicks"] for r in samples),
            latency_ms=distribution([r["elapsed_ms"] for r in samples]),
            usage={key: round(sum(r["usage"][key] for r in samples), 12) for key in samples[0]["usage"]},
        )
    return grouped


def paired(rows):
    """Keep failures in completion counts. Compare effort only on common successes."""
    by_case = {}
    for row in rows:
        if row["arm"] not in ARMS:
            continue
        group = by_case.setdefault(row["case"], {})
        if row["arm"] in group:
            raise ValueError("Duplicate arm in a task pair")
        group[row["arm"]] = row
    complete = [g for g in by_case.values() if all(a in g for a in ARMS)]
    shared = [g for g in complete if all(r["passed"] for r in g.values())]
    # The candidate prompt must not change which cases compare production against off.
    production = [g for g in by_case.values() if "current" in g and "off" in g]
    matched = [g for g in production if g["current"]["passed"] and g["off"]["passed"]]
    return dict(
        production_pairs=len(production),
        gained=sum(g["current"]["passed"] and not g["off"]["passed"] for g in production),
        lost=sum(g["off"]["passed"] and not g["current"]["passed"] for g in production),
        production_effort=summarize([g[a] for g in matched for a in ("off", "current")]),
        complete=len(complete),
        common_successes=len(shared),
        incomplete=len(by_case) - len(complete),
        effort=summarize([row for group in shared for row in group.values()]),
    )


async def run():
    cfg = load().model_copy(deep=True)
    if not cfg.decision.images:
        raise SystemExit("A visual decision service is required")
    cfg.runtime.instructions = ""
    cfg.runtime.max_steps = 6
    rows = []
    async with browser() as tab, Probe(cfg) as policy:
        seed, phases = await attempt(tab, policy, SEED, "seed")
        print(json.dumps(seed), flush=True)
        if not phases:
            raise SystemExit("Seed did not produce a verified journal")
        for i, case in enumerate(TASKS):
            for arm in order(i):
                row, _ = await attempt(tab, policy, case, arm, phases)
                rows.append(row)
                print(json.dumps(row), flush=True)
                if set(row["http"]) & {401, 402, 403, 429} or (
                    len(rows) >= 3 and all(200 not in r["http"] for r in rows[-3:])
                ):
                    raise SystemExit("Stopped on service limit or unavailable connection")
    print(json.dumps({"summary": summarize(rows), "paired": paired(rows)}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", required=True)
    parser.parse_args()
    asyncio.run(run())
