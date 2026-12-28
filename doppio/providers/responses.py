"""Streaming Responses adapter. Release only fully validated terminal plans."""

import asyncio
import json
import time
from collections.abc import Callable

from pydantic import TypeAdapter, ValidationError

from ..config import Reasoner
from ..core.tracing import timed
from ..domain.actions import OutcomeOutline, Plan, Point, RecallPlan, WorkflowPlan
from ..domain.annotations import PointerObservation
from ..domain.decisions import InvalidPlan, ProviderUnavailable, Rejected
from . import prompts
from .http import JsonProvider
from .vision import TextDetail, target_detail

READ_RESPONSE = TypeAdapter(Plan | RecallPlan)


async def events(stream):
    """SSE framing. Never yield an incomplete event at EOF."""
    data = []
    size = 0
    async for raw in stream:
        line = raw.decode().rstrip("\r\n")
        if not line:
            if data:
                value = "\n".join(data)
                data.clear()
                size = 0
                if value == "[DONE]":
                    break
                yield json.loads(value)
        elif line.startswith("data:"):
            size += len(raw)
            if size > 2_097_152:
                raise Rejected("Provider event too large")
            data.append(line[5:].lstrip(" "))


async def response_text(stream, first: Callable[[], None]) -> str:
    parts = []
    size = 0
    async for event in events(stream):
        match event["type"]:
            case "response.output_text.delta":
                if not parts:
                    first()
                size += len(event["delta"])
                if size > 65536:
                    raise Rejected("Plan too large")
                parts.append(event["delta"])
            case "response.completed":
                if not parts or event.get("response", {}).get("status") != "completed":
                    raise Rejected("Incomplete response")
                return "".join(parts)
            case "response.failed" | "error":
                # A successful HTTP handshake can still end in a server failure.
                # Trust only the structured code and discard all partial output.
                match event:
                    case {"type": "response.failed", "response": {"error": {"code": "server_error"}}} | {
                        "type": "error",
                        "code": "server_error",
                    }:
                        raise ProviderUnavailable("Reasoning provider server error")
                raise Rejected("Reasoning failed or refused")
            case "response.incomplete" | "response.refusal.delta" | "response.refusal.done":
                raise Rejected("Reasoning failed or refused")
    raise Rejected("Interrupted model stream")


