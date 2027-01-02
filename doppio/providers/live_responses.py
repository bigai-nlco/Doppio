"""Streaming Responses adapter for terminal replies and bounded action proposals."""

import asyncio
import json
import time
from collections.abc import Callable

from pydantic import Field, ValidationError

from ..domain.actions import Plan, Point
from ..domain.annotations import PointerObservation
from ..domain.decisions import InvalidInspection, InvalidPlan, Rejected
from ..domain.schema import Strict
from ..inference import current_trace, measured, model_call
from . import live_prompts as prompts
from .responses import Responses as ResponsesClient
from .responses import events
from .sequence import PlanDecoder, validation_issue
from .vision import TextDetail, target_detail


async def response_text(
    stream, first: Callable[[], None], delta: Callable[[str], None] | None = None
) -> str:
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
                if delta:
                    delta(event["delta"])
            case "response.completed":
                if not parts or event.get("response", {}).get("status") != "completed":
                    raise Rejected("Incomplete response")
                return "".join(parts)
            case "response.incomplete" | "response.failed" | "error" | "response.refusal.delta":
                raise Rejected("Reasoning failed or refused")
    raise Rejected("Interrupted model stream")


class _ChatReply(Strict):
    reply: str = Field(min_length=1, max_length=500)


class _Question(Strict):
    question: str = Field(min_length=1, max_length=500)


