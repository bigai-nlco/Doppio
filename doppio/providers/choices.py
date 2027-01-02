"""TypeSafe-compatible Jev and GS1 decisions including batched visual choices."""

import asyncio
import time
import uuid
from dataclasses import dataclass

from ..config import Decider
from ..core.tracing import timed
from ..domain.decisions import Rejected, Uncertain, winner
from ..inference import model_call
from .http import JsonProvider, read_json
from .vision import decision_image


def routing_options(criteria) -> bool:
    """Only the optional desktop routing hint may fall back to general planning."""
    return set(criteria) in (
        {"launch", "navigate", "general"},
        {"launch", "navigate", "general", "guide"},
        {"launch", "navigate", "general", "guide", "chat", "read"},
    )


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

    @timed("decision")
    async def ask(self, state: dict, questions: dict, image: str = "", fmt="jpg") -> dict[str, str]:
        stage = (
            "classify"
            if "utterance" in state or "intent" in questions
            else (
                "review"
                if "safe" in questions or any(k.startswith("check_") for k in questions)
                else "select"
            )
        )
        with model_call("decision", stage) as detail:
            if detail is None:
                return await self._choose(state, questions, image, fmt)
            detail["questions"] = list(questions)
            try:
                votes = await self._choose(state, questions, image, fmt, detail=detail)
            except Abstained as miss:
                detail["result"] = miss.decided.copy()
                raise
            detail["result"] = votes.copy()
            return votes

    async def _choose(self, state, questions, image, fmt, *, detail=None):
        cfg = self.endpoint
        headers = {}
        body = {"model": cfg.wire_model, "state": state, "questions": questions}
        movement = "ready" in questions and any(k.startswith("can_") for k in questions)
        if image and cfg.images:
            image, fmt = await asyncio.to_thread(decision_image, image, compact=movement)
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
                selected[key] = winner(answers.get(key), criteria, threshold)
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
                    elif key in {"intent", "launch", "matches", "clarify"}:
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
            finally:
                if detail is not None:
                    answer = answers.get(key)
                    vote = answer.get("choice") if isinstance(answer, dict) else None
                    probs = answer.get("probabilities") if isinstance(answer, dict) else None
                    if isinstance(vote, str) and vote in criteria and isinstance(probs, dict):
                        p = probs.get(vote)
                        if type(p) in (float, int) and 0 <= p <= 1:
                            detail.setdefault("votes", {})[key] = {
                                "choice": vote,
                                "probability": p,
                                "threshold": threshold,
                                "label": q["criteria"][vote],
                                "probabilities": {
                                    k: n
                                    for k, n in probs.items()
                                    if k in criteria and type(n) in (int, float) and 0 <= n <= 1
                                },
                            }
        if movement:
            # Rank only validated votes. Never accept a below-threshold option,
            # even if it has the highest score of the alternatives.
            def confidence(k):
                return answers[k]["probabilities"][selected[k]]

            selected = {k: selected[k] for k in sorted(selected, key=confidence, reverse=True)}
        if selected.keys() != questions.keys():
            raise Abstained(selected)
        return selected
