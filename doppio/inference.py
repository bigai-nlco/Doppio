"""Opt-in, content-free provider accounting. Child tasks inherit the exact originating turn."""

import asyncio
import time
from collections import Counter
from collections.abc import Callable
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass, field
from functools import wraps

from .domain.decisions import Rejected, Uncertain

_current = ContextVar("model_calls", default=None)
_span = ContextVar("model_span", default=None)
ROLES = ("asr", "decision", "reasoning", "tts")
STAGES = frozenset(
    {
        "transcribe",
        "phrase",
        "classify",
        "select",
        "review",
        "chat",
        "inspect",
        "clarify",
        "resolve",
        "plan",
        "correction",
        "inspect_pointer",
        "locate_word",
        "read_insertion",
    }
)


VERIFIED = frozenset(
    {
        "launch_foreground_verified",
        "window_search_verified",
        "file_verified",
        "image_file_verified",
        "tab_verified",
        "field_readback_verified",
        "folder_open_verified",
        "folder_move_verified",
        "window_close_verified",
        "window_placed",
        "window_activated",
        "folder_verified",
        "goal_done",
    }
)


@dataclass(slots=True)
class TurnCalls:
    epoch: int
    turn: int
    write: Callable[[dict], None]
    started: float = field(default_factory=time.monotonic)
    committed: float | None = None
    counts: Counter = field(default_factory=Counter)
    elapsed: Counter = field(default_factory=Counter)
    calls: list = field(default_factory=list)
    pending: int = 0
    work_status: str = ""
    utterance_id: int = 0
    execution: list = field(default_factory=list)
    execution_counts: Counter = field(default_factory=Counter)
    steps: list[dict] = field(default_factory=list)
    decision_start: int | None = None
    last_decision: int | None = None
    ended: str = ""
    flushed: bool = False
    # Optional in-process consumer. Results are never part of the metrics record.
    on_call: Callable[[dict], None] | None = field(default=None, repr=False)

    def notify(self, event: dict):
        if self.on_call:
            try:
                self.on_call(event)
            except Exception:
                # A disconnected diagnostic consumer must not change inference.
                self.on_call = None

    def commit(self, turn: int):
        self.turn = turn
        self.committed = time.monotonic()

    def finish(self, status: str):
        if status not in {"done", "cancelled", "error", "discarded"}:
            return
        self.ended = status
        self.flush()

    def observe_step(self, name: str, value: float):
        # Events are recorded by one writer. Keep the last steps even after the
        # detailed event budget is exhausted. Store no model or host strings.
        now = round((time.monotonic() - self.started) * 1000, 2)
        if name == "play_decision":
            self.decision_start = self.counts.total()
            return
        if name == "dispatch_attempt":
            self.steps.append({"index": self.execution_counts[name], "delivery": "pending"})
            del self.steps[:-64]
            self.steps[-1]["attempt_ms"] = now
            if self.decision_start is not None:
                if self.last_decision and self.last_decision > self.decision_start:
                    self.steps[-1]["decision_call"] = self.last_decision
                self.decision_start = None
        if not self.steps:
            return
        step = self.steps[-1]
        if name.startswith("proposal_"):
            step["operation"] = name.removeprefix("proposal_")
        elif name == "dispatch_sent":
            step["sent"] = True
            step["sent_ms"] = now
        elif name in {
            "play_changed",
            "play_unchanged",
            "verification_observed",
            "observed_change",
            "browser_scan_verified",
            "focus_verified",
        }:
            step.setdefault("observed_ms", now)
            if name in {"observed_change", "focus_verified"}:
                step.setdefault("evidence", name)
            if name in {"play_changed", "play_unchanged"}:
                step["changed"] = name == "play_changed"
        elif name in {
            "dispatch_frame_seq",
            "dispatch_image_seq",
            "dispatch_age_ms",
            "capture_after_input_ms",
            "settle_ms",
        }:
            step[name] = round(value, 2)
        elif name.startswith("browser_effect_"):
            step["browser_effect"] = name.removeprefix("browser_effect_")
        elif name == "dispatch_ms":
            step["ms"] = round(value, 2)
        elif name == "stream_receipt":
            step["plan_call"] = int(value)
        elif name in {"receipt_ok", "receipt_refused"}:
            step["receipt_ms"] = now
            step["receipt"] = name.removeprefix("receipt_")
            step["delivery"] = "accepted" if name == "receipt_ok" else "unspecified"
        elif name in {"link_document", "link_hit", "link_identity", "link_unavailable"}:
            step["detail"] = name
        elif name.startswith("delivery_"):
            step["delivery"] = name.removeprefix("delivery_")
        elif name.startswith("input_") and step.get("receipt") == "refused":
            step["reason"] = name.removeprefix("input_")
        elif name in {"receipt_stale", "receipt_declined", "receipt_failed"}:
            step["reason"] = name.removeprefix("receipt_")
        elif name in VERIFIED or name == "effect_unknown":
            step["evidence"] = name
        elif name == "receipt_focus_verified":
            step.setdefault("evidence", name)

    def outcome(self) -> str:
        counts = self.execution_counts
        last = self.steps[-1] if self.steps else {}
        if (
            counts["effect_unknown"]
            or counts["receipt_timeout"]
            or counts["delivery_unknown"]
            or counts["delivery_started"]
            or last.get("sent")
            and "receipt" not in last
        ):
            return "unknown"
        if self.ended in {"discarded", "cancelled"} and self.work_status != "done":
            return self.ended
        if last.get("receipt") == "refused":
            return "refused"
        if counts["turn_step_limit"] or counts["planner_failed"]:
            return "failed"
        if counts["execution_blocked"] or counts["goal_blocked"] or counts["goal_denied"]:
            return "blocked"
        if self.work_status == "error" or self.ended == "error" and self.work_status != "done":
            return "failed"
        if counts["question"]:
            return "question"
        if counts["window_activated"]:
            return "window_activated"
        if last.get("evidence") in VERIFIED:
            return last["evidence"]
        if last and counts["view_answered"]:
            return "view_answered"
        if last:
            return "unverified"
        return "no_dispatch"

    def flush(self):
        if self.flushed or self.pending or not self.ended:
            return
        self.flushed = True
        now = time.monotonic()
        self.write(
            {
                "metric": "turn_models",
                "utterance_id": self.utterance_id,
                "value": self.counts.total(),
                "epoch": self.epoch,
                "turn": self.turn,
                "mono_ms": int(now * 1000),
                "status": self.ended,
                "committed": self.committed is not None,
                "elapsed_ms": round((now - self.started) * 1000, 2),
                "commit_elapsed_ms": round((now - self.committed) * 1000, 2) if self.committed else None,
                "counts": {role: self.counts[role] for role in ROLES},
                "total_ms": {role: round(self.elapsed[role], 2) for role in ROLES},
                "calls": sorted(self.calls, key=lambda c: c["id"]),
                "omitted": self.counts.total() - len(self.calls),
                "execution": {
                    "outcome": self.outcome(),
                    "steps": self.steps,
                    "window_requests": self.execution_counts["window_request"],
                    "window_refusals": self.execution_counts["window_refused"],
                    "window_changes_verified": self.execution_counts["window_verified"],
                    "playback_interrupted": self.ended == "cancelled" and self.work_status == "done",
                    "partial": bool(
                        self.execution_counts["receipt_ok"]
                        and self.outcome() in {"failed", "blocked", "unknown", "cancelled", "refused"}
                    ),
                    "replied": bool(self.execution_counts["reply"]),
                    "work_status": self.work_status or self.ended,
                    "unverified_effects": self.execution_counts["effect_unknown"],
                    "settle_timeouts": self.execution_counts["settle_timeout"],
                    "blocked": self.execution_counts["execution_blocked"],
                    "folders_verified": self.execution_counts["folder_verified"],
                    "window_searches_verified": self.execution_counts["window_search_verified"],
                    "attempts": self.execution_counts["dispatch_attempt"],
                    "accepted": self.execution_counts["receipt_ok"],
                    "sent": self.execution_counts["dispatch_sent"],
                    "unanswered": max(
                        0,
                        self.execution_counts["dispatch_sent"]
                        - self.execution_counts["receipt_ok"]
                        - self.execution_counts["receipt_refused"],
                    ),
                    "timestamped": self.execution_counts["receipt_posted"],
                    "fields_verified": self.execution_counts["field_readback_verified"],
                    "launches_verified": self.execution_counts["launch_foreground_verified"],
                    "refused": self.execution_counts["receipt_refused"],
                    "questions": self.execution_counts["question"],
                    "events": self.execution,
                    "counts": dict(self.execution_counts),
                    "omitted": self.execution_counts.total() - len(self.execution),
                },
            }
        )


