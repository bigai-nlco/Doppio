"""TypeSafe-compatible Jev and GS1 decisions including batched visual choices."""

import asyncio
import time
import uuid
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass

from ..config import Decider
from ..core.tracing import timed
from ..domain.decisions import Rejected, Uncertain, winner
from ..domain.tasks import TASK_INTENTS, TURN_INTENTS
from .http import JsonProvider, read_json
from .vision import decision_image


def intent_group(key: str, choice: str) -> str | None:
    if key == "interruption":
        return "interruption"
    if key == "composition":
        return "structured"
    if key != "intent":
        return None
    if choice in {"semantic", "queue_only", "separate_task", "unclear_task"}:
        return "structured"
    if choice in TASK_INTENTS or choice in {
        "cancel",
        "stop",
        "mute_turn",
        "mute_session",
        "unmute_session",
        "update_constraint",
    }:
        return "task"
    if choice in TURN_INTENTS or choice in {"content", "ignore"}:
        return "conversation"
    return "command"


def routing_options(criteria) -> bool:
    """Only the optional desktop routing hint may fall back to general planning."""
    return set(criteria) in (
        {"launch", "navigate", "general"},
        {"launch", "navigate", "general", "guide"},
    )


@dataclass(slots=True, repr=False)
class _ReviewImage:
    source: str
    normalized: tuple[str, str]

    def clear(self):
        self.source = ""
        self.normalized = ("", "")


_prepared: ContextVar[_ReviewImage | None] = ContextVar("prepared_image", default=None)


@contextmanager
def _use_image(prepared: _ReviewImage):
    token = _prepared.set(prepared)
    try:
        yield
    finally:
        # Child jobs can outlive this turn and inherit a copy of its context.
        prepared.clear()
        _prepared.reset(token)


async def prepare_review(image: str):
    """Local work only. A later review still has to request these exact pixels."""
    result = await asyncio.to_thread(decision_image, image, preview=True)
    return _use_image(_ReviewImage(image, result))


class Abstained(Uncertain):
    """Only finite choice IDs. No probabilities, utterances, images or provider body."""

    def __init__(self, decided: dict[str, str]):
        super().__init__("Some decisions need reasoning.")
        self.decided = decided


@dataclass(slots=True)
class Choices(JsonProvider[Decider]):
    threshold: float
    visual_timeout: float | None = None
    escalate_optional: bool = False
    intent_thresholds: dict[str, float] | None = None

    @timed("decision")
    async def ask(self, state: dict, questions: dict, image: str = "", fmt="jpg") -> dict[str, str]:
        cfg = self.endpoint
        headers = {}
        body = {"model": cfg.wire_model, "state": state, "questions": questions}
        if image and cfg.images:
            prepared = _prepared.get()
            if prepared and prepared.source is image:
                image, fmt = prepared.normalized
                prepared.clear()
                self.metric("review_image_reused", 1)
            else:
                image, fmt = await asyncio.to_thread(decision_image, image)
            ref = str(uuid.uuid4())
            headers["TypeSafe-Danger-Zone-Images"] = "true"
            body["assets"] = {ref: {"type": "image", "format": fmt, "data_base64": image}}
            body["state"] = {**state, "observation": ref}
        self.metric("decision_visual" if "assets" in body else "decision_structured", 1)
        start = time.monotonic()
        async with self.post(
            "decisions" if cfg.openrouter else "systemone",
            body,
            headers,
            deadline_s=self.visual_timeout if "assets" in body else None,
        ) as response:
            answers = (await read_json(response)).get("answers")
        self.metric("decision_ms", (time.monotonic() - start) * 1000)
        if not isinstance(answers, dict):
            raise Rejected("Unexpected answer set")
        if answers.keys() - questions.keys() or (
            not self.escalate_optional and answers.keys() != questions.keys()
        ):
            raise Rejected("Unexpected answer set")
        selected = {}
        for key, q in questions.items():
            criteria = set(q["criteria"])
            try:
                threshold = self.threshold
                if key.startswith("table_") or (
                    key in {"direct_scope", "direct_target"}
                    and (any(k.startswith("table_") for k in questions) or state.get("foreground_form"))
                ):
                    threshold = max(threshold, 0.90)
                answer = answers.get(key)
                choice = winner(answer, criteria, threshold)
                group = intent_group(key, choice)
                if (
                    group
                    and self.intent_thresholds
                    and answer["probabilities"][choice] < self.intent_thresholds.get(group, threshold)
                ):
                    self.metric("intent_threshold_review", 1)
                    raise Uncertain("Intent requires review")
                selected[key] = choice
            except Uncertain:
                if key in {"table_field", "table_literal", "table_key", "surface"}:
                    self.metric(key.removeprefix("table_") + "_abstention", 1)
                if key.startswith("scope_a"):
                    self.metric("scope_abstention", 1)
                elif key in {"direct_target", "direct_scope", "routing"}:
                    self.metric(key + "_abstention", 1)
                # Optional acceleration alone may abstain. Keep every required
                # intent, targeting and safety vote at the configured threshold.
                if self.escalate_optional and (
                    key in {"routing", "inspect_results"} or key.startswith("scope_a")
                ):
                    continue
                if key == "routing" and routing_options(criteria):
                    selected[key] = "general"
                elif key == "inspect_results" and criteria == {"inspect", "stop"}:
                    selected[key] = "stop"
                elif key.startswith("scope_a") and criteria == {"routine", "confirm"}:
                    selected[key] = "confirm"
                else:
                    if key == "pick":
                        self.metric("target_abstention", 1)
                    elif key in {"intent", "interruption", "launch", "matches", "clarify"}:
                        self.metric(key + "_abstention", 1)
                    elif key in {"scope", "readback"} and "readback" in questions:
                        self.metric("insertion_" + key + "_abstention", 1)
                    elif key == "useful":
                        self.metric(
                            "reply_abstention" if state.get("proposed_reply") else "silent_abstention", 1
                        )
                    elif key.startswith("check_a"):
                        self.metric("safety_abstention", 1)
            except Rejected:
                if not self.escalate_optional:
                    raise
                # One invalid prediction must not erase another question's
                # explicit refusal. Resolve only the missing choice IDs.
                self.metric("decision_unavailable", 1)
        if selected.keys() != questions.keys():
            raise Abstained(selected)
        return selected
