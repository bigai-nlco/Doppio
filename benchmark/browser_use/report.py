"""Summarize sanitized Chrome test rows. Do not infer missing clicks from a pass flag."""

import argparse
import json
import math
from collections import Counter
from pathlib import Path


def read(files):
    for path in files:
        for line in path.read_text().splitlines():
            if line.startswith("{"):
                yield json.loads(line)


def latency(numbers):
    values = sorted(numbers)
    out = {"n": len(values)}
    if values:
        for percentile in (50, 95):
            out[f"p{percentile}_ms"] = round(values[math.ceil(percentile * len(values) / 100) - 1], 2)
    return out


def leaves(row):
    if "steps" not in row:
        yield row
    for child in row.get("steps", []):
        yield from leaves(child)


def skipped(row):
    return row.get("skipped", 0) + sum(skipped(step) for step in row.get("steps", ()))


def summarize(rows):
    steps = [s for task in rows for s in leaves(task)]
    roles = Counter()
    call_stages = Counter()
    calls = Counter()
    for step in steps:
        roles.update(step.get("models", {}).get("counts", {}))
        for call in step.get("calls", []):
            calls[call["status"]] += 1
            call_stages[call["stage"]] += 1
    # A target oracle is required. Exclude setup, board acquisition, native
    # gestures, and download fixtures that report a different type of evidence.
    audited = [s for s in steps if "wrong_clicks" in s]
    hits = sum(s["clicks"] for s in audited)
    wrong = sum(s["wrong_clicks"] for s in audited)
    for task in rows:
        if task.get("group") in {"page", "nested"} and task["steps"]:
            state = task["steps"][-1].get("observed", {})
            hits += state.get("trustedClicks", 0)
            wrong += state.get("wrongClicks", 0)
    streams = [s["stream"] for s in steps if "stream" in s]
    signals = Counter()
    deltas = {}
    observed = []
    for step in steps:
        execution = step.get("execution", {})
        signals.update(execution.get("counts", {}))
        for call in step.get("calls", ()):
            if "first_delta_ms" in call:
                deltas.setdefault(call["stage"], []).append(call["first_delta_ms"])
        for item in execution.get("steps", ()):
            if item.get("operation") == "move" and "observed_ms" in item and "receipt_ms" in item:
                observed.append(round(item["observed_ms"] - item["receipt_ms"], 2))
    result = dict(
        attempted=len(rows),
        passed=sum(r["passed"] for r in rows),
        failed=[t["task"] for t in rows if not t["passed"]],
        blocked=[t["task"] for t in rows if t.get("blocked")],
        turns=len(steps),
        skipped_steps=sum(map(skipped, rows)),
        traced_turns=sum("models" in s for s in steps),
        audited_clicks=hits,
        unexpected_or_extra_clicks=wrong,
        calls_by_role=dict(roles),
        model_calls=roles.total(),
        calls_by_stage=dict(call_stages),
        calls_by_status=dict(calls),
        first_action=latency(
            s["first_action_ms"] for s in steps if s.get("first_action_ms") is not None
        ),
        receipt=latency(
            item["ms"]
            for s in steps
            for item in s.get("execution", {}).get("steps", [])
            if item.get("sent") and "ms" in item
        ),
        first_delta_by_stage={k: latency(v) for k, v in deltas.items()},
        instrumented_turns=sum("counts" in step.get("execution", {}) for step in steps),
        omitted_calls=sum(s.get("omitted_calls", 0) for s in steps),
        omitted_events=sum(s.get("execution", {}).get("omitted", 0) for s in steps),
        eligible_prefixes=signals["stream_eligible"],
        review_overlap=signals["stream_review_overlap"],
        dispatch_overlap=signals["stream_dispatch_overlap"],
        continued_steps=signals["stream_continuation"],
        stream_receipts=signals["stream_receipt"],
        motion=dict(
            decisions=signals["play_decision"],
            fast_choices=signals["game_policy_fast"],
            direct_reasoning=signals["game_policy_direct"],
            retired=signals["game_prediction_retired"],
            expired=signals["game_prediction_expired"],
            receipt_to_observation=latency(observed),
        ),
        planning_streams=sum(s["plans_with_delta"] for s in streams),
        dispatches_during_plan=sum(s["dispatches_during_plan"] for s in streams),
        multi_receipt_turns=sum(s.get("max_receipts_per_stream", 0) > 1 for s in streams),
        max_receipts_per_stream=max((s.get("max_receipts_per_stream", 0) for s in streams), default=0),
    )
    return result


def transport(rows):
    clicks = [r for r in rows if r.get("op") in {"click", "press"}]
    return dict(
        total=len(rows),
        status=dict(Counter(r["status"] for r in rows)),
        effect=dict(Counter(r.get("effect", r.get("reason")) for r in rows)),
        all_inputs=latency(r["ms"] for r in rows),
        click_attempts=latency(r["ms"] for r in clicks),
        verified_clicks=latency(r["ms"] for r in clicks if r["status"] == "verified"),
    )


def controls(rows):
    return dict(
        attempted=len(rows),
        passed=sum(r["passed"] for r in rows),
        failed=[r["name"] for r in rows if not r["passed"]],
        **{
            key: sum(r.get(key, 0) for r in rows)
            for key in ("clicks", "wrong", "missing", "duplicates", "model_calls")
        },
        verified=latency(r["ms"] for r in rows if r.get("status") == "verified"),
        refused=sum(r.get("status") == "refused" for r in rows),
        unknown=sum(r.get("status") == "unknown" for r in rows),
    )


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for key in ("tasks", "inputs", "checks"):
        parser.add_argument("--" + key, type=Path, nargs="+", default=[])
    args = parser.parse_args()
    rows = list(read(args.tasks))
    result = {
        "controller": summarize(rows),
        "cases": [{"task": row["task"], **summarize([row])} for row in rows],
        "transport": transport(list(read(args.inputs))),
        "controls": controls([r for r in read(args.checks) if "name" in r]),
    }
    print(json.dumps(result, indent=2))