class Responses(ResponsesClient):
    @measured("reasoning", "inspect")
    async def inspect(self, state: dict, image: str, *, effort: str | None = None) -> str:
        result = await self._json(
            prompts.REFERENCE if state.get("reference_request") else prompts.INSPECT,
            (
                'Use exactly {"reply":"<plain visual description>"} with no other fields.\n'
                if state.get("correct_reply_format")
                else "Return JSON.\n"
            )
            + json.dumps(state, ensure_ascii=False),
            image,
            "jpg",
            effort,
        )
        try:
            reply = _ChatReply.model_validate_json(result).reply.strip()
        except ValidationError:
            raise InvalidInspection("Invalid inspection reply.") from None
        if not reply:
            raise InvalidInspection("Empty inspection reply.")
        return reply

    @measured("reasoning", "clarify")
    async def clarify(self, state: dict) -> str:
        result = await self._json(
            prompts.CLARIFY, "Return JSON.\n" + json.dumps(state, ensure_ascii=False), "", "jpg", "none"
        )
        try:
            question = _Question.model_validate_json(result).question.strip()
        except ValidationError:
            raise Rejected("Invalid clarification question.") from None
        if not question:
            raise Rejected("Empty clarification question.")
        return question

    async def chat(self, state: dict, *, effort: str | None = None) -> str:
        answer = await self._chat_reply(state, effort, False)
        if answer is None:
            # Never feed invalid output back. A new text-only generation
            # still needs independent review. No transport or refusal retry.
            self.metric("reply_format_retry", 1)
            answer = await self._chat_reply(state, effort, True)
        if not answer:
            raise Rejected("Invalid conversation reply.")
        return answer

    @measured("reasoning", "chat")
    async def _chat_reply(self, state, effort, correct):
        prompt = (
            "Return only a valid JSON object with one short string field named reply. "
            "No markdown, action lists or other keys.\n"
            if correct
            else "Return the reply as JSON.\n"
        )
        result = await self._json(
            prompts.CHAT,
            prompt + json.dumps(state, ensure_ascii=False),
            "",
            "jpg",
            effort,
        )
        try:
            reply = _ChatReply.model_validate_json(result).reply.strip()
        except ValidationError:
            return None
        if not reply:
            raise Rejected("Empty conversation reply.")
        return reply

    @measured("reasoning", "locate_word")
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

    @measured("reasoning", "read_insertion")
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

    @measured("reasoning", "resolve")
    async def resolve(self, state: dict, questions: dict, image: str, fmt: str) -> dict[str, str]:
        """Reason independently over a closed set. No new tools or action arguments."""
        output = (
            "Output ONLY this JSON shape, replacing each ? with its own allowed option: "
            + json.dumps(dict.fromkeys(questions, "?"))
        )
        if len(questions) == 1:
            key, item = next(iter(questions.items()))
            if 1 <= len(item["criteria"]) <= 8:
                output = "Return exactly one of these complete JSON objects, unchanged:\n" + "\n".join(
                    json.dumps({key: choice}, ensure_ascii=False) for choice in item["criteria"]
                )
        result = await self._json(
            prompts.RESOLVE,
            "Return exactly one flat JSON object with the following required keys. Each value "
            "must be one of the listed strings for that key. Never copy keys from evidence or "
            "repeat already resolved choices.\n"
            + json.dumps(
                {name: list(item["criteria"]) for name, item in questions.items()}, ensure_ascii=False
            )
            + "\n"
            + json.dumps({"evidence": state, "questions": questions}, ensure_ascii=False)
            + "\n"
            + output,
            image,
            fmt,
            "none",
            choices={name: list(item["criteria"]) for name, item in questions.items()},
        )
        try:
            return json.loads(result)
        except ValueError:
            raise Rejected("Reasoning returned an invalid decision.") from None

    async def stream_plans(self, state, image, emit, *, effort=None):
        with model_call("reasoning", "plan") as detail:
            trace = current_trace()
            decoder = PlanDecoder(state, emit, trace.counts.total() if trace else 0)
            later = []
            if "keys" in state["available_ops"] and state.get("native_item_scope"):
                later.append("gesture")
            if "create_folder" in state["available_ops"]:
                later.append("open_created")
            if set(state["available_ops"]) & {"search", "press", "scroll", "click"}:
                later.extend(["link", "scroll_view", "read"])
            request = (
                "Return the JSON route for the remaining request. Use one step for a single "
                "gesture. For a compound task include ALL requested navigation now across screens "
                "in order. An unseen destination does not prevent a deferred link by name, "
                "relative scroll or requested read. Stop before a step whose intent depends on new "
                "information. Only steps[0] is a Plan. "
                "A final read is valid only if the proposed steps suffice to reveal the requested "
                "information. Omit read for unobserved forms, unfinished tasks or reply=false."
            )
            try:
                await self._json(
                    prompts.stream_instructions(state),
                    json.dumps(state | {"deferred_ops": later}, ensure_ascii=False) + "\n" + request,
                    image,
                    "jpg",
                    effort,
                    delta=decoder.feed,
                )
                plan = decoder.finish()
                if decoder.normalized:
                    self.metric("plan_envelope_normalized", 1)
            except InvalidPlan:
                self.metric("plan_invalid_" + decoder.issue, 1)
                self.metric("plan_invalid_index", len(decoder.rows) + 1)
                if detail is not None:
                    detail["validation"] = [
                        {"path": ["steps", len(decoder.rows)], "type": decoder.issue}
                    ]
                self.metric("invalid_plan", 1)
                raise
            if detail is not None:
                detail["result"] = plan

    async def reason(self, state: dict, image: str = "", *, mode="mac", fmt="jpg", effort=None) -> Plan:
        with model_call(
            "reasoning", "correction" if state.get("correct_plan_format") else "plan"
        ) as detail:
            request = "Return the next step as JSON.\n"
            if state.get("correct_plan_format"):
                request += (
                    "The unissued part failed format validation. Preserve any already verified progress in navigation_progress and recent_operations. Return one "
                    "valid action in alternatives with only its documented arguments. Use the "
                    "listed operations and key names. Keep memory brief. Do not repeat earlier "
                    "inputs. Use ask if a necessary detail is missing.\n"
                )
            result = await self._json(
                prompts.instructions(mode, state),
                request + json.dumps(state, ensure_ascii=False),
                image,
                fmt,
                effort,
            )
            try:
                plan = Plan.model_validate_json(result)
            except ValidationError as error:
                issue = validation_issue(error)
                self.metric("plan_invalid_" + issue, 1)
                if detail is not None:
                    detail["validation"] = [{"path": ["plan"], "type": issue}]
                # Never expose or replay the invalid model output.
                self.metric("invalid_plan", 1)
                raise InvalidPlan("The completed response did not match the action format.") from None
            if detail is not None:
                detail["result"] = plan
            return plan

    @measured("reasoning", "inspect_pointer")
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

    async def _json(
        self,
        instructions: str,
        text: str,
        image: str,
        fmt: str,
        effort: str | None,
        *,
        delta=None,
        choices: dict[str, list[str]] | None = None,
    ) -> str:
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
        if choices:
            # Only closed-set decisions have a schema. Plans retain their
            # incremental decoder and the local reviewer still checks every vote.
            payload["text"]["format"] = {
                "type": "json_schema",
                "name": "decision",
                "strict": True,
                "schema": {
                    "type": "object",
                    "additionalProperties": False,
                    "properties": {
                        key: {"type": "string", "enum": values} for key, values in choices.items()
                    },
                    "required": list(choices),
                },
            }
        start = time.monotonic()

        def first():
            self.metric("first_delta_ms", (time.monotonic() - start) * 1000)

        async with self.post("responses", payload) as response:
            result = await response_text(response.content, first, delta)
        self.metric("reasoning_ms", (time.monotonic() - start) * 1000)
        return result
