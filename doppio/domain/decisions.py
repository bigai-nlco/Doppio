"""Decision contract shared by every selector, including local GS1."""

import math


class Rejected(Exception):
    """Do not dispatch, report the reason to the local operator."""


class LocalAudioError(Rejected):
    def __init__(self, code: int, *, status: int = 0):
        self.code = code
        self.status = status
        super().__init__(f"Local speech transport failed ({code})")


class AudioStalled(Rejected):
    """Microphone input stopped before an utterance could be completed."""


class Uncertain(Rejected):
    """A valid distribution had no sufficiently likely choice."""


class InvalidInspection(Rejected):
    """A completed read-only response failed its shape check."""


class InvalidPlan(Rejected):
    """The provider completed normally, but the proposed data failed validation."""


class DiscoverTarget(Rejected):
    """A question omitted available local discovery. No input has been authorized."""


class UnclearEdit(Rejected):
    """An optional candidate was inexact. No input was dispatched."""


class UnverifiedPointer(Rejected):
    """An independent inspection could not establish what a proposed mark points to."""


class UnverifiedReaction(Rejected):
    """An acknowledged input has no reliable screen evidence. Never replay it."""


class UnchangedView(UnverifiedReaction):
    """The stream stayed alive, but there was no observable reaction to the input."""


class BoardNotPosted(Rejected):
    """The native lease or frame check refused an arrow before any input was posted."""


class ViewNotPosted(Rejected):
    """The screen preflight expired before any desktop event was posted."""


class InputRefused(ViewNotPosted):
    """Local preflight or a matching native receipt established that no effect started."""

    def __init__(self, reason: str, message: str):
        self.reason = reason
        super().__init__(message)


class FieldNotPosted(ViewNotPosted):
    """The native resolver rejected an empty field before focusing or typing."""


class UnconfirmedInsertion(Rejected):
    """The writer completed its keystrokes, but could not corroborate the caret."""

    def __init__(self, sent_seq: int, receipt_seq: int):
        super().__init__("Text may already be present. Check the field before continuing.")
        self.sent_seq = sent_seq
        self.receipt_seq = receipt_seq


class MissingTarget(Rejected):
    """No eligible visible control could be identified before dispatch."""


class ExecutionBlocked(MissingTarget):
    """A technical precondition failed. A user answer cannot grant the missing proof."""


class UnclearGoal(MissingTarget):
    """The reviewer could not establish how far the current task extends."""


class UnclearTextEdit(MissingTarget):
    """The proposed literal edit did not match the complete instruction."""


class PolicyDenied(Rejected):
    """An independent policy check vetoed a candidate. Never re-propose it."""


class NeedsEvidence(MissingTarget):
    """Reconsider once on changed pixels. Nothing has been dispatched."""


def winner(answer: dict, allowed: set[str], threshold: float) -> str:
    if not isinstance(answer, dict):
        raise Rejected("Expected a decision object")
    probs = answer.get("probabilities")
    selected = answer.get("choice")
    if (
        not isinstance(probs, dict)
        or set(probs) != allowed
        or not isinstance(selected, str)
        or selected not in allowed
    ):
        raise Rejected("Unknown or incomplete choices")
    if any(
        type(p) not in (float, int) or not 0 <= p <= 1 or not math.isfinite(p) for p in probs.values()
    ):
        raise Rejected("Invalid probability")
    if abs(sum(probs.values()) - 1) > 1e-4:
        raise Rejected("Unnormalized probabilities")
    if probs[selected] < threshold or any(
        p >= probs[selected] for k, p in probs.items() if k != selected
    ):
        raise Uncertain("Uncertain decision. Please clarify.")
    return selected


def question(instructions: str, criteria: dict[str, str]) -> dict:
    return {"type": "choice", "instructions": instructions, "criteria": criteria}


def commit_question() -> dict:
    """An independent observation, never permission to submit anything."""
    return question(
        "Inspect the CURRENT image (bottom for a comparison), including the status bar and tool hints. "
        "Has the operation been committed? Visible values, geometry and previews can change while "
        "a tool still awaits a final input. Active constraints, live numeric entry, a pending drag, "
        "or confirm/cancel hints for this operation mean pending. Never infer commitment from the proposal.",
        {
            "committed": "The operation ended and its result persists",
            "pending": "An operation is still active",
            "unknown": "Cannot tell from the current state",
        },
    )


class ButtonNotPosted(ViewNotPosted):
    """The native foreground button preflight expired before activation."""
