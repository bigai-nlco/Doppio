"""A single in-flight, replaceable intent. This service cannot send desktop events."""

import asyncio
import time
from dataclasses import dataclass

from ..core.live.intent import interpret
from ..core.live.shortcuts import DirectChoices
from ..core.live.windows import WindowRoute
from ..core.ports import Decisions, Desktop, Metric
from ..domain.context import Conversation, Frame, Settings
from .jobs import Jobs

Prediction = tuple[str, WindowRoute | None, DirectChoices | None]


@dataclass(slots=True, repr=False)
class Candidate:
    text: str
    prediction: asyncio.Task[Prediction]
    frame: Frame | None
    evidence: tuple
    started: float
    finished: float | None = None

    def completed(self, _task) -> None:
        self.finished = time.monotonic()


class IntentCache:
    def __init__(
        self,
        models: Decisions,
        state: Conversation,
        scheduler: Jobs,
        metric: Metric,
        batch: bool,
        desktop: Desktop,
    ):
        self.models = models
        self.desktop = desktop
        self.state = state
        self.scheduler = scheduler
        self.metric = metric
        self.delay = 0 if batch else 0.085
        self.catalog: Settings | None = None
        self.route_applications = False
        self.applications: frozenset[str] = frozenset()
        self._current: Candidate | None = None
        self.onset_windows = ()
        self.activity: dict | None = None
        self.job = "intent"

    def onset(self):
        self.onset_windows = self.desktop.windows

    def cancel(self) -> None:
        self._current = None
        self.scheduler.cancel(self.job)

    async def _interpret(self, text: str, source: str) -> Prediction:
        route = None
        direct = None
        if source in {"speech", "typed"}:
            route = WindowRoute.snapshot(
                self.desktop.frame, self.desktop.windows, self.state.task_window
            )
            if route:
                # NativeDesktop only accepts the bounded service vocabulary from Controls.
                route.service = self.desktop.service
                route.document_links = any(
                    c["role"] in {"AXLink", "AXSearchResult"} for c in self.desktop.controls
                )
                if source == "speech":
                    route.onset = self.onset_windows
            if (
                self.route_applications
                and not self.state.clarification
                and not self.state.delegation
                and not self.state.visible()
            ):
                scoped = self.catalog.for_request(text) if self.catalog else None
                direct = DirectChoices.snapshot(
                    text,
                    self.desktop.frame,
                    scoped.applications if scoped else self.applications,
                    self.desktop.controls,
                    labels=scoped.labels() if scoped else None,
                    scope=self.desktop.shortcut_scope,
                    edits=self.state.insertion is None,
                )
        activity = dict(self.activity) if self.activity else None
        goal = (
            {}
            if self.catalog
            and (self.catalog.file_control or self.catalog.tab_control)
            and source in {"speech", "typed"}
            else None
        )
        intent = await interpret(
            self.models,
            self.state,
            text,
            source,
            goal=goal,
            continuous=self.route_applications,
            activity=activity,
            frame=self.desktop.frame,
            windows=route,
            placement=bool(self.catalog and self.catalog.window_placement),
            direct=direct,
            non_editing_page=(
                self.desktop.service == "other"
                and self.desktop.frame is not None
                and self.desktop.frame.foreground
                and not self.desktop.editor
                and not any(item["role"].endswith("Field") for item in self.desktop.controls)
            ),
        )
        if (
            goal
            and self.desktop.frame
            and intent in {"command", "navigate", "follow", "launch", "activate"}
        ):
            if not direct:
                direct = DirectChoices(self.desktop.frame, {}, None)
            direct.objective = goal["objective"]
            direct.attempted = True
        if activity and asyncio.current_task().cancelling() == 0:
            self.activity["effect"] = activity.get("effect")
        if intent == "inspect" and (not route or not route.choice):
            return intent, None, None
        if intent in {"ignore", "cancel", "stop", "clarify", "chat"}:
            return intent, None, None
        return intent, route, direct if direct and direct.attempted else None

    async def _predict(self, text: str) -> Prediction:
        if self.delay:
            await asyncio.sleep(self.delay)
        return await self._interpret(text, "speech")

    def _evidence(self) -> tuple:
        if self.state.delegation:
            return ()
        return (
            self.state.reading,
            self.state.creation,
            self.state.task_context(self.desktop.frame),
            self.desktop.frame.surface_seq if self.desktop.frame else None,
            self.desktop.windows,
            self.desktop.shortcut_scope,
            self.desktop.service,
            self.desktop.editor,
            tuple(tuple(sorted(item.items())) for item in self.desktop.controls),
        )

    def _current_view(self, candidate: Candidate) -> bool:
        frame = candidate.frame
        if frame is None:
            return self.desktop.frame is None and candidate.evidence == self._evidence()
        # A game direction carries no predicted point. Its own live board check
        # is still required. All editor/field candidates expire with the image.
        if self.state.delegation == "play":
            return frame.same_surface(self.desktop.frame)
        return frame.same_view(self.desktop.frame) and candidate.evidence == self._evidence()

    def prepare(self, text: str) -> None:
        if self._current and self._current.text == text and self._current_view(self._current):
            return
        self.cancel()
        self._current = Candidate(
            text,
            self.scheduler.start(self.job, self._predict(text)),
            self.desktop.frame,
            self._evidence(),
            time.monotonic(),
        )
        self._current.prediction.add_done_callback(self._current.completed)

    def short_turn(self, text: str) -> bool:
        """An already resolved, single-word input under a current game binding.

        Never await a prediction, grant a lease or execute from the ASR task.
        An edited transcript, interruption or surface change withdraws this hint.
        """
        current = self._current
        frame = self.desktop.frame
        if (
            not current
            or current.text != text
            or len(text) > 8
            or len(text.split()) != 1
            or self.state.delegation != "play"
            or time.monotonic() >= self.state.play_until
            or self.state.clarification
            or not frame
            or not frame.foreground
            or not current.prediction.done()
            or current.prediction.cancelled()
            or current.prediction.exception() is not None
        ):
            return False
        intent, route, _ = current.prediction.result()
        return intent in {"left", "right", "up", "down"} and (
            route is None or route.frame.same_surface(frame)
        )

    async def resolve(self, text: str, source: str) -> tuple[str, WindowRoute | None]:
        intent, route, _ = await self.resolve_turn(text, source)
        return intent, route

    async def resolve_turn(self, text: str, source: str) -> Prediction:
        candidate = self._current
        if source == "speech" and candidate and candidate.text == text:
            if not self._current_view(candidate):
                self.metric("intent_invalidated", 1)
                self.cancel()
                return await self._interpret(text, source)
            self._current = None
            self.metric(
                "intent_prefetch_ms",
                ((candidate.finished or time.monotonic()) - candidate.started) * 1000,
            )
            prediction = await candidate.prediction
            # The view can also change *during* the residual wait at commit.
            # Preserve a stop or abstention. Never reuse stale action candidates.
            if not self._current_view(candidate):
                self.metric("intent_invalidated", 1)
                if prediction[0] in {"ignore", "cancel", "stop", "clarify", "chat"}:
                    return prediction[0], None, None
                return await self._interpret(text, source)
            self.metric("intent_reused", 1)
            return prediction
        self.cancel()
        return await self._interpret(text, source)
