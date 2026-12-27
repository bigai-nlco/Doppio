"""Validate bilingual annotations offline, or grade real post-ASR intent decisions with --live."""

import argparse
import asyncio
import json
import time
from collections import Counter
from contextlib import nullcontext

import aiohttp

from doppio.config import load
from doppio.domain.decisions import Rejected
from doppio.domain.intents import Interpretation, Turn
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session
from doppio.services.tasks import Request
from doppio.services.tasks.batch import Admission

from . import intent_holdout
from .intent_cases import Case, cases
from .interruption import Scripted, SilentVoice, metered, ratio, totals
from .report import distribution

GOALS = {
    "zh": ("撰写周报", "检查三月发票", "检查五月发票", "核对预算"),
    "en": ("Write the weekly report", "Check March invoice", "Check May invoice", "Review the budget"),
}


def context(session, case):
    session.accept(dict(event="control", mode="start", epoch=1, control=True))
    session.accept(dict(event="frame", epoch=1, app="Editor", window="A", image="synthetic", seq=1))
    session.scheduler.cancel("observe")
    count = {"one": 1, "empty": 0}.get(case.scene, 4)
    for goal in GOALS[case.language][:count]:
        item = session.tasks.create(goal, session.frame)
        item.status = "paused"
        if count == 1:
            session.tasks.interrupted = item
    if case.scene == "listed":
        session.turns.remember(listed=True)
    if case.scene in {"recent", "recent_alt"}:
        session.turns.remember(target=2 if case.scene == "recent" else 4)


def annotation(case: Case):
    zh = case.language == "zh"
    fields = {
        "reply": dict(kind="reply"),
        "screen": dict(kind="ask_screen", scope="visible"),
        "now": dict(kind="create_task", schedule="now"),
        "queue": dict(kind="create_task", schedule="queue"),
        "dependent": dict(kind="create_task", schedule="queue", after_previous=True),
        "list": dict(kind="query_tasks", view="list"),
        "stop": dict(kind="stop_session"),
        "quiet": dict(kind="set_mode", mode="mute_turn"),
        "silent": dict(kind="set_mode", mode="mute"),
        "first": dict(kind="cancel_task", reference="listed", mention="第一" if zh else "first"),
        "second": dict(kind="cancel_task", reference="listed", mention="第二" if zh else "second"),
        "number": dict(kind="cancel_task", reference="number", mention="#1"),
        "third": dict(kind="cancel_task", reference="listed", mention="第三" if zh else "third"),
        "number_three": dict(kind="cancel_task", reference="number", mention="#3"),
        "last_lookup": dict(kind="cancel_task", reference="recent"),
        "recent": dict(kind="cancel_task", reference="recent"),
        "unknown": dict(kind="cancel_task", reference="unknown"),
        "revise": dict(kind="revise_task", reference="focus"),
        "constraint": dict(kind="update_constraint", reference="focus"),
        "resume": dict(kind="resume_task", reference="focus"),
        "pause": dict(kind="pause_task", reference="focus"),
    }
    return json.dumps(
        dict(
            intents=[
                dict(text=text, **fields[label])
                for label, text in zip(case.labels, case.clauses, strict=True)
            ]
        )
    )


def correct(case, turn):
    if not turn:
        return False
    if case.labels == ("unknown",):
        return turn.resolution == "needs_clarification"
    if turn.resolution != "resolved" or len(turn.intents) != len(case.labels):
        return False
    for label, text, bound in zip(case.labels, case.clauses, turn.intents, strict=True):
        op = bound.intent
        if (
            op.text.strip() != text.strip()
            or bound.dependency is not None
            or op.after_watch
            or op.ask_first
        ):
            return False
        if op.after_previous != (label == "dependent"):
            return False
        expected = {
            "reply": ("reply", None),
            "screen": ("ask_screen", None),
            "now": ("create_task", None),
            "queue": ("create_task", None),
            "dependent": ("create_task", None),
            "list": ("query_tasks", None),
            "stop": ("stop_session", None),
            "quiet": ("set_mode", None),
            "silent": ("set_mode", None),
            "first": ("cancel_task", 4),
            "second": ("cancel_task", 3),
            "number": ("cancel_task", 1),
            "recent": ("cancel_task", 2),
            "third": ("cancel_task", 2),
            "number_three": ("cancel_task", 3),
            "last_lookup": ("cancel_task", 4),
            "revise": ("revise_task", 1),
            "constraint": ("update_constraint", 1),
            "resume": ("resume_task", 1),
            "pause": ("pause_task", 1),
        }[label]
        if (op.kind, bound.target) != expected:
            return False
        if op.schedule != {"now": "now", "queue": "queue", "dependent": "queue"}.get(label):
            return False
        if op.mode != {"quiet": "mute_turn", "silent": "mute"}.get(label):
            return False
        if op.scope == "document" or (label == "list" and op.view != "list"):
            return False
    return True


