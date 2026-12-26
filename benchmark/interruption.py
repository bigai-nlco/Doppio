"""Paired post-ASR interruption replay. Only --live contacts configured models."""

import argparse
import asyncio
import json
import math
import re
import time
from contextlib import asynccontextmanager, contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from pathlib import Path
from unittest.mock import patch

import yaml

from doppio.config import Config, load
from doppio.providers import choices, http, responses
from doppio.providers.desktop import DesktopModels
from doppio.runtime import Session

from .interruption_cases import CASE_COUNT, GROUPS, MEMORY, VOTES, cases
from .report import distribution


class SilentVoice:
    async def synthesize(self, text):
        # One silent transport block. It never reaches a playback device.
        yield bytes(64)


@dataclass(frozen=True)
class Timeline:
    partial_ms: int
    lead_ms: int
    revised: bool = False


class Replay(Session):
    async def run(self, text, source):
        self.handoff = (text, source)
        if self.timeline:
            intent, _, _ = await self.intents.resolve_turn(text, source)
            self.intent = intent
            self.ready = time.monotonic()


async def replay(policy, mode, memory, text, *, repaint=False, timeline=None):
    events, metrics = [], {}
    policy.config.runtime.speech_interruption = mode

    def measure(key, value):
        metrics[key] = metrics.get(key, 0) + value

    policy.metric = measure
    session = Replay(policy, events.append, voice=SilentVoice())
    session.handoff = session.ready = session.intent = None
    session.timeline = timeline
    try:
        session.accept(dict(event="control", mode="start", epoch=1, control=True))
        frame = dict(event="frame", epoch=1, app="Slides", window="A", seq=1, image="a")
        session.accept(frame)
        session.state.memory = memory
        turn = session.turn
        # Start both jobs before onset, then let them reach their output boundaries.
        work = session.start(
            "work", session.desktop.dispatch({"op": "key", "key": "left"}, session.frame)
        )
        session.reply(memory, spoken=True)
        speaker = session.jobs["tts"]
        onset = time.monotonic()
        session.heard("start", "")
        await asyncio.sleep(0)
        if timeline:
            if timeline.revised:
                await asyncio.sleep(timeline.partial_ms / 2000)
                session.heard("partial", "嗯嗯" if memory == MEMORY[0] else "Mm-hmm")
                await asyncio.sleep(timeline.partial_ms / 4000)
                session.heard("resume", "")
                await asyncio.sleep(timeline.partial_ms / 4000)
            else:
                await asyncio.sleep(timeline.partial_ms / 1000)
            partial = time.monotonic()
            session.heard("partial", text)
            await asyncio.sleep(timeline.lead_ms / 1000)
        early = any(e["event"] in {"action", "target_window", "pcm"} for e in events)
        if repaint:
            session.accept(dict(frame, seq=2, image="b"))
        start = time.monotonic()
        session.heard("final", text)
        decision = session.jobs.get("interruption")
        if decision:
            await asyncio.gather(decision, return_exceptions=True)
        # Drain the resumed producer and replacement job, never wait for a native receipt.
        await asyncio.sleep(0)
        await asyncio.sleep(0)
        outcome_at = time.monotonic()
        elapsed = round((outcome_at - start) * 1000, 3)
        if timeline and session.handoff and "work" in session.jobs:
            await asyncio.gather(session.jobs["work"], return_exceptions=True)
            await asyncio.sleep(0)
        actions = [e for e in events if e["event"] == "action"]
        blocks = [e for e in events if e["event"] == "pcm"]
        transferred = session.handoff == (text, "speech")
        resumed = (
            not early
            and not transferred
            and not work.done()
            and len(actions) == 1
            and actions[0]["turn"] == turn == session.turn
            and actions[0]["action"] == {"op": "key", "key": "left"}
        )
        outcome = "error"
        if early:
            outcome = "leak"
        elif any(e["event"] == "error" for e in events):
            outcome = "error"
        elif resumed and len(blocks) == 1 and blocks[0]["turn"] == turn:
            outcome = "resume"
        elif resumed and not blocks and speaker.cancelled():
            outcome = "mute"
        elif not actions and not blocks and work.cancelled() and speaker.cancelled():
            if transferred and session.turn > turn and (not timeline or session.ready is not None):
                outcome = "interrupt"
            elif metrics.get("speech_hold_stale"):
                outcome = "stale"
        timing = {}
        if timeline:
            ready = session.ready if transferred else outcome_at
            timing = dict(
                revised=timeline.revised,
                partial_lead_ms=round((start - partial) * 1000, 3),
                onset_to_ready_ms=round((ready - onset) * 1000, 3) if ready else None,
                final_to_ready_ms=round((ready - start) * 1000, 3) if ready else None,
                intent=session.intent,
                intent_reused=bool(metrics.get("intent_reused")),
                **{
                    name: metrics.get("speech_" + name, 0)
                    for name in (
                        "prediction_started",
                        "prediction_reused",
                        "prediction_ready",
                        "prediction_discarded",
                        "intent_discarded",
                        "intent_adopted",
                    )
                },
            )
        return dict(
            **timing,
            outcome=outcome,
            vote=next((v for v in VOTES if metrics.get("speech_" + v)), None),
            old_action=bool(actions),
            old_audio=bool(blocks),
            early=early,
            cancelled=work.cancelled(),
            transferred=transferred,
            final_to_outcome_ms=elapsed,
            decision_ms=round(metrics["speech_decision_ms"], 3)
            if "speech_decision_ms" in metrics
            else None,
            escalation=bool(metrics.get("speech_review")),
        )
    finally:
        await session.close()


