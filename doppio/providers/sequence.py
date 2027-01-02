"""Incremental decoding of delimited proposals inside one Responses JSON object."""

import json
import re
from collections.abc import Callable
from dataclasses import replace

from pydantic import ValidationError

from ..domain.actions import Plan, Press
from ..domain.decisions import InvalidPlan
from ..domain.sequence import CONTINUATION, MAX_STEPS, Proposal, can_defer_controls, form_continuations

_HEADER = re.compile(r'\s*\{\s*"reply"\s*:\s*(true|false)\s*,\s*"steps"\s*:\s*\[')


class DuplicateKey(ValueError):
    pass


def _unique(items):
    result = dict(items)
    if len(result) != len(items):
        raise DuplicateKey("Duplicate key")
    return result


def _invalid():
    return InvalidPlan("Invalid planning stream. Check progress before continuing.")


def validation_issue(error: ValidationError) -> str:
    """Fixed categories only. Even an extra field name can contain private model text."""
    issues = error.errors(include_input=False, include_context=False, include_url=False)
    if any(item["loc"][-1:] == ("id",) for item in issues):
        return "control_id"
    return {
        "json_invalid": "format",
        "union_tag_invalid": "operation",
        "union_tag_not_found": "operation",
        "extra_forbidden": "extra",
        "missing": "missing",
        "value_error": "constraint",
    }.get(issues[0]["type"], "argument")


class PlanDecoder:
    """A delimiter seals a proposal. A terminal item always needs response.completed.

    Reversible prefixes may run during generation. A structured form prefix
    can start read-only review, but its writer must join the complete response.
    """

    def __init__(self, state: dict, emit: Callable[[Proposal], None], call: int):
        self.publish = emit
        self.call = call
        self.state = state
        self.decoder = json.JSONDecoder(object_pairs_hook=_unique)
        self.buffer = ""
        self.cursor = 0
        self.rows = []
        self.published = 0
        self.reply = None
        self.closed = False
        self.early = False
        self.issue = "format"
        self.normalized = False

    def feed(self, delta: str):
        self.buffer += delta
        if len(self.buffer) > 65536:
            self.issue = "limit"
            raise _invalid()
        if not any(c in delta for c in ",]"):
            return
        if self.reply is None:
            header = _HEADER.match(self.buffer)
            if not header:
                return
            self.cursor = header.end()
            self.reply = header[1] == "true"
        while not self.closed:
            start = json.decoder.WHITESPACE.match(self.buffer, self.cursor).end()
            try:
                value, end = self.decoder.raw_decode(self.buffer, start)
            except json.JSONDecodeError:
                return
            except (RecursionError, ValueError) as exc:
                self.issue = "duplicate" if isinstance(exc, DuplicateKey) else "format"
                raise _invalid() from None
            end = json.decoder.WHITESPACE.match(self.buffer, end).end()
            if end == len(self.buffer):
                return
            token = self.buffer[end]
            if (
                token not in ",]"
                or len(self.rows) >= MAX_STEPS
                or (token == "," and len(self.rows) + 1 == MAX_STEPS)
            ):
                self.issue = "limit" if token in ",]" else "format"
                raise _invalid()
            self.cursor = end + 1
            self.closed = token == "]"
            self._append(value, not self.closed)
            if self.early and not self.closed:
                self._publish(early=True)
            elif len(self.rows) == 1 and not self.closed and self.state.get("application_lookup"):
                self._publish(early=True, requires_completion=True)

    def _append(self, value, follows):
        try:
            if not self.rows:
                step = Plan.model_validate(value)
                action = step.alternatives[0]
                if follows:
                    self.issue = "prefix"
                    lookup = self.state.get("application_lookup")
                    if lookup and (
                        not can_defer_controls(self.state)
                        or not step.more
                        or action.op not in {"press", "scroll", "click", "fill"}
                    ):
                        raise _invalid()
                    if (
                        len(step.alternatives) != 1
                        or step.say
                        or action.op
                        not in {"search", "press", "scroll", "click", "create_folder", "keys", "fill"}
                        or (action.op == "fill" and not lookup)
                        or action.op == "keys"
                        and not (
                            self.state.get("native_item_scope")
                            and "keys" in self.state.get("available_ops", ())
                            and step.more
                        )
                    ):
                        raise _invalid()
                    self.early = action.op in {"search", "scroll", "keys"} or (
                        isinstance(action, Press)
                        and any(
                            c["id"] == action.id and c["role"] in {"AXLink", "AXSearchResult"}
                            for c in self.state.get("controls", ())
                        )
                    )
            else:
                self.issue = "tail"
                step = CONTINUATION.validate_python(value)
                if (
                    self.state.get("application_lookup") or step.op in {"control", "field"}
                ) and step.op not in form_continuations(self.state):
                    raise _invalid()
                if (step.op == "gesture") != (self.rows[0].step.alternatives[0].op == "keys"):
                    raise _invalid()
                folder = self.rows[0].step.alternatives[0].op == "create_folder"
                if (step.op == "open_created") != folder or (
                    step.op in {"open_created", "read"} and follows
                ):
                    raise _invalid()
            self.issue = "format"
            self.rows.append(Proposal(self.call, len(self.rows) + 1, bool(self.reply), follows, step))
        except ValidationError as error:
            self.issue = validation_issue(error)
            raise _invalid() from None

    def _publish(self, *, early=False, requires_completion=False):
        while self.published < len(self.rows):
            row = self.rows[self.published]
            self.published += 1
            self.publish(
                replace(row, early=True, requires_completion=requires_completion) if early else row
            )

    def finish(self) -> Plan:
        if self.reply is None:
            # A legacy single Plan is still terminal-only.
            try:
                value = json.loads(self.buffer, object_pairs_hook=_unique)
            except (ValueError, RecursionError) as exc:
                self.issue = "duplicate" if isinstance(exc, DuplicateKey) else "format"
                raise _invalid() from None
            if isinstance(value, dict) and ("steps" in value or "reply" in value):
                # JSON objects are unordered. A noncanonical envelope is terminal-only.
                steps = value.get("steps")
                if (
                    set(value) != {"steps", "reply"}
                    or type(value["reply"]) is not bool
                    or type(steps) is not list
                    or not 1 <= len(steps) <= MAX_STEPS
                ):
                    self.issue = "envelope"
                    raise _invalid()
                self.normalized = True
                self.reply = value["reply"]
                for index, item in enumerate(steps):
                    self._append(item, index + 1 < len(steps))
            else:
                self._append(value, False)
        elif not self.closed or self.buffer[self.cursor :].strip() != "}":
            self.issue = "truncated" if not self.closed else "envelope"
            raise _invalid()
        self._publish()
        return self.rows[0].step
