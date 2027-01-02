"""Summarize a local Doppio metrics file without exposing conversation content."""

import argparse
import json
import math
from pathlib import Path

from doppio.inference import ROLES
from doppio.metrics import DECISION_SIGNALS, EXECUTION_SIGNALS, NAMES, REVIEW_TIMINGS

TIMINGS = {
    *REVIEW_TIMINGS,
    *(name for name in EXECUTION_SIGNALS if name.endswith("_ms")),
    "plan_ms",
    "selection_ms",
    "goal_intent_ms",
    "goal_completion_ms",
    "scan_wait_ms",
    "intent_prefetch_ms",
    "first_delta_ms",
    "asr_http_ms",
    "turn_inference_ms",
    "speech_span_ms",
    "speech_hold_ms",
    "speech_decision_ms",
    "speech_prediction_lead_ms",
    "detector_ready_ms",
    "turn_commit_ms",
    "intent_ms",
    "decision_ms",
    "reasoning_ms",
    "reasoning_resolved_ms",
    "settle_ms",
    "window_bind_ms",
    "window_present_ms",
    "input_view_wait_ms",
    "typing_view_wait_ms",
    "first_output_ms",
    "tts_first_ms",
    "visible_ms",
    "playback_ms",
    "stop_ms",
    "review_ms",
    "approved_ms",
    "dispatch_ms",
}
SIGNALS = {
    *DECISION_SIGNALS,
    *EXECUTION_SIGNALS,
    "turn_step_limit",
    "turn_step",
    "dispatch_attempt",
    "request_index",
    "question",
    "decision_unavailable",
    "reasoning_escalation",
    "routing_to_planner",
    "settle_timeout",
    "settle_unchanged",
    "settle_no_frames",
    "settle_wrong_view",
    "input_view_changed",
    "typing_view_changed",
    "speech_invalid",
    "speech_prediction_started",
    "speech_prediction_reused",
    "speech_prediction_ready",
    "speech_prediction_discarded",
    "speech_intent_discarded",
    "speech_intent_adopted",
    "speech_review",
    "speech_hold_stale",
    "speech_hold_timeout",
    "speech_backchannel",
    "speech_background",
    "speech_mute",
    "speech_interrupt",
    "uncertain",
    "rejected",
    "timeout",
    "tts_error",
    "mic_error",
    "interrupted_work",
    "interrupted_review",
    "interrupted_tts",
    "takeover",
    "intent_ignore",
    "intent_chat",
    "intent_command",
    "speech_empty",
    "intent_stop",
    "intent_cancel",
    "intent_clarify",
    "job_error",
}

TOTALS = {"settle_frames", "settle_images", "settle_changes"}
OBSERVATIONS = {
    "controls_count",
    "controls_empty_fields",
    "controls_insert_fields",
    "controls_focused_fields",
    "window_candidate_count",
    "window_spatial_matches",
    "search_results",
    "search_controls",
    "click_browser",
}


def summarize(records):
    """Join speech boundary timings to the immediately following committed turn."""
    turns = {}
    session = 0
    quiet = None
    for record in records:
        if not isinstance(record, dict):
            continue
        name, value = record.get("metric"), record.get("value")
        epoch, turn = record.get("epoch"), record.get("turn")
        if (
            not isinstance(name, str)
            or (name not in NAMES and name != "turn_models")
            or any(type(n) is not int or not 0 <= n < 2**63 for n in (epoch, turn))
            or type(value) not in (int, float)
            or not 0 <= value <= 3_600_000
            or not math.isfinite(value)
        ):
            continue
        if name in {"session_start", "session_stop", "speech_empty", "takeover", "speech_onset"}:
            quiet = None
        if name == "session_start":
            session += 1
        if name == "turn_models":
            if record.get("committed") is not True:
                continue
            row = turns.setdefault(
                (session, epoch, turn), {"session": session, "epoch": epoch, "turn": turn}
            )
            for key, suffix in (("counts", "calls"), ("total_ms", "total_ms")):
                values = record.get(key)
                if isinstance(values, dict):
                    for role in ROLES:
                        n = values.get(role)
                        if type(n) in (float, int) and 0 <= n <= 86_400_000 and math.isfinite(n):
                            row[f"{role}_{suffix}"] = round(n, 2)
            execution = record.get("execution")
            if isinstance(execution, dict):
                for field in (
                    "sent",
                    "accepted",
                    "timestamped",
                    "refused",
                    "unanswered",
                    "fields_verified",
                    "folders_verified",
                    "window_searches_verified",
                    "launches_verified",
                    "blocked",
                    "unverified_effects",
                ):
                    count = execution.get(field)
                    if type(count) is int and 0 <= count <= 1_000_000:
                        row["execution_" + field] = count
            continue
        if name == "turn_commit_ms":
            quiet = (epoch, turn, round(value, 2))
            continue
        if name not in TIMINGS | SIGNALS | {"speech_commit"} and not name.startswith(
            ("proposal_", "receipt_", "window_", "input_", "delivery_", "recovery_")
        ):
            continue
        row = turns.setdefault(
            (session, epoch, turn), {"session": session, "epoch": epoch, "turn": turn}
        )
        if name == "speech_commit":
            row["speech"] = True
            if quiet and quiet[:2] == (epoch, turn - 1):
                row["turn_commit_ms"] = quiet[2]
            quiet = None
        elif name in TOTALS:
            row[name] = row.get(name, 0) + value
        elif name in OBSERVATIONS:
            row[name] = value
        elif name in TIMINGS or name.endswith("_ms"):
            row.setdefault(name, round(value, 2))
            if name in REVIEW_TIMINGS or name == "review_ms":
                count = name.removesuffix("_ms") + "_count"
                row[count] = row.get(count, 0) + 1
        else:
            row[name] = row.get(name, 0) + 1
    return list(turns.values())


def read_metrics(path):
    with path.open("rb") as file:
        if not path.is_file() or file.seek(0, 2) > 5_032_768:
            raise ValueError("Expected a single rotated numeric log")
        file.seek(0)
        for raw in file:
            if len(raw) > 32_768:
                continue
            try:
                yield json.loads(raw)
            except (ValueError, RecursionError):
                continue


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("path", type=Path)
    args = parser.parse_args()
    if not args.path.is_file() or args.path.is_symlink() or args.path.suffix != ".jsonl":
        parser.error("Expected a local metrics .jsonl file")
    for turn in summarize(read_metrics(args.path)):
        print(json.dumps(turn, sort_keys=True))
