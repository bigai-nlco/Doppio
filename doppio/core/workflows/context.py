"""Dependencies passed to a single work item. No ambient access to host I/O or keys."""

from collections.abc import Callable
from dataclasses import dataclass, field

from ...domain.context import Conversation, Settings
from ...domain.tasks import Task
from ..attention import Attention
from ..ports import Desktop, Policy, Presenter
from ..saved_memory import SavedMemory
from ..workflow_feedback import WorkflowUse
from .evidence import ReviewHistory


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
    task: Task | None = None
    history: ReviewHistory = field(default_factory=ReviewHistory, repr=False, compare=False)
    visibility: str = ""
    attention: Attention | None = field(default=None, repr=False, compare=False)
    published: Callable[[str], None] | None = field(default=None, repr=False, compare=False)
    saved_memory: SavedMemory | None = field(default=None, repr=False, compare=False)
    workflow_use: WorkflowUse = field(default_factory=WorkflowUse, repr=False, compare=False)
