"""Dependencies passed to a single work item. No ambient access to host I/O or keys."""

from dataclasses import dataclass

from ...domain.context import Conversation, Settings
from ..ports import ComputerUse, Desktop, Policy, Presenter


@dataclass(frozen=True, slots=True)
class Work:
    models: Policy
    desktop: Desktop
    ui: Presenter
    state: Conversation
    settings: Settings
    visual_decisions: bool
    instructions: str
    max_steps: int
    submitted_at: float | None = None
    visibility: str = ""
    computer: ComputerUse | None = None