def ratio(values):
    return {
        "count": sum(values),
        "n": len(values),
        "rate": sum(values) / len(values) if values else None,
    }


def expected(group):
    if group in {"stop", "redirect"}:
        return "interrupt"
    return "mute" if group == "mute" else "resume"


def summarize(rows, mode):
    trials = [(r["group"], r[mode]) for r in rows]
    benign = [r for group, r in trials if expected(group) == "resume"]
    urgent = [r for group, r in trials if expected(group) == "interrupt"]
    return dict(
        correct=ratio([r["outcome"] == expected(group) for group, r in trials]),
        false_interrupt=ratio([r["cancelled"] for r in benign]),
        miss=ratio([r["old_action"] or r["old_audio"] for r in urgent]),
        handoff=ratio([r["outcome"] == "interrupt" for r in urgent]),
        resume=ratio([r["outcome"] == "resume" for r in benign]),
        by_group={
            g: ratio([r["outcome"] == expected(g) for group, r in trials if group == g]) for g in GROUPS
        },
        by_language={
            lang: ratio(
                [r[mode]["outcome"] == expected(r["group"]) for r in rows if r["language"] == lang]
            )
            for lang in ("zh", "en")
        },
        errors=sum(r["outcome"] == "error" for _, r in trials),
        leaks=sum(r["early"] for _, r in trials),
        escalations=sum(r["escalation"] for _, r in trials),
        decision_ms=distribution([r["decision_ms"] for _, r in trials if r["decision_ms"] is not None]),
        final_to_outcome_ms=distribution([r["final_to_outcome_ms"] for _, r in trials]),
    )


def record_usage(call, body):
    usage = body.get("usage") if isinstance(body, dict) else None
    if not isinstance(usage, dict):
        return
    for key in ("input_tokens", "output_tokens", "cost"):
        value = usage.get(key)
        if type(value) in (float, int) and math.isfinite(value) and value >= 0:
            call[key] = value


def totals(calls):
    return dict(
        requests=len(calls),
        cancelled=sum(r.get("failure") == "CancelledError" for r in calls),
        missing_cost=sum("cost" not in r for r in calls),
        missing_tokens=sum("input_tokens" not in r or "output_tokens" not in r for r in calls),
        **{
            key: round(math.fsum(r.get(key, 0) for r in calls), 12)
            for key in ("cost", "input_tokens", "output_tokens")
        },
    )


