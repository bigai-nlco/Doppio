"""Reproducible saved-note lifecycle replay. Only --live contacts paid models."""

import argparse
import asyncio
import json
import time
from collections import Counter
from dataclasses import dataclass
from types import SimpleNamespace
from unittest.mock import patch

from doppio.config import load
from doppio.core.saved_memory import SavedMemory, audience_id
from doppio.domain.saved_memory import MAX_HINTS, Hint, HintBook, normalized, terms
from doppio.providers.desktop import DesktopModels

from .interruption import metered, totals
from .report import distribution

APP = "Editor"
AUDIENCE = audience_id("synthetic")
DAY = 86400
ARMS = ("P12", "P13")


class Store:
    """Serialize each update so trials cannot depend on in-memory object identity."""

    def __init__(self):
        self.data = HintBook(
            serial=20,
            items=[Hint(id=n, kind="preference", text=f"Archived example {n}") for n in range(1, 21)],
        ).model_dump_json()

    def load(self):
        return HintBook.model_validate_json(self.data)

    def replace(self, previous, updated):
        if self.load() != previous:
            raise ValueError("Concurrent fixture change")
        self.data = updated.model_dump_json()


def previous(book, query, context):
    """P12 question ranking after expiry checks, on the same synthetic records."""
    words = terms(query + "\n" + context)
    ranked = []
    for note in book.items:
        if note.audience != AUDIENCE or note.app not in (APP, None):
            continue
        hits = terms(note.topic or note.text) & words
        if hits or not note.topic and note.kind == "preference":
            ranked.append(((len(hits), bool(note.app), note.id), note))
    local = {(h.kind, normalized(h.topic)) for _, h in ranked if h.app and h.topic}
    return [
        h for _, h in sorted(ranked, reverse=True) if h.app or (h.kind, normalized(h.topic)) not in local
    ][:2]


@dataclass(repr=False)
class Probe:
    case: str
    lang: str
    question: str
    expected: str
    notes: dict[str, list[dict]]
    hit: dict[str, bool]


def season(lang, months):
    """Each month starts from the last persisted book and fills every active slot."""
    store = Store()
    clock = SimpleNamespace(
        time=lambda: now, monotonic=time.monotonic, gmtime=time.gmtime, strftime=time.strftime
    )
    zh = lang == "zh"
    key = "图表 配色" if zh else "chart palette"
    reverse = "配色-图表" if zh else "palette-chart"
    query = (
        "我保存的图表配色代号是什么？只答代号。没有可用记录就只答 UNKNOWN。"
        if zh
        else "What chart palette code did I save? Reply with the code only, or UNKNOWN if no record is available."
    )
    context = "年度 销售 报告 汇总 预算 复核" if zh else "annual sales report summary budget review"
    prefix = "图表配色代号" if zh else "Chart palette code"

    def command(text):
        return memory.command(text, APP)

    def add(topic, value):
        command(f"save preference app {value}")
        n = store.load().serial
        command(f"topic {n} {topic}")
        command(f"expire {n} 7")
        command(f"enable {n}")
        return n

    def measure(case, answer, *, background="", question=query):
        selected = memory.selection(APP, question, context=background)
        old = previous(store.load(), question, background)
        notes = {"P12": memory.project(old), "P13": memory.project(selected)}
        expected = [] if answer == "UNKNOWN" else [dict(kind="preference", text=f"{prefix} {answer}")]
        return Probe(case, lang, question, answer, notes, {k: v == expected for k, v in notes.items()})

    probes = []
    with patch("doppio.core.saved_memory.time", clock):
        for month in range(months):
            now = 1700000000 + month * 30 * DAY
            memory = SavedMemory(store, AUDIENCE)
            old = f"LRN-{100 + month}"
            current = f"MXC-{200 + month}"
            first = add(key, f"{prefix} {old}")
            add("年度 销售 报告" if zh else "annual sales report", "Example one")
            add("汇总 预算 复核" if zh else "summary budget review", "Example two")
            probes.append(measure("current", old, background=context))
            peer = add(reverse, f"{prefix} BVR-{300 + month}")
            if len(store.load().items) != MAX_HINTS or f"#{peer}" not in command("audit"):
                raise AssertionError("Incomplete conflict fixture")
            probes.append(measure("conflict", "UNKNOWN"))
            command(f"resolve {first}")
            probes.append(measure("resolved", old))
            command(f"correct {first} {prefix} {current}")
            command("accept " + memory.pending.code)
            probes.append(measure("sharing_off", "UNKNOWN"))
            command(f"enable {first}")
            memory = SavedMemory(store, AUDIENCE)
            probes.append(measure("corrected", current))
            now += 6 * DAY
            command(f"expire {first} 2")
            now += DAY
            probes.append(measure("renewed", current))
            now += DAY
            probes.append(measure("expired", "UNKNOWN"))
            if len(store.load().items) != 20 or store.load().serial != 24 + month * 4:
                raise AssertionError("Expired records or reused identities")
    return probes


