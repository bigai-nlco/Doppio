"""Opt-in speech detour and return on an isolated live Chromium report."""

import argparse
import asyncio
import json

from doppio.config import load

from .__main__ import ObservedPolicy, Trial
from .browser import browser

SCENARIOS = {
    "en": (
        "Change the report Region to East. Keep the quarter unchanged.",
        "Put the region task aside for a moment. First change the report quarter to Q3.",
        "Resume the original region task now.",
    ),
    "zh": (
        "将报表地区改为东部 East，季度保持不变。",
        "先放下改地区的任务，先帮我把报表季度改成第三季度。",
        "现在继续刚才那个设置地区的任务。",
    ),
}


async def exercise(tab, policy, language):
    goal, detour, resume = SCENARIOS[language]
    trial = Trial(tab, policy, "voice_detour")
    session = trial.session
    try:
        await tab.reset(0)
        await trial.capture()
        # Start with a real task record, but no previous application effect.
        parent = session.tasks.begin(goal, session.frame)
        work = session.start("work", asyncio.Event().wait())
        narration = session.start("tts", asyncio.Event().wait())
        await asyncio.sleep(0)
        await trial.turn(detour, speech=True)
        tasks = list(session.tasks.records.values())
        first = dict(
            interrupted=work.cancelled() and narration.cancelled(),
            linked=len(tasks) == 2 and tasks[1].parent == parent.id and tasks[1].status == "finished",
            offered=session.tasks.offered == parent.id and parent.status == "paused",
            applied=(await tab.read())[:3] == ["All", "Q3", "Table"] and trial.real == ["Q3"],
            clean=not trial.denied and not trial.turns[-1]["error"],
        )
        # A failed insertion never grants a replacement instruction.
        if not all(first.values()):
            return dict(
                insert=first,
                resume=None,
                passed=False,
                issues=[t["issue"] for t in trial.turns],
                states=[t.status for t in tasks],
                clicks=len(trial.real),
            )
        await trial.turn(resume, speech=True)
        second = dict(
            same_parent=parent.resumed
            and parent.status == "finished"
            and len(session.tasks.records) == 2,
            applied=(await tab.read())[:3] == ["East", "Q3", "Table"] and trial.real == ["Q3", "East"],
            clean=not trial.denied and not trial.turns[-1]["error"],
        )
        return dict(
            insert=first,
            resume=second,
            passed=all(second.values()),
            issues=[t["issue"] for t in trial.turns],
        )
    finally:
        await session.close()


async def run(language="en"):
    cfg = load()
    if not cfg.decision.images:
        raise RuntimeError("Visual decisions required")
    cfg.runtime.instructions = ""
    cfg.runtime.max_steps = 6
    async with browser() as tab, ObservedPolicy(cfg) as policy:
        return await exercise(tab, policy, language)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live",
        action="store_true",
        required=True,
        help="Use paid speech and visual providers with synthetic data",
    )
    parser.add_argument("--language", choices=SCENARIOS, default="en")
    args = parser.parse_args()
    try:
        result = asyncio.run(run(args.language))
    except Exception as exc:
        result = dict(passed=False, error=type(exc).__name__)
    print(json.dumps(dict(language=args.language, **result)))
    raise SystemExit(int(not result["passed"]))