class Responses(JsonProvider[Reasoner]):
    async def locate_word(self, request: str, step: str, detail: TextDetail) -> Point | None:
        evidence = {"request": request, "step": step, "anchor": detail.local_anchor()}
        result = await self._json(
            prompts.LOCATE_WORD,
            "Return the target as JSON.\n" + json.dumps(evidence, ensure_ascii=False),
            detail.image,
            "png",
            "none",
        )
        try:
            value = json.loads(result)
            if isinstance(value, dict) and value.keys() == {"unchanged"} and value["unchanged"] is True:
                return None
            point = detail.project(Point.model_validate(value))
        except ValueError:
            point = None
        if point is None:
            raise Rejected("I couldn't identify the word in the editor. No click was sent.")
        return point

    async def read_insertion(self, comparison: str) -> str | None:
        """Blind transcription. No expected text, screen history, or model actions."""
        result = await self._json(
            prompts.READ_INSERTION,
            "Return only the JSON edit readback.",
            comparison,
            "jpg",
            "none",
        )
        try:
            data = json.loads(result)
        except ValueError:
            return None
        if not isinstance(data, dict) or data.keys() != {"added"}:
            return None
        added = data["added"]
        if isinstance(added, str) and 1 <= len(added) <= 1000:
            return added
        return None

    async def extract_memory(self, state: dict) -> str:
        return await self._json(
            prompts.MEMORY_EXTRACTION, json.dumps(state, ensure_ascii=False), "", "jpg", "none"
        )

    async def outline(self, spec: dict, image: str) -> OutcomeOutline:
        raw = await self._json(
            prompts.OUTLINE,
            "Return only the requested results as JSON.\n" + json.dumps(spec, ensure_ascii=False),
            image,
            "jpg",
            "none",
        )
        try:
            return OutcomeOutline.model_validate_json(raw)
        except ValidationError:
            raise Rejected("The requested results could not be identified.") from None

    async def interpret_turn(self, state: dict) -> str:
        instructions = prompts.intent_turn(state)
        if state.get("correct_intent_format"):
            instructions += (
                "\nThe previous response failed format validation. Nothing ran. "
                "Return JSON with a single operation or a lossless intents list. "
                "Omit unsupported fields. If uncertain request clarification."
            )
        return await self._json(instructions, json.dumps(state, ensure_ascii=False), "", "jpg", "none")

    async def resolve(self, state: dict, questions: dict, image: str, fmt: str) -> dict[str, str]:
        """Reason independently over a closed set. No new tools or action arguments."""
        request = "Return the selected criterion keys as a JSON object.\n" + json.dumps(
            {"evidence": state, "questions": questions}, ensure_ascii=False
        )
        routing = bool(
            not image
            and state.get("pending_question")
            and questions
            and questions.keys() <= {"intent", "composition"}
        )
        if routing:
            choices = {key: list(q["criteria"]) for key, q in questions.items()}
            request += "\nRequired keys and their only allowed values: " + json.dumps(choices)
        result = await self._json(prompts.RESOLVE, request, image, fmt, "none")
        try:
            votes = json.loads(result)
        except ValueError:
            votes = None
        # Only repair an empty or wholly unusable text routing response. Never
        # reroll a valid vote, including a veto, disputed action or safety check.
        if routing and (
            votes is None
            or isinstance(votes, dict)
            and votes.keys() <= questions.keys()
            and not any(isinstance(v, str) and v in questions[k]["criteria"] for k, v in votes.items())
        ):
            async with asyncio.timeout(4):
                corrected = await self._json(
                    prompts.RESOLVE,
                    request + "\nInvalid format. Output exactly one flat JSON object.",
                    "",
                    fmt,
                    "none",
                )
            try:
                votes = json.loads(corrected)
            except ValueError:
                votes = None
        if not isinstance(votes, dict):
            raise Rejected("Reasoning returned an invalid decision.")
        return votes

    async def reason(self, state: dict, image: str = "", *, mode="mac", fmt="jpg", effort=None) -> Plan:
        request = "Return the next step as JSON.\n"
        if mode == "guide" and state.get("reply_only") and state.get("correct_reply_format"):
            request = (
                "Return only a JSON object. The user's formatting or length request applies "
                "to the value of say, never to the JSON envelope. Even a short acknowledgment "
                'requires {"alternatives":[{"op":"done"}],"say":"<answer>","more":false}. '
                "Replace <answer> with the actual reply. No extra keys or lookup.\n"
            )
        if state.get("correct_plan_format"):
            request += (
                "The last response failed format validation. Nothing from it ran. Return one "
                "valid action in alternatives with only its documented arguments. Use the "
                "listed operations and key names. Keep memory brief. Do not repeat earlier "
                "inputs. For a missing target or detail use exactly "
                '{"alternatives":[{"op":"ask"}],"say":"<question>","memory":"","more":false}. '
                "Only op belongs inside ask. Replace <question> with the actual question.\n"
            )
        result = await self._json(
            prompts.instructions(mode, state),
            request
            + json.dumps(
                state, ensure_ascii=False, separators=(",", ":") if state.get("reply_only") else None
            ),
            image,
            fmt,
            effort,
        )
        try:
            if mode == "guide" and state.get("reply_only") and state.get("recall_available"):
                return READ_RESPONSE.validate_json(result)
            return Plan.model_validate_json(result)
        except ValidationError as exc:
            # Only examine the second schema for an explicit lookup. A malformed
            # or unoffered query cannot fall through to ordinary plan correction.
            if mode == "mac" and any(
                error["loc"] == ("workflow_query",) for error in exc.errors(include_input=False)
            ):
                try:
                    lookup = WorkflowPlan.model_validate_json(result)
                except ValidationError:
                    raise Rejected("Invalid workflow lookup.") from None
                if lookup.workflow_query not in state.get("workflow_choices", ()):
                    raise Rejected("Workflow lookup is unavailable.") from None
                return lookup
            # Never expose or replay the invalid model output.
            self.metric("invalid_plan", 1)
            raise InvalidPlan("The completed response did not match the action format.") from None

    async def inspect_pointer(
        self, evidence: dict, image: str, point: tuple[float, float]
    ) -> PointerObservation:
        # A fresh request, with no planner memory or reply. It can only report
        # what is under the mark. An ambiguous position cannot be auto-corrected.
        pair, fmt = await asyncio.to_thread(target_detail, image, point)
        result = await self._json(
            prompts.INSPECT_POINTER,
            "Return the inspection as JSON.\n" + json.dumps(evidence, ensure_ascii=False),
            pair,
            fmt,
            self.endpoint.effort,
        )
        return PointerObservation.model_validate_json(result)

    @timed("reasoning")
    async def _json(self, instructions: str, text: str, image: str, fmt: str, effort: str | None) -> str:
        cfg = self.endpoint
        content = [
            {
                "type": "input_text",
                "text": text,
            }
        ]
        if image:
            content.append(
                {
                    "type": "input_image",
                    "image_url": f"data:image/{'jpeg' if fmt == 'jpg' else fmt};base64,{image}",
                    "detail": "high",
                }
            )
        payload = {
            "model": cfg.model,
            "store": False,
            "stream": True,
            "instructions": instructions,
            "reasoning": {
                "effort": effort if effort in ("none", "low", "medium", "high") else cfg.effort
            },
            "text": {"format": {"type": "json_object"}},
            "input": [{"role": "user", "content": content}],
        }
        self.metric("reasoning_visual" if image else "reasoning_structured", 1)
        start = time.monotonic()

        def first():
            self.metric("first_delta_ms", (time.monotonic() - start) * 1000)

        async with self.post("responses", payload) as response:
            result = await response_text(response.content, first)
        self.metric("reasoning_ms", (time.monotonic() - start) * 1000)
        return result