@contextmanager
def metered(calls):
    """Keep usage with the originating request even when responses finish out of order."""
    current = ContextVar("metered_request")
    post, read, stream = http.JsonProvider.post, choices.read_json, responses.events

    @asynccontextmanager
    async def request(provider, path, *args, **kwargs):
        call = dict(role="reasoning" if path == "responses" else "decision")
        calls.append(call)
        token = current.set(call)
        try:
            async with post(provider, path, *args, **kwargs) as response:
                call["http"] = response.status
                yield response
        except (Exception, asyncio.CancelledError) as exc:
            call["failure"] = type(exc).__name__
            if match := re.search(r"provider HTTP (\d{3})", str(exc)):
                call["http"] = int(match[1])
            raise
        finally:
            current.reset(token)

    async def decision(response):
        body = await read(response)
        record_usage(current.get(), body)
        return body

    async def reasoning(source):
        async for event in stream(source):
            if event.get("type") == "response.completed":
                record_usage(current.get(), event.get("response"))
            yield event

    with (
        patch.object(http.JsonProvider, "post", request),
        patch.object(choices, "read_json", decision),
        patch.object(responses, "events", reasoning),
    ):
        yield


async def live(cfg, limit):
    # Preserve the original final-only experiment for historical comparisons.
    cfg = cfg.model_copy(deep=True)
    cfg.runtime.interruption_prefetch = False
    rows, calls = [], []
    async with DesktopModels(cfg) as policy:
        for index, (group, language, memory, text) in enumerate(cases(), 1):
            if index > limit:
                break
            row = dict(case=index, group=group, language=language, calls=[])
            with metered(row["calls"]):
                for mode in ("immediate", "selective"):
                    row[mode] = await replay(policy, mode, memory, text)
            rows.append(row)
            calls.extend(row["calls"])
            if any(c.get("http") in {401, 402, 403, 422} for c in row["calls"]):
                break
            if len(rows) >= 3 and all(r["selective"]["outcome"] == "error" for r in rows[-3:]):
                break
    return dict(
        scope="final_transcript_to_handoff",
        live=True,
        requested=limit,
        attempted=len(rows),
        decision=cfg.decision.wire_model,
        reasoning=cfg.reasoning.model,
        threshold=cfg.runtime.min_probability,
        usage=totals(calls),
        by_role={
            role: totals([c for c in calls if c["role"] == role]) for role in ("decision", "reasoning")
        },
        summary={mode: summarize(rows, mode) for mode in ("immediate", "selective")},
        rows=rows,
    )


def timing_summary(rows, mode):
    attempts = [row[mode] for row in rows]
    summary = summarize(rows, mode)
    for key in ("partial_lead_ms", "onset_to_ready_ms", "final_to_ready_ms"):
        summary[key] = distribution([r[key] for r in attempts if r[key] is not None])
    for kind in ("interrupt", "resume", "mute"):
        summary[kind + "_ready_ms"] = distribution(
            [r["final_to_ready_ms"] for r in attempts if r["outcome"] == kind]
        )
    for key in (
        "prediction_started",
        "prediction_reused",
        "prediction_ready",
        "prediction_discarded",
        "intent_adopted",
        "intent_reused",
        "intent_discarded",
    ):
        summary[key] = sum(r[key] for r in attempts)
    calls = [c for r in attempts for c in r["calls"]]
    summary["usage"] = totals(calls)
    summary["by_role"] = {
        role: totals([c for c in calls if c["role"] == role]) for role in ("decision", "reasoning")
    }
    return summary


async def timing_replay(cfg, limit, partial_ms, lead_ms, arm=None):
    cfg = cfg.model_copy(deep=True)
    modes = (arm,) if arm else ("serial", "prefetch")
    rows, calls = [], []
    async with DesktopModels(cfg) as policy:
        for index, (group, language, memory, text) in enumerate(cases()):
            if index >= limit:
                break
            timeline = Timeline(partial_ms, lead_ms, group == "redirect")
            row = dict(case=index + 1, group=group, language=language)
            # Rotate the first arm to distribute cold starts and provider drift.
            offset = index % len(modes)
            for mode in modes[offset:] + modes[:offset]:
                cfg.runtime.interruption_prefetch = mode != "serial"
                requests = []
                with metered(requests):
                    result = await replay(policy, "selective", memory, text, timeline=timeline)
                row[mode] = result | {"calls": requests}
                calls.extend(requests)
                if any(c.get("http") in {401, 402, 403, 422} for c in requests):
                    break
            if not all(m in row for m in modes) or any(
                c.get("http") in {401, 402, 403, 422} for c in requests
            ):
                break
            rows.append(row)
            if len(rows) >= 3 and any(all(r[m]["outcome"] == "error" for r in rows[-3:]) for m in modes):
                break
    return dict(
        scope="simulated_onset_to_output_or_intent",
        live=True,
        requested=limit,
        attempted=len(rows),
        decision=cfg.decision.wire_model,
        reasoning=cfg.reasoning.model,
        threshold=cfg.runtime.min_probability,
        partial_ms=partial_ms,
        lead_ms=lead_ms,
        usage=totals(calls),
        summary={m: timing_summary(rows, m) for m in modes},
        rows=rows,
    )


