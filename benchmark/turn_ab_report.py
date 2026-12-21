"""Summarize paired offline traces without accessing audio or loading a model."""

import argparse
import json
import math
import statistics
from collections import Counter
from pathlib import Path

from benchmark.turn_ab import ARMS, CAP_MS, FRAME_MS, REVISION

EXPECTED = {"zh": 344, "en": 400}


def distribution(samples):
    data = sorted(samples)
    if not data:
        return {"n": 0}
    return {
        "n": len(data),
        "mean_ms": round(statistics.mean(data), 2),
        "p50_ms": round(statistics.median(data), 2),
        "p95_ms": round(data[math.ceil(0.95 * len(data)) - 1], 2),
    }


def first(row, arm):
    decisions = row[arm]["decisions"]
    if row["origin"] is None:
        return "no_onset", None
    limit = row["origin"] + CAP_MS
    if (not decisions or decisions[0]["at"] >= limit) and row["frames"] * FRAME_MS >= limit:
        return "limit", None
    if not decisions:
        return "no_decision", None
    event = decisions[0]
    delay = event["at"] - row["eot"]
    return ("early", None) if delay < 0 else (event["reason"], delay)


def hold_hits(row, arm):
    # One vote per labelled mid-turn pause. A replay continues after a would-be cutoff.
    times = [d["at"] for d in row[arm]["decisions"]]
    return sum(any(start <= t < end for t in times) for start, end in row["holds"])


def active_probes(trace):
    """Stop timing when the first decision would have ended the input segment."""
    end = trace["decisions"][0]["at"] if trace["decisions"] else math.inf
    return {c["at"]: c for c in trace["calls"] if c["at"] <= end}


def paired_counts(left, right):
    """Discordant pairs and two-sided exact McNemar test for the binary endpoint."""
    a = sum(x and not y for x, y in zip(left, right, strict=True))
    b = sum(y and not x for x, y in zip(left, right, strict=True))
    n = a + b
    p = min(1.0, 2 * sum(math.comb(n, j) for j in range(min(a, b) + 1)) / (2**n))
    return {
        "only_doppioturn": a,
        "only_livekit": b,
        "both": sum(left) - a,
        "livekit_minus_doppioturn_pp": round(100 * (b - a) / len(left), 2),
        "exact_p": float(f"{p:.5g}"),
    }


def summarize(rows):
    result = {"turns": len(rows), "holds": sum(len(r["holds"]) for r in rows)}
    outcomes = {arm: [first(r, arm) for r in rows] for arm in ARMS}
    result["early_pairs"] = paired_counts(
        *([status == "early" for status, _ in outcomes[arm]] for arm in ARMS)
    )
    result["unsuccessful_pairs"] = paired_counts(
        *([delay is None for _, delay in outcomes[arm]] for arm in ARMS)
    )
    # Same audio cut point on both paths, including probes cancelled by resumed speech.
    matched = {arm: [] for arm in ARMS}
    for row in rows:
        timings = {arm: active_probes(row[arm]) for arm in ARMS}
        for t in timings["doppioturn"].keys() & timings["livekit"].keys():
            for arm in ARMS:
                matched[arm].append(timings[arm][t])
    common = [i for i in range(len(rows)) if all(outcomes[a][i][1] is not None for a in ARMS)]
    differences = [outcomes["livekit"][i][1] - outcomes["doppioturn"][i][1] for i in common]
    result["endpoint_pairs"] = {
        "livekit_minus_doppioturn": distribution(differences),
        "livekit_faster_by_frame": sum(d <= -FRAME_MS for d in differences),
        "within_one_frame": sum(abs(d) < FRAME_MS for d in differences),
        "doppioturn_faster_by_frame": sum(d >= FRAME_MS for d in differences),
    }
    for arm in ARMS:
        states = Counter(status for status, _ in outcomes[arm])
        hits = sum(hold_hits(r, arm) for r in rows)
        result[arm] = {
            "first_decision": dict(states),
            "early_pct": round(100 * states["early"] / len(rows), 2),
            "hold_hits": hits,
            "hold_pct": round(100 * hits / result["holds"], 2) if result["holds"] else None,
            "inference": distribution(c["inference"] for c in matched[arm]),
            "wall": distribution(c["wall"] for c in matched[arm]),
            "all_inference": distribution(c["inference"] for r in rows for c in r[arm]["calls"]),
            "paired_endpoint": distribution(outcomes[arm][i][1] for i in common),
        }
    return result


def read_rows(path):
    records = {}
    with path.open() as f:
        for line in f:
            row = json.loads(line)
            key = row["lang"], row["index"]
            if key in records:
                raise ValueError("Duplicate or wrong experiment")
            records[key] = row
    keys = {(lang, index) for lang in EXPECTED for index in range(EXPECTED[lang])}
    if records.keys() != keys:
        raise ValueError("Missing or unexpected samples. Only summarize full runs.")
    return records


def report(path):
    records = read_rows(path)
    if any(row["device"] != "cpu" or set(row["thresholds"]) != set(ARMS) for row in records.values()):
        raise ValueError("Unexpected detector or device")
    result = {"dataset_revision": REVISION, "device": "cpu"}
    for lang in EXPECTED:
        rows = [r for (language, _), r in records.items() if language == lang]
        thresholds = rows[0]["thresholds"]
        if not all(r["thresholds"] == thresholds for r in rows):
            raise ValueError("Mixed thresholds")
        result[lang] = {"thresholds": thresholds, **summarize(rows)}
    return result


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("trace", type=Path)
    args = parser.parse_args()
    print(json.dumps(report(args.trace), indent=2, allow_nan=False))
