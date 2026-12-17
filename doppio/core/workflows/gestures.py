"""Conditional capture uses a one-time, window-bound consent from the native client."""

from ...domain.actions import Mark, Overlay, Round
from ...domain.context import Frame
from ...domain.decisions import Rejected, question
from .context import Work


async def score_round(work: Work, action: Round, frame: Frame | None) -> None:
    if not frame or frame.app != "com.apple.PhotoBooth" or not work.visual_decisions:
        raise Rejected("Photo Booth and a visual decision endpoint are required")
    capture = action.capture_if != "never" and action.shutter is not None
    if capture:
        await work.desktop.dispatch(action.model_dump(), frame, routine=True)
    frame = await work.desktop.next_frame(frame.seq, frame.window)
    options = {
        "rock": "Closed fist, fingers curled in.",
        "paper": "All fingers extended, open palm.",
        "scissors": "Index and middle fingers extended in a V, other fingers curled.",
        "none": "No such person, hand obscured, ambiguous or other gesture.",
    }
    hands = await work.models.ask(
        {"game": "Rock paper scissors. Use the mirrored screen as shown."},
        {side: question(f"Gesture of person on image {side}?", options) for side in ("left", "right")},
        frame.image,
    )
    work.ui.check_current()
    if not frame.same_surface(work.desktop.frame):
        raise Rejected("Photo Booth window changed")
    if "none" in hands.values():
        raise Rejected("Uncertain gestures. No score or capture.")
    beats = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
    won = next(
        (s for s, o in (("left", "right"), ("right", "left")) if beats[hands[s]] == hands[o]), "tie"
    )
    marks = []
    for side, x in (("left", 0.28), ("right", 0.72)):
        name = getattr(action, side)
        work.state.scores[name] = work.state.scores.get(name, 0) + int(side == won)
        label = f"{name} · {work.state.scores[name]}"
        if side == won and action.show_gesture:
            label += " " + {"rock": "✊", "paper": "✋", "scissors": "✌️"}[hands[side]]
        marks.append(Mark(id=side, text=label, x=x, y=0.18))
    work.ui.overlay(Overlay(op="overlay", marks=marks))
    if won == action.capture_if and capture:
        await work.desktop.dispatch(
            {"op": "photo", **action.shutter.model_dump(), "winner": getattr(action, won)}, frame
        )