@contextmanager
def trace_scope(trace: TurnCalls | None):
    token = _current.set(trace)
    try:
        yield
    finally:
        _current.reset(token)


def record_execution(name: str, value: float) -> None:
    """Only called after Metrics validates the finite vocabulary and numeric value."""
    trace = _current.get()
    if trace is None or trace.flushed or trace.committed is None:
        return
    if name == "first_delta_ms":
        span = _span.get()
        if span is not None:
            span.setdefault("first_delta_ms", round(value, 2))
        return
    trace.execution_counts[name] += 1
    trace.observe_step(name, value)
    # Keep the initial routing and a rolling tail including cancellation/release.
    if len(trace.execution) == 192:
        del trace.execution[64]
    event = {
        "event": name,
        "value": round(value, 2),
        "offset_ms": round((time.monotonic() - trace.committed) * 1000, 2),
    }
    span = _span.get()
    if span is not None:
        event["call"] = span["id"]
    trace.execution.append(event)


def bind_recognition(trace: TurnCalls | None):
    """Called only by the recognition reader, before it forks provisional ASR jobs."""
    _current.set(trace)


def current_trace() -> TurnCalls | None:
    return _current.get()


@contextmanager
def model_call(role: str, stage: str):
    trace = _current.get()
    if trace is None or trace.flushed or role not in ROLES or stage not in STAGES:
        yield
        return
    start = time.monotonic()
    trace.counts[role] += 1
    index = trace.counts.total()
    trace.pending += 1
    timing = {"id": index}
    token = _span.set(timing)
    status = "error"
    detail = None
    if trace.on_call:
        detail = {}
        trace.notify(
            {
                "id": index,
                "role": role,
                "stage": stage,
                "status": "running",
                "precommit": trace.committed is None,
            }
        )
    try:
        yield detail
        status = "ok"
    except asyncio.CancelledError:
        status = "cancelled"
        raise
    except TimeoutError:
        status = "timeout"
        raise
    except Uncertain:
        status = "abstained"
        raise
    except Rejected as exc:
        status = "rejected"
        if detail is not None:
            # Rejected carries a controller-safe explanation, never an HTTP body.
            detail["error"] = str(exc)[:512]
        raise
    except Exception as exc:
        if detail is not None:
            detail["error"] = type(exc).__name__
        raise
    finally:
        _span.reset(token)
        if stage in {"resolve", "select"} and status in {"ok", "abstained"}:
            trace.last_decision = index
        elapsed = (time.monotonic() - start) * 1000
        trace.elapsed[role] += elapsed
        call = {
            "id": index,
            "role": role,
            "stage": stage,
            "status": status,
            "start_ms": round((start - trace.started) * 1000, 2),
            "ms": round(elapsed, 2),
            "precommit": trace.committed is None or start < trace.committed,
        }
        call.update(timing)
        trace.calls.append(call)
        if len(trace.calls) > 128:
            # Retain first 32 and latest 96, regardless of completion order.
            trace.calls.sort(key=lambda entry: entry["id"])
            del trace.calls[32]
        if detail is not None:
            trace.notify(call | detail)
        trace.pending -= 1
        trace.flush()


def measured(role: str, stage: str):
    def decorate(method):
        @wraps(method)
        async def invoke(*args, **kwargs):
            with model_call(role, stage) as detail:
                result = await method(*args, **kwargs)
                if detail is not None and role == "reasoning":
                    detail["result"] = result
                return result

        return invoke

    return decorate
