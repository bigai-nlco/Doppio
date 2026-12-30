"""Streaming Responses adapter. Release only fully validated terminal plans."""

import asyncio
import json
import re
import time
from collections.abc import Callable
from functools import lru_cache

from pydantic import TypeAdapter, ValidationError

from ..config import Reasoner
from ..core.tracing import timed
from ..domain.actions import Action, ActionSequence, Plan, Point
from ..domain.annotations import PointerObservation
from ..domain.decisions import InvalidPlan, Rejected
from . import prompts
from .http import JsonProvider
from .vision import TextDetail, target_detail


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


_ACTION = TypeAdapter(Action)
_START = re.compile(r'^\s*\{\s*"actions"\s*:\s*\[')


def _unique(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("Duplicate member")
        result[key] = value
    return result


class ActionDecoder:
    """Release only complete, independently typed objects from the ordered actions prefix."""

    def __init__(self, operations: set[str], emit: Callable[[Action], None]):
        self.operations = operations
        self.publish = emit
        self.buffer = ""
        self.started = self.closed = False
        self.items: list[Action] = []
        self.reader = json.JSONDecoder(object_pairs_hook=_unique)

    def feed(self, chunk: str):
        if self.closed:
            return
        self.buffer += chunk
        if not self.started:
            if not (start := _START.match(self.buffer)):
                return
            self.started = True
            self.buffer = self.buffer[start.end() :]
        while self.buffer:
            data = self.buffer.lstrip()
            if self.items:
                if data.startswith("]"):
                    self.closed = True
                    return
                if not data.startswith(","):
                    return
                data = data[1:].lstrip()
            if not data.startswith("{") or "}" not in data:
                return
            try:
                raw, end = self.reader.raw_decode(data)
                item = _ACTION.validate_python(raw)
                if item.op not in self.operations:
                    raise ValueError()
                # Validate the prefix before exposure. Never treat a trailing
                # operation as a correction to one that has already escaped.
                ActionSequence(actions=[*self.items, item], say="pending" if item.op == "ask" else "")
            except json.JSONDecodeError:
                return
            except (ValueError, RecursionError):
                raise InvalidPlan("Invalid streamed operation.") from None
            self.items.append(item)
            self.buffer = data[end:]
            if item.op not in {"done", "fail", "ask", "captions", "overlay"}:
                self.publish(item)

    def finish(self, data: str) -> ActionSequence:
        try:
            plan = ActionSequence.model_validate(json.loads(data, object_pairs_hook=_unique))
            if any(a.op not in self.operations for a in plan.actions):
                raise ValueError()
            if self.started and plan.actions != self.items:
                raise ValueError()
        except (ValueError, RecursionError):
            raise InvalidPlan("Invalid action stream.") from None
        # Providers may reorder object fields. Such a response can only run
        # after the entire document has validated, never via an inner array.
        if not self.started:
            for action in plan.actions:
                if action.op not in {"done", "fail", "ask", "captions", "overlay"}:
                    self.publish(action)
        return plan


async def response_text(stream, first: Callable[[], None], on_delta=None) -> str:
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
                if on_delta:
                    on_delta(event["delta"])
            case "response.completed":
                if not parts or event.get("response", {}).get("status") != "completed":
                    raise Rejected("Incomplete response")
                return "".join(parts)
            case "response.incomplete" | "response.failed" | "error" | "response.refusal.delta":
                raise Rejected("Reasoning failed or refused")
    raise Rejected("Interrupted model stream")


def object_schema(properties: dict) -> dict:
    return {
        "type": "object",
        "properties": properties,
        "required": list(properties),
        "additionalProperties": False,
    }


ANSWER_SCHEMA = object_schema(
    {
        "alternatives": {
            "type": "array",
            "minItems": 1,
            "maxItems": 1,
            "items": object_schema({"op": {"type": "string", "enum": ["done", "ask"]}}),
        },
        "say": {"type": "string"},
    }
)


@lru_cache(maxsize=32)
def plan_schema(operations: tuple[str, ...], *, ordered=False) -> dict:
    """Expose just this turn's actions. Local Plan validation remains authoritative."""
    schema = (ActionSequence if ordered else Plan).model_json_schema()
    actions = schema["properties"]["actions" if ordered else "alternatives"]
    mapping = actions["items"]["discriminator"]["mapping"]
    refs = sorted({mapping[op] for op in operations if op in mapping})
    finishes = sorted(set(operations) & {"done", "ask", "fail"})
    if finishes:
        schema["$defs"]["Finish"]["properties"]["op"]["enum"] = finishes
    actions["items"] = {"anyOf": [{"$ref": ref} for ref in refs]}
    definitions = schema.pop("$defs")
    used = {}

    def compact(node):
        if isinstance(node, list):
            return [compact(x) for x in node]
        if not isinstance(node, dict):
            return node
        if "$ref" in node:
            key = node["$ref"].split("/")[-1]
            if key not in used:
                used[key] = compact(definitions[key])
        return {k: compact(v) for k, v in node.items() if k not in ("title", "description", "default")}

    return compact(schema) | {"$defs": used}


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

    async def resolve(self, state: dict, questions: dict, image: str, fmt: str) -> dict[str, str]:
        """Reason independently over a closed set. No new tools or action arguments."""
        result = await self._json(
            prompts.RESOLVE,
            "Return the selected criterion keys as a JSON object.\n"
            + json.dumps({"evidence": state, "questions": questions}, ensure_ascii=False),
            image,
            fmt,
            "none",
            schema=object_schema(
                {name: {"type": "string", "enum": list(q["criteria"])} for name, q in questions.items()}
            ),
        )
        try:
            return json.loads(result)
        except ValueError:
            raise Rejected("Reasoning returned an invalid decision.") from None

    async def sequence(self, state: dict, image: str, emit, *, effort=None) -> ActionSequence:
        operations = tuple(sorted(state["available_ops"]))
        decoder = ActionDecoder(set(operations), emit)
        result = await self._json(
            prompts.sequence_instructions(state),
            "Return the ordered actions as a JSON object.\n" + json.dumps(state, ensure_ascii=False),
            image,
            "jpg",
            effort,
            on_delta=decoder.feed,
            schema=plan_schema(operations, ordered=True) if self.endpoint.openrouter else None,
        )
        return decoder.finish(result)

    async def reason(self, state: dict, image: str = "", *, mode="mac", fmt="jpg", effort=None) -> Plan:
        request = "Return the next step as JSON.\n"
        if state.get("correct_plan_format"):
            request += (
                "The last response failed format validation. Nothing from it ran. Return one "
                "valid action in alternatives with only its documented arguments. Use the "
                "listed operations and key names. Keep memory brief. Do not repeat earlier "
                "inputs. Use ask if a necessary detail is missing.\n"
            )
        result = await self._json(
            prompts.instructions(mode, state)
            + ("" if state.get("answer_only") else prompts.PLAN_FORMAT),
            request + json.dumps(state, ensure_ascii=False),
            image,
            fmt,
            effort,
            schema=ANSWER_SCHEMA
            if state.get("answer_only")
            else (
                plan_schema(tuple(sorted(state.get("available_ops", ()))))
                if self.endpoint.openrouter
                and state.get("available_ops")
                and (mode == "mac" or (mode == "guide" and state.get("app") and image))
                else None
            ),
        )
        try:
            return Plan.model_validate_json(result)
        except ValidationError:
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
            schema=PointerObservation.model_json_schema(),
        )
        return PointerObservation.model_validate_json(result)

    @timed("reasoning")
    async def _json(
        self,
        instructions: str,
        text: str,
        image: str,
        fmt: str,
        effort: str | None,
        *,
        schema: dict | None = None,
        on_delta: Callable[[str], None] | None = None,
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
        if cfg.openrouter:
            payload["temperature"] = 0
        if cfg.openrouter and schema:
            payload["text"]["format"] = {
                "type": "json_schema",
                "name": "result",
                "strict": True,
                "schema": schema,
            }
        self.metric("reasoning_visual" if image else "reasoning_structured", 1)
        start = time.monotonic()

        def first():
            self.metric("first_delta_ms", (time.monotonic() - start) * 1000)

        async with self.post("responses", payload) as response:
            result = await response_text(response.content, first, on_delta)
        self.metric("reasoning_ms", (time.monotonic() - start) * 1000)
        return result
