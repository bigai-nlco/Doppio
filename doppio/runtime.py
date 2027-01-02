"""Stable composition entry point for desktop and headless controller clients."""

from collections.abc import Callable

from .core.ports import Voice
from .domain.context import Frame
from .providers.desktop import DesktopModels
from .providers.gateway import Models
from .services.live import SessionController as LiveController
from .services.session import SessionController, describe
from .speech import ConfiguredVoice

__all__ = ["Frame", "Session", "NativeSession", "LiveSession", "describe"]


class _GatewaySession:
    """Wire a live gateway and desktop message sink to the provider-independent controller."""

    def __init__(self, models: Models, output: Callable[[dict], None], *, voice: Voice | None = None):
        super().__init__(
            policy=models,
            config=models.config,
            voice=voice if voice is not None else ConfiguredVoice(models),
            output=output,
            record=lambda name, value: models.metric(name, value),
        )

    # Read-only diagnostics used by existing integration clients.
    @property
    def history(self):
        return self.state.history

    @property
    def spans(self):
        return self.state.spans

    @property
    def pending(self):
        return self.desktop.pending

    def start(self, name, coro):
        return self.scheduler.start(name, coro)


class Session(_GatewaySession, SessionController):
    """Single-plan controller for programmatic clients."""


class LiveSession(_GatewaySession, LiveController):
    """Foreground Mac workspace with duplex playback and verified continuations."""


class NativeSession(Session):
    """Native action-array interface for programmatic desktop clients."""

    def __init__(
        self, models: DesktopModels, output: Callable[[dict], None], *, voice: Voice | None = None
    ):
        super().__init__(models, output, voice=voice)
        self.computer = models
        models.memory = lambda: self.state.decision_memory(self.desktop.frame, self.desktop.windows)