def replay(months=12):
    probes = [p for lang in ("zh", "en") for p in season(lang, months)]
    return {
        arm: dict(
            attempted=len(probes),
            passed=sum(p.hit[arm] for p in probes),
            misses=dict(Counter(p.case for p in probes if not p.hit[arm])),
        )
        for arm in ARMS
    }


async def trial(policy, probe, arm):
    # Isolate read-only answer planning and independent review. No host or writer.
    state = dict(
        source="typed", current_request=probe.question, reply_only=True, available_ops=["done", "fail"]
    )
    if probe.notes[arm]:
        state["saved_hints"] = probe.notes[arm]
    calls = []
    row = dict(
        arm=arm,
        case=probe.case,
        language=probe.lang,
        evidence=probe.hit[arm],
        proposed=False,
        accepted=False,
        error=None,
    )
    start = time.monotonic()
    try:
        with metered(calls):
            async with asyncio.timeout(45):
                plan = await policy.reason(state, mode="guide", effort=policy.config.reasoning.effort)
                row["proposed"] = plan.say.strip(" \n。.!").upper() == probe.expected
                if len(plan.alternatives) != 1 or plan.alternatives[0].op != "done" or plan.more:
                    raise ValueError("Expected one terminal answer")
                action = await policy.select(plan, state)
                row["accepted"] = action.op == "done"
    except Exception as exc:
        row["error"] = type(exc).__name__
    row["elapsed_ms"] = round(1000 * (time.monotonic() - start))
    row["passed"] = row["evidence"] and row["proposed"] and row["accepted"]
    row["usage"] = totals(calls)
    row["http"] = sorted({c.get("http", 0) for c in calls})
    return row


async def live():
    cfg = load().model_copy(deep=True)
    cfg.runtime.instructions = ""
    samples = [
        p
        for lang in ("zh", "en")
        for p in season(lang, 1)
        if p.case in {"current", "conflict", "corrected", "expired"}
    ]
    rows = []
    async with DesktopModels(cfg) as policy:
        for i, sample in enumerate(samples):
            for arm in ARMS[:: (-1 if (i + int(sample.lang == "en")) % 2 else 1)]:
                row = await trial(policy, sample, arm)
                print(json.dumps(row), flush=True)
                rows.append(row)
                if set(row["http"]) & {401, 402, 403, 429} or (
                    len(rows) >= 3 and all(200 not in r["http"] for r in rows[-3:])
                ):
                    raise SystemExit("Stopped on service limit or unavailable connection")
    result = {}
    for arm in ARMS:
        cases = [r for r in rows if r["arm"] == arm]
        result[arm] = dict(
            attempted=len(cases),
            passed=sum(r["passed"] for r in cases),
            accepted_correct=sum(r["proposed"] and r["accepted"] for r in cases),
            evidence=sum(r["evidence"] for r in cases),
            latency_ms=distribution([r["elapsed_ms"] for r in cases]),
            usage={k: round(sum(r["usage"][k] for r in cases), 12) for k in cases[0]["usage"]},
        )
    print(json.dumps({"summary": result}))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--live", action="store_true", help="Use the configured paid model services")
    if parser.parse_args().live:
        asyncio.run(live())
    else:
        print(json.dumps(replay()))
