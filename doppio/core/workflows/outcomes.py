"""Turn-local stopping rules. A receipt never grants another input."""

import time
from dataclasses import dataclass, field

from ...domain.actions import Action, Approval, Click, Plan, Press, Wait
from ...domain.context import Frame
from ...domain.decisions import MissingTarget, UnverifiedReaction
from ..ports import Desktop

_OBSERVABLE = {"press", "click", "key", "wait", "scroll", "drag"}


@dataclass(slots=True, repr=False)
class TurnGoal:
    scope: str | None = None
    surface: Frame | None = None
    consumed: set[str] = field(default_factory=set)
    previous_buttons: set[str] = field(default_factory=set)
    approval: Approval | None = None
    before: Frame | None = None
    attempted: list[dict] = field(default_factory=list)
    deadline: float | None = None

    def restrict(self, approval: Approval | None) -> None:
        if approval and self.approval and self.approval != approval:
            raise MissingTarget("The proposed effect changed during review.")
        self.approval = self.approval or approval

    def check(self, frame: Frame | None) -> None:
        if self.surface and (
            not self.surface.same_surface(frame)
            or (self.before is not None and self.before.same_view(frame))
            or self.deadline is None
            or time.monotonic() >= self.deadline
        ):
            raise UnverifiedReaction("The requested outcome could not be verified.")

    def constrain(self, state: dict, allowed: set[str]) -> None:
        if not self.surface:
            return
        state["verify_outcome"] = True
        state["consumed_controls"] = sorted(self.consumed)
        state["new_buttons"] = [
            c["id"]
            for c in state.get("controls", ())
            if c["role"] == "AXButton" and c["id"] not in self.previous_buttons | self.consumed
        ]
        allowed &= _OBSERVABLE | {"fail", "ask", "done", "select_text"}
        state["available_ops"] = sorted(allowed)
        state["controls"] = [c for c in state.get("controls", ()) if c["id"] not in self.consumed]

    def check_replay(self, action: Action) -> None:
        # Do this even before attempting to refresh an outdated navigation
        # target. An issued action is never eligible for another proposal.
        if self.attempted and not isinstance(action, Wait) and action.model_dump() in self.attempted:
            raise UnverifiedReaction("Already attempted. Check the result before repeating.")

    def review(self, plan: Plan, action: Action, frame: Frame | None, desktop: Desktop) -> None:
        self.scope = self.scope or plan._goal
        if self.scope == "gesture" and action.op in {"press", "click", "key"}:
            plan.more = False
        if self.scope != "outcome":
            return
        self.check(desktop.frame)
        if action.op in _OBSERVABLE:
            plan.more = True
            if not frame or not frame.same_view(desktop.frame):
                raise MissingTarget("The current step needs a fresh observation.")
            if isinstance(action, Click) and any(c["id"] in self.consumed for c in desktop.controls):
                raise MissingTarget("The previous control is still visible. Check the next target.")
        elif action.op == "done":
            if not self.surface or not frame or not frame.same_view(desktop.frame) or not frame.image:
                raise UnverifiedReaction("Completion evidence changed during review.")
            desktop.metric("goal_done", 1)
        elif action.op in {"ask", "fail"}:
            desktop.metric("goal_clarify" if action.op == "ask" else "goal_blocked", 1)

    def issued(self, action: Action, desktop: Desktop, controls: list[dict]) -> None:
        self.approval = None
        if self.scope == "outcome":
            self.previous_buttons = {c["id"] for c in controls if c["role"] == "AXButton"}
            desktop.metric("goal_act", 1)
            self.attempted.append(action.model_dump())
            if isinstance(action, Press):
                self.consumed.add(action.id)
        elif self.scope == "gesture":
            desktop.metric("gesture_done", 1)

    def observed(self, before: Frame, current: Frame) -> None:
        if self.scope != "outcome":
            return
        if not before.same_surface(current) or before.same_view(current) or current.seq <= before.seq:
            raise UnverifiedReaction("No visible result. Check before continuing.")
        self.before, self.surface = before, current
        self.deadline = time.monotonic() + 12
