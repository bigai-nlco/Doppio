"""Connection pools per provider role, bounded response buffers and request lifetimes."""

import asyncio
import json
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass
from typing import Generic, TypeVar

import aiohttp

from ..config import Endpoint
from ..core.ports import Metric
from ..domain.decisions import ProviderUnavailable, Rejected


def checked(response: aiohttp.ClientResponse) -> None:
    if response.status != 200:
        raise Rejected(f"Provider HTTP {response.status}")


async def reject_redirect(session, context, params):
    raise Rejected("Model redirect refused")


def connection() -> aiohttp.ClientSession:
    """Connect directly to the endpoint from the selected model configuration."""
    trace = aiohttp.TraceConfig()
    trace.on_request_redirect.append(reject_redirect)
    return aiohttp.ClientSession(
        trust_env=False,
        connector=aiohttp.TCPConnector(limit=4, keepalive_timeout=45),
        timeout=aiohttp.ClientTimeout(total=None, sock_connect=5),
        read_bufsize=256 * 1024,
        trace_configs=[trace],
        cookie_jar=aiohttp.DummyCookieJar(),
    )


async def read_json(response: aiohttp.ClientResponse, limit: int = 1024 * 1024) -> dict:
    """Enforce the decoded byte limit even for chunked or compressed responses."""
    body = bytearray()
    async for block in response.content.iter_chunked(16384):
        body.extend(block)
        if len(body) > limit:
            raise Rejected("Provider response too large")
    value = json.loads(body)
    if not isinstance(value, dict):
        raise Rejected("Expected provider JSON object")
    return value


async def check_model_response(response: aiohttp.ClientResponse, *, reasoning: bool) -> None:
    """Report known categories only. A gateway may echo credentials or request data."""
    if response.status == 200:
        return
    role = "Reasoning" if reasoning else "Decision"
    message = f"{role} provider HTTP {response.status}"
    if response.status in {400, 402, 403, 429}:
        try:
            async with asyncio.timeout(0.25):
                error = (await read_json(response, limit=16384)).get("error")
        except (Rejected, ValueError, TimeoutError, aiohttp.ClientError, RecursionError):
            error = None
        if isinstance(error, dict):
            codes = (error.get("code"), error.get("type"))
            if any(
                c in ("insufficient_quota", "billing_hard_limit_reached", "budget_exceeded")
                for c in codes
            ):
                message += " · provider reported a quota or spending limit"
            elif response.status == 400:
                detail = error.get("message")
                lower = detail.lower() if isinstance(detail, str) else ""
                if (
                    "json_object" in lower
                    and "input" in lower
                    and ("must" in lower or "required" in lower)
                ):
                    message += " · JSON input requirement"
                else:
                    message += " · request rejected"
    if 500 <= response.status < 600:
        raise ProviderUnavailable(message)
    raise Rejected(message)


E = TypeVar("E", bound=Endpoint)


@dataclass(slots=True)
class JsonProvider(Generic[E]):
    """Common HTTP policy for authenticated, deadline-bound inference calls."""

    http: aiohttp.ClientSession
    endpoint: E
    timeout: float
    metric: Metric

    @asynccontextmanager
    async def post(
        self,
        path: str,
        body: dict,
        extra_headers: dict[str, str] | None = None,
        *,
        deadline_s: float | None = None,
    ) -> AsyncIterator[aiohttp.ClientResponse]:
        headers = {**(extra_headers or {}), **self.endpoint.headers()}
        role = "reasoning" if path == "responses" else "decision"
        self.metric(role + "_submitted", 1)
        async with (
            asyncio.timeout(self.timeout if deadline_s is None else deadline_s),
            self.http.post(
                self.endpoint.url(path), json=body, headers=headers, allow_redirects=False
            ) as response,
        ):
            await check_model_response(response, reasoning=path == "responses")
            yield response