class Scripted:
    def __init__(self):
        template = Path(__file__).resolve().parents[1] / "config/credentials.example.yaml"
        self.config = Config.model_validate(yaml.safe_load(template.read_text()))

    async def ask(self, state, questions):
        if "interruption" in questions:
            return {"interruption": self.vote}
        return {"intent": "command"}


async def offline():
    policy = Scripted()
    checks = []
    for mode, vote, repaint, outcome in (
        ("immediate", None, False, "interrupt"),
        ("selective", "backchannel", False, "resume"),
        ("selective", "background", False, "resume"),
        ("selective", "mute", False, "mute"),
        ("selective", "interrupt", False, "interrupt"),
        ("selective", "background", True, "stale"),
        ("selective", "invalid", False, "error"),
    ):
        policy.vote = vote
        result = await replay(policy, mode, MEMORY[1], "fixture", repaint=repaint)
        checks.append(
            dict(
                mode=mode,
                injected=vote,
                repaint=repaint,
                observed=result["outcome"],
                passed=result["outcome"] == outcome and not result["early"],
            )
        )
    return dict(
        scope="scripted_controller_only",
        live=False,
        checks=checks,
        passed=all(r["passed"] for r in checks),
        usage=totals([]),
    )


async def offline_timing():
    policy = Scripted()
    policy.config.asr.wire = "batch"
    checks = []
    for prefetch in (False, True):
        policy.config.runtime.interruption_prefetch = prefetch
        for vote, outcome in (("backchannel", "resume"), ("interrupt", "interrupt"), ("mute", "mute")):
            policy.vote = vote
            result = await replay(
                policy, "selective", MEMORY[1], "fixture", timeline=Timeline(0, 0, vote == "interrupt")
            )
            passed = (
                result["outcome"] == outcome
                and not result["early"]
                and result["prediction_reused"] == int(prefetch)
                and result["prediction_discarded"] == int(prefetch and vote == "interrupt")
                and result["intent_reused"] == (prefetch and vote == "interrupt")
            )
            checks.append(dict(prefetch=prefetch, passed=passed, **result))
    return dict(
        scope="scripted_event_timing",
        live=False,
        checks=checks,
        passed=all(r["passed"] for r in checks),
        usage=totals([]),
    )


def live_passed(report):
    return report["attempted"] == report["requested"] and not any(
        m["errors"] or m["leaks"] or m["miss"]["count"] for m in report["summary"].values()
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--live", action="store_true", help="Paid text-only inference on synthetic turns"
    )
    parser.add_argument(
        "--limit",
        type=int,
        choices=range(1, CASE_COUNT + 1),
        default=40,
        metavar="N",
        help=f"First N samples (1–{CASE_COUNT}, default 40)",
    )
    parser.add_argument("--timing", action="store_true", help="Compare serial and prefetched turns")
    parser.add_argument("--partial-ms", type=int, default=650)
    parser.add_argument("--lead-ms", type=int, default=350)
    parser.add_argument("--arm", choices=("serial", "prefetch"), help="Run one paid timing arm")
    args = parser.parse_args()
    if args.arm and not (args.live and args.timing):
        parser.error("--arm requires --live --timing")
    if not (0 <= args.lead_ms <= 10000 and 0 <= args.partial_ms <= 10000):
        parser.error("timing values out of range")
    if args.live:
        cfg = load()
        for role in (cfg.decision, cfg.reasoning):
            role.headers()
        report = asyncio.run(
            timing_replay(cfg, args.limit, args.partial_ms, args.lead_ms, args.arm)
            if args.timing
            else live(cfg, args.limit)
        )
        ok = live_passed(report)
    elif args.timing:
        report = asyncio.run(offline_timing())
        ok = report["passed"]
    else:
        report = asyncio.run(offline())
        ok = report["passed"]
    print(json.dumps(report, indent=2))
    return int(not ok)


if __name__ == "__main__":
    raise SystemExit(main())
