"""A single in-flight, replaceable intent. This service cannot send desktop events."""

import asyncio
import time
from collections.abc import Callable, Coroutine
from contextlib import AbstractContextManager
from copy import deepcopy
from dataclasses import dataclass, field

from ..core.candidates import OperationTable
from ..core.intent import interpret
from ..core.ports import Decisions, Desktop, Metric
from ..core.scope import QUOTED, names_button
from ..core.shortcuts import DirectChoices
from ..core.tracing import identifier, prediction, speculative, wait_for_commit
from ..core.workflows.direct_edits import literals
from ..core.workflows.windows import WindowRoute, supports_paging
from ..domain.context import Conversation, Frame
from ..domain.decisions import Rejected
from .jobs import Jobs

Prediction = tuple[str, WindowRoute | None, DirectChoices | None]


@dataclass(slots=True, repr=False)
class Candidate:
    text: str
    prediction: asyncio.Task[Prediction]
    frame: Frame | None
    evidence: tuple
    started: float
    hypothesis: int = field(default_factory=identifier)
    committed: asyncio.Event = field(default_factory=asyncio.Event)
    finished: float | None = None
    context: tuple | None = None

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
        self.route_applications = False
        self.continuous_windows = False
        self.applications: frozenset[str] = frozenset()
        self._current: Candidate | None = None
        self.prepare_review: Callable[[str], Coroutine[None, None, AbstractContextManager]] | None = None

    def cancel(self) -> None:
        # Once resolve_turn claims a prediction, its awaiting work owns cancellation.
        # Discarding speculative speech must not cancel that committed request.
        if self._current is not None:
            self.metric("prediction_discarded", self._current.hypothesis)
            if self._current.context is None:
                self.scheduler.cancel("intent")
            else:
                self._current.prediction.cancel()
            self._current = None

    async def _interpret(self, text: str, source: str) -> Prediction:
        route = None
        direct = None
        if source in {"speech", "typed"}:
            origin = self.desktop.frame
            if (
                self.route_applications
                and origin
                and origin.app == "com.google.Chrome"
                and origin.target
                and origin.foreground
                and not self.desktop.service
                and not OperationTable.can_prefetch_key(text, origin)
                and not speculative()
                and not self.state.delegation
                and not self.state.clarification
                and not self.state.visible()
            ):
                # The first frame often wins the race against Chrome's web tree.
                # Coalesce discovery before making any intent request.
                await self.desktop.visible_controls(budget=0.42, web_document=True)
                if (
                    not origin.same_surface(self.desktop.frame)
                    or self.desktop.frame.surface_seq > origin.seq
                ):
                    raise Rejected("Window changed before route discovery.")
            elif (
                self.route_applications
                and not speculative()
                and origin
                and origin.target
                and origin.foreground
                and not origin.desktop
                and not origin.document_focus
                and (not origin.controls_incomplete or origin.app != "com.google.Chrome")
                and not self.state.delegation
                and not self.state.visible()
                and not self.desktop.controls
                and not self.desktop.shortcut_scope
                and not OperationTable.can_prefetch_key(text, origin)
                and (
                    self.state.task_window == origin.target
                    or (not self.state.task_window and literals(text))
                )
            ):
                # An animated field can invalidate the last scan during ASR.
                # A literal may also be the first command in an open form.
                await self.desktop.visible_controls(
                    budget=0.9 if literals(text) else 0.32,
                    route_only=origin.app != "com.google.Chrome",
                )
                if (
                    not origin.same_surface(self.desktop.frame)
                    or self.desktop.frame.surface_seq > origin.seq
                ):
                    raise Rejected("The target changed during control discovery.")
            route = WindowRoute.snapshot(
                self.desktop.frame, self.desktop.windows, self.state.task_window
            )
            if route:
                route.recall(self.state.subject)
                if last := self.state.unresolved_read:
                    if route.entries == last[1] and time.monotonic() < last[2]:
                        route.previous_read = last[0]
                if (
                    (self.route_applications or self.continuous_windows)
                    and not self.state.clarification
                    and not self.state.delegation
                ):
                    route.nominate(self.desktop.controls)
                    route.web_navigation = supports_paging(self.desktop)
                    if route.focused_document:
                        selection = self.state.selection
                        if selection and selection.current(route.frame):
                            route.selection = selection
                            self.metric("selection_offered", 1)
                        if not self.state.clarification and not self.state.insertion:
                            route.offer_literals(text)
                        route.read_available = bool(
                            self.state.screen_answer and self.state.screen_answer.resolve(route.frame)
                        )
                        move = self.state.viewport
                        if move and move.current(route.frame):
                            route.prior_move = move
            if self.route_applications and not self.state.delegation and not self.state.visible():
                direct = DirectChoices.snapshot(
                    text,
                    self.desktop.frame,
                    self.applications,
                    self.desktop.controls,
                    scope=self.desktop.shortcut_scope,
                    service=self.desktop.service,
                    editor=self.desktop.editor,
                    edits=self.state.insertion is None,
                )
                if (
                    route
                    and route.web_navigation
                    and route.linked_content
                    and direct
                    and not (direct.table or direct.menu or direct.button or direct.editor_destination)
                ):
                    # Active web links have their own navigation route. A
                    # separate application menu adds no evidence for this view.
                    direct = None
                if route and route.focused_document and direct:
                    table = direct.table
                    # A confirmed native document already supplies a more
                    # specific edit menu. Keep genuine named controls separate.
                    scoped_editor = route.frame.document_focus and (route.passage or route.selection)
                    named = (
                        direct.button
                        or direct.editor_destination
                        or direct.menu
                        or table
                        and not scoped_editor
                        and (
                            table.fields
                            or table.scope
                            or table.tab_origin
                            or table.passages
                            and (QUOTED.search(text) or table.coordinated)
                        )
                    )
                    if named:
                        # One eligible named edit already has its own choice set.
                        route.focused_document = False
                    else:
                        # An unquoted token is not evidence that this is an
                        # edit. Do not also vote on unbound Tab or launch menus.
                        direct = None
                if self.state.clarification and direct:
                    # Only optimize a complete new edit with its own live review.
                    if not direct.table or not direct.table.passages:
                        direct = None
                    else:
                        direct.apps = {}
                        direct.button = None
        if direct and direct.table and direct.table.fields:
            if speculative() and any(not names_button(text, f.label) for f in direct.table.fields):
                # Never disclose inferred labels for a provisional utterance.
                await wait_for_commit()
            self.metric("field_menu", len(direct.table.fields))
        revision = self.desktop.control_revision
        paint = self.desktop.image_revision
        preparation = None
        if (
            self.prepare_review
            and direct
            and (direct.button or direct.menu)
            and not direct.table
            and not direct.frame.controls_incomplete
            # Leave tiny frames and structured field decisions on their ordinary paths.
            and 64 * 1024 <= len(direct.frame.image) <= 3_000_000
        ):
            preparation = self.scheduler.speculate(self.prepare_review(direct.frame.image))
            self.metric("review_image_started", 1)
        try:
            intent = await interpret(
                self.models,
                self.state,
                text,
                source,
                continuous=self.route_applications
                or bool(route and self.continuous_windows and not self.applications),
                windows=route,
                direct=direct,
                non_editing_page=(
                    self.desktop.service == "other"
                    and self.desktop.frame is not None
                    and self.desktop.frame.foreground
                    and not self.desktop.editor
                    and not any(item["role"].endswith("Field") for item in self.desktop.controls)
                ),
            )
        finally:
            # No wait on the critical path. Jobs observes failures and retires cancellation.
            if preparation and not preparation.done():
                preparation.cancel()
        if (
            preparation
            and not preparation.cancelled()
            and preparation.done()
            and not preparation.exception()
            and intent == "command"
            and direct
            and direct.attempted
            and direct.frame.same_view(self.desktop.frame)
            and paint == self.desktop.image_revision
            and revision == self.desktop.control_revision
        ):
            direct.prepared_review = preparation.result()
        if intent in {"ignore", "cancel", "stop", "clarify"}:
            return intent, None, None
        if direct and direct.attempted and direct.table and direct.table.pending_focus:
            if direct.action:
                direct.focus_revision = revision
            else:
                direct.table = None
        return intent, route, direct if direct and direct.attempted else None

    async def _predict(
        self, text: str, hypothesis: int, gate: asyncio.Event, *, delay: bool
    ) -> Prediction:
        if delay and self.delay:
            try:
                async with asyncio.timeout(self.delay):
                    await gate.wait()
            except TimeoutError:
                pass
        with prediction(hypothesis, gate):
            self.metric("prediction_started", hypothesis)
            return await self._interpret(text, "speech")

    def _evidence(self) -> tuple:
        if self.state.delegation:
            return ()
        return (
            self.desktop.windows,
            self.desktop.image_revision,
            self.desktop.control_revision,
            self.desktop.shortcut_scope,
            self.desktop.service,
            self.desktop.editor,
            # Choice indices already resolved to local identities. Retain
            # every property and the window order, not AX traversal order.
            tuple(
                tuple(sorted(item.items()))
                for item in sorted(self.desktop.controls, key=lambda c: c.get("id", ""))
            ),
        )

    def _context(self) -> tuple:
        state = self.state
        return (
            state.memory,
            state.task_window,
            state.subject,
            state.unresolved_read,
            state.viewport,
            state.selection,
            state.screen_answer,
            state.delegation,
            state.play_until,
            state.visible(),
            state.clarification,
            state.insertion,
            self.route_applications,
            self.applications,
        )

    def preview(self, text: str) -> Candidate:
        """Private to the hold until an interrupt transfers ownership to the new turn."""
        index, gate = identifier(), asyncio.Event()
        candidate = Candidate(
            text,
            self.scheduler.speculate(self._predict(text, index, gate, delay=False)),
            self.desktop.frame,
            self._evidence(),
            time.monotonic(),
            hypothesis=index,
            committed=gate,
            context=deepcopy(self._context()),
        )
        candidate.prediction.add_done_callback(candidate.completed)
        return candidate

    def adopt(self, candidate: Candidate) -> None:
        self.cancel()
        self._current = candidate

    def _current_view(self, candidate: Candidate) -> bool:
        if candidate.context is not None and candidate.context != self._context():
            return False
        frame = candidate.frame
        if frame is None:
            return self.desktop.frame is None
        # A game direction carries no predicted point. Its own live board check
        # is still required. Only a resolved, non-coordinate document choice
        # can survive a new paint under the same native focus generation.
        current = self.desktop.frame
        if not frame.same_surface(current) or current.surface_seq > frame.seq:
            return False
        if self.state.delegation == "play":
            return True
        task = candidate.prediction
        if (
            frame.same_document(current)
            and task.done()
            and not task.cancelled()
            and task.exception() is None
        ):
            intent, route, direct = task.result()
            if (
                intent == "command"
                and not direct
                and route
                and route.document_intent
                and route.document_intent != "select_read"
                and route.entries == self.desktop.windows
                and route.frame.same_document(current)
            ):
                return True
        return frame.same_view(current) and candidate.evidence == self._evidence()

    def prepare(self, text: str) -> None:
        if self._current and self._current.text == text and self._current_view(self._current):
            self.metric("prediction_merged", 1)
            return
        self.cancel()
        index, gate = identifier(), asyncio.Event()
        self._current = Candidate(
            text,
            self.scheduler.start("intent", self._predict(text, index, gate, delay=True)),
            self.desktop.frame,
            self._evidence(),
            time.monotonic(),
            hypothesis=index,
            committed=gate,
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
            or not self._current_view(current)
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
            if not self._current_view(candidate) or (
                candidate.context is not None
                and candidate.prediction.done()
                and (candidate.prediction.cancelled() or candidate.prediction.exception() is not None)
            ):
                self.metric("intent_invalidated", 1)
                self.metric("prediction_evidence", candidate.hypothesis)
                self.cancel()
                return await self._interpret(text, source)
            self._current = None
            self.metric("prediction_claimed", candidate.hypothesis)
            candidate.committed.set()
            self.metric(
                "intent_prefetch_ms",
                ((candidate.finished or time.monotonic()) - candidate.started) * 1000,
            )
            prediction = await candidate.prediction
            # The view can also change *during* the residual wait at commit.
            # Preserve a stop or abstention. Never reuse stale action candidates.
            if not self._current_view(candidate):
                self.metric("intent_invalidated", 1)
                self.metric("prediction_late_change", candidate.hypothesis)
                if prediction[0] in {"ignore", "cancel", "stop", "clarify"}:
                    return prediction[0], None, None
                return await self._interpret(text, source)
            self.metric("intent_reused", 1)
            return prediction
        if candidate:
            self.metric("prediction_mismatch", candidate.hypothesis)
        self.cancel()
        return await self._interpret(text, source)
