"""Provider composition. One gateway per process and reusable sockets per role."""

import asyncio
from contextlib import AsyncExitStack
from dataclasses import replace

import aiohttp

from ..config import SERVICES, Config
from ..core.ports import Decisions, Metric
from ..core.selection import select
from ..domain.actions import Action, Overlay, Plan
from ..domain.decisions import Rejected
from .choices import Abstained, Choices
from .detector import Detector
from .http import connection
from .responses import Responses
from .vision import review_point


class Models:
    responses_type = Responses

    def __init__(self, config: Config, metric: Metric = lambda name, ms: None):
        self.config = config
        self.metric = metric
        self.pool = {}
        self._request_index = 0
        self.detector = Detector(config.asr)
        self._stack: AsyncExitStack | None = None
        self._reasoning: Responses
        self._decision: Choices

    def _record(self, name: str, ms: float) -> None:
        self.metric(name, ms)

    async def __aenter__(self):
        if self._stack is not None:
            raise RuntimeError("Model gateway already running")
        cfg = self.config
        async with AsyncExitStack() as lifetime:
            lifetime.push_async_callback(self.detector.close)
            for role in SERVICES:
                self.pool[role] = await lifetime.enter_async_context(connection())
            self._reasoning = self.responses_type(
                self.pool["reasoning"], cfg.reasoning, cfg.runtime.reasoning_timeout_s, self._record
            )
            self._decision = Choices(
                self.pool["decision"],
                cfg.decision,
                cfg.runtime.decision_timeout_s,
                self._record,
                cfg.runtime.min_probability,
                visual_timeout=cfg.runtime.visual_decision_timeout_s,
            )
            self._stack = lifetime.pop_all()
        return self

    async def __aexit__(self, *args):
        if self._stack:
            await self._stack.aclose()
            self._stack = None
            self.pool.clear()

    async def ask(
        self, state: dict, questions: dict, image: str = "", fmt: str = "jpg"
    ) -> dict[str, str]:
        self._request_index += 1
        self.metric("request_index", self._request_index)
        return await self._decision.ask(state, questions, image, fmt)

    async def inspect(self, state: dict, image: str, *, effort: str | None = None) -> str:
        return await self._reasoning.inspect(state, image, effort=effort)

    async def clarify(self, state: dict) -> str:
        return await self._reasoning.clarify(state)

    async def chat(self, state: dict, *, effort: str | None = None) -> str:
        return await self._reasoning.chat(state, effort=effort)

    async def reason(
        self,
        state: dict,
        image: str = "",
        *,
        mode: str = "mac",
        fmt: str = "jpg",
        effort: str | None = None,
    ) -> Plan:
        return await self._reasoning.reason(state, image, mode=mode, fmt=fmt, effort=effort)

    async def read_insertion(self, comparison: str) -> str | None:
        return await self._reasoning.read_insertion(comparison)

    async def choose_edit(self, state: dict, questions: dict) -> dict[str, str] | None:
        """A miss delegates straight to full reasoning, never another speculative call."""
        chooser = replace(
            self._decision, threshold=max(0.90, self._decision.threshold), escalate_optional=True
        )
        try:
            async with asyncio.timeout(0.7):
                return await chooser.ask(state, questions)
        except Abstained as miss:
            # A removal carries no replacement text. All other votes are
            # required and must individually exceed the high threshold.
            if miss.decided.get("operation") == "erase" and questions.keys() - miss.decided.keys() == {
                "literal"
            }:
                return miss.decided
            self.metric("edit_uncertain", 1)
            for key in ("ordinary", "field", "literal", "operation"):
                if key in questions and key not in miss.decided:
                    self.metric(key + "_abstention", 1)
            return None
        except TimeoutError:
            self.metric("edit_timeout", 1)
            return None
        except (aiohttp.ClientError, Rejected, ValueError, TypeError, KeyError):
            self.metric("edit_unavailable", 1)
            return None

    async def select(
        self,
        plan: Plan,
        state: dict,
        image: str = "",
        fmt: str = "jpg",
        *,
        reviewer: Decisions | None = None,
        review=select,
    ) -> Action:
        candidate = plan.alternatives[0]
        observation = None
        if image and len(plan.alternatives) == 1 and isinstance(candidate, Overlay):
            point = review_point(candidate)
            if point is not None:
                observation = await self._reasoning.inspect_pointer(
                    {
                        "app": state.get("app"),
                        "request": state["current_request"],
                        "proposed_labels": [m.text for m in candidate.marks if m.text],
                    },
                    image,
                    point,
                )
        return await review(reviewer or self, plan, state, image, fmt, observation=observation)