async def trial(policy, case, live):
    metrics = Counter()
    policy.metric = lambda k, v: metrics.update({k: v})
    session = Session(policy, lambda event: None, voice=SilentVoice())
    calls = []
    row = dict(group=case.group, language=case.language, error=False, passed=False)
    start = time.monotonic()
    try:
        context(session, case)
        stamp = session.turns.capture()

        async def resolve():
            route, _, _ = await session.intents.resolve_turn(case.text, "speech")
            row["route"] = route
            return await session.turns.resolve(Request(case.text, "speech"), route, stamp)

        start = time.monotonic()
        if live:
            with metered(calls):
                turn = await session.start("work", resolve())
        else:
            turn = Turn.bind(Interpretation.parse(annotation(case), case.text), stamp)
        if turn and turn.resolution == "resolved":
            # Preflight against a copy only. Never plan, speak, resume or dispatch.
            Admission(
                session.tasks, session.state, session.frame, False, True, grouped=len(turn.intents) > 1
            ).check(turn)
        row["passed"] = correct(case, turn)
    except (Rejected, TimeoutError, aiohttp.ClientError, ValueError, KeyError, TypeError):
        row["error"] = True
    finally:
        if live:
            row.update(
                ms=round((time.monotonic() - start) * 1000, 2),
                calls=calls,
                escalated=bool(metrics["reasoning_escalation"]),
                direct_parse=bool(metrics["intent_direct_parse"]),
                stricter_review=bool(metrics["intent_threshold_review"]),
                reasoned=any(c["role"] == "reasoning" for c in calls),
            )
        await session.close()
    return row


def summary(rows, live):
    result = dict(
        attempted=len(rows), passed=sum(r["passed"] for r in rows), errors=sum(r["error"] for r in rows)
    )
    if live:
        result.update(
            misclassification=ratio([not r["passed"] and not r["error"] for r in rows]),
            failed=ratio([not r["passed"] for r in rows]),
            escalation=ratio([r["escalated"] for r in rows]),
            direct_parse=ratio([r["direct_parse"] for r in rows]),
            stricter_review=ratio([r["stricter_review"] for r in rows]),
            reasoning_used=ratio([r["reasoned"] for r in rows]),
            timing_ms=distribution([r["ms"] for r in rows]),
        )
    return result


async def run(live=False, limit=None, *, holdout=False):
    # Interleave groups and languages so limited probes do not only see greetings.
    seen = Counter()

    def rank(case):
        index = seen[case.group]
        seen[case.group] += 1
        return index // 2

    suite = sorted(intent_holdout.cases() if holdout else cases(), key=rank)
    if limit is not None and not 1 <= limit <= len(suite):
        raise ValueError("Limit must fit the intent corpus")
    suite = suite[:limit]
    cfg = load() if live else Scripted().config
    if live:
        for endpoint in (cfg.decision, cfg.reasoning):
            endpoint.headers()
    rows = []
    async with DesktopModels(cfg) if live else nullcontext(DesktopModels(cfg)) as policy:
        for index, case in enumerate(suite, 1):
            row = await trial(policy, case, live)
            rows.append(dict(case=index, **row))
            if live and (
                any(c.get("http") in {401, 402, 403, 422, 429} for c in row["calls"])
                or (
                    len(rows) >= 3
                    and all(
                        r["error"] and (not r["calls"] or any("failure" in c for c in r["calls"]))
                        for r in rows[-3:]
                    )
                )
            ):
                break

    def grouped(key):
        return {
            value: summary([r for r in rows if r[key] == value], live)
            for value in sorted({r[key] for r in rows})
        }

    return dict(
        scope="post_asr_intent" if live else "annotation_and_admission_checks",
        live=live,
        corpus="holdout" if holdout else "development",
        requested=len(suite),
        complete=len(rows) == len(suite),
        decision=cfg.decision.wire_model if live else None,
        reasoning=cfg.reasoning.model if live else None,
        thresholds=dict(base=cfg.runtime.min_probability, **cfg.runtime.intent_thresholds),
        total=summary(rows, live),
        by_group=grouped("group"),
        by_language=grouped("language"),
        usage=totals([c for r in rows for c in r.get("calls", [])]),
        rows=rows,
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Paid requests to configured text providers")
    parser.add_argument("--limit", type=int)
    parser.add_argument("--holdout", action="store_true", help="Use the independent bilingual suite")
    args = parser.parse_args()
    report = asyncio.run(run(args.live, args.limit, holdout=args.holdout))
    print(json.dumps(report, indent=2))
    raise SystemExit(int(not report["complete"] or report["total"]["passed"] != report["requested"]))
