"""Personal notes and bounded, non-executable workflow summaries."""

import re
import unicodedata
from typing import Literal, Self

from pydantic import Field, model_validator

from .schema import Strict

MAX_HINTS = 24
MAX_ACTIVE = 4

Phase = Literal["navigate", "inspect", "select", "edit"]
# Only the controller can translate its own journal into these categories.
PHASES: dict[str, Phase] = {
    "click": "navigate",
    "press": "navigate",
    "scroll": "inspect",
    "select_text": "select",
    "fill": "edit",
    "insert": "edit",
    "type": "edit",
}


def normalized(value: str) -> str:
    return " ".join(unicodedata.normalize("NFKC", value).casefold().split())


def terms(value: str, *, qualifiers: bool = False) -> set[str]:
    """Whole words, plus overlapping pairs for scripts without word separators."""
    result = set()
    for token in re.findall(r"[^\W_]+", normalized(value)):
        for part in re.findall(r"[一-鿿ぁ-ヿ가-힣]+|[^一-鿿ぁ-ヿ가-힣]+", token):
            if "一" <= part[0] <= "鿿" or "ぁ" <= part[0] <= "ヿ" or "가" <= part[0] <= "힣":
                result.update(part[i : i + 2] for i in range(len(part) - 1))
            elif len(part) > 1 or qualifiers and part.isascii():
                result.add(part)
    return result


def topic_terms(value: str) -> frozenset[str]:
    """Retain single-letter and numeric qualifiers without making them triggers."""
    return frozenset(terms(value, qualifiers=True))


def missing_qualifier(unmatched: frozenset[str]) -> bool:
    """Do not share a versioned topic on the strength of its generic words alone."""
    return any(key.isdecimal() or len(key) == 1 for key in unmatched)


class Extraction(Strict):
    """No task identity, authority, consent or actions are accepted from the model."""

    topic: str = Field(min_length=1, max_length=64, repr=False)
    text: str = Field(min_length=1, max_length=240, repr=False)
    scope: Literal["global", "app"]


class Hint(Strict):
    id: int = Field(ge=1, le=999999999)
    kind: Literal["preference", "experience"]
    app: str | None = Field(default=None, min_length=1, max_length=512, repr=False)
    text: str = Field(min_length=1, max_length=240, repr=False)
    topic: str = Field(default="", max_length=64, repr=False)
    expires: int | None = Field(default=None, ge=1, le=253402300799)
    phases: list[Phase] = Field(default_factory=list, max_length=6, repr=False)
    reuse: bool = False
    route: bool = False
    consult: bool = False
    audience: str = Field(default="", pattern=r"^(?:[a-f0-9]{64})?$", repr=False)

    @model_validator(mode="after")
    def validate_hint(self) -> Self:
        if self.kind == "experience" and not self.app:
            raise ValueError("Experience needs an application")
        if self.phases and (self.kind != "experience" or not terms(self.topic)):
            raise ValueError("Workflow needs a scoped topic")
        if self.route and not self.audience or self.consult and not self.reuse:
            raise ValueError("Additional memory scopes require explicit sharing")
        if self.reuse and not (self.phases and self.audience):
            raise ValueError("Reuse requires an enabled verified workflow")
        if (
            not self.text.strip()
            or not self.text.isprintable()
            or (self.topic and (not self.topic.isprintable() or not terms(self.topic)))
        ):
            raise ValueError("Expected a single line and searchable topic")
        return self

    def updated(self, **changes) -> Self:
        return type(self).model_validate(self.model_dump() | changes)

    def same_scope(self, other: Self) -> bool:
        return (self.app, self.kind) == (other.app, other.kind)


class HintBook(Strict):
    version: Literal[1] = 1
    serial: int = Field(default=0, ge=0, le=999999999)
    items: list[Hint] = Field(default_factory=list, max_length=MAX_HINTS, repr=False)

    @model_validator(mode="after")
    def validate_book(self) -> Self:
        ids = {item.id for item in self.items}
        if len(ids) != len(self.items) or max(ids, default=0) > self.serial:
            raise ValueError("Invalid hint IDs")
        if sum(bool(item.audience) for item in self.items) > MAX_ACTIVE:
            raise ValueError("Too many enabled hints")
        return self

    def conflicts(self, audience: str) -> list[tuple[int, ...]]:
        """Enabled topics indistinguishable to retrieval, grouped within one scope."""
        groups = {}
        for item in self.items:
            if item.topic and item.audience and item.audience == audience:
                key = (item.app, item.kind, topic_terms(item.topic))
                groups.setdefault(key, []).append(item.id)
        return [tuple(group) for group in groups.values() if len(group) > 1]

    def eligible(self, app: str | None, audience: str) -> list[Hint]:
        scoped = [
            h
            for h in self.items
            if h.audience and h.audience == audience and (not h.app or h.app == app)
        ]
        blocked = {i for group in self.conflicts(audience) for i in group}
        # An unresolved app preference must not silently restore the global default.
        local = {(h.kind, topic_terms(h.topic)) for h in scoped if h.app and h.topic}
        return [
            h
            for h in scoped
            if h.id not in blocked and (h.app or (h.kind, topic_terms(h.topic)) not in local)
        ]

    def ranked(
        self, app: str | None, audience: str, query: str | None, *, context: str = "", planning=False
    ) -> list[Hint]:
        eligible = self.eligible(app, audience)
        if query is None:
            return sorted(
                (h for h in eligible if not planning or h.reuse),
                key=lambda item: (bool(item.app), item.id),
                reverse=True,
            )
        words, background = topic_terms(query), topic_terms(context)
        triggers, secondary = terms(query), terms(context)
        matches = []
        for item in eligible:
            if planning and not item.reuse:
                continue
            keys = topic_terms(item.topic or item.text)
            direct = bool(keys & triggers)
            overlap = keys & (words if direct else background)
            complete = bool(keys) and keys == overlap
            if item.topic and missing_qualifier(keys - overlap):
                continue
            default = not item.topic and item.kind == "preference"
            if planning:
                if not direct or not complete:
                    continue
            elif not direct and not keys & secondary and not default:
                continue
            # A topic mentioned now outranks even a long previous task description.
            # Missing a qualifier cannot turn a partial match into an exact one.
            origin = 2 if direct else 1 if keys & secondary else 0
            rank = (origin, complete, len(overlap), bool(item.app))
            matches.append((rank, overlap, item))
        matches.sort(key=lambda row: (row[0], row[2].id), reverse=True)
        if planning:
            if len(matches) > 1 and matches[0][0] == matches[1][0]:
                return []
            return [h for _, _, h in matches]
        direct_topic = any(rank[0] == 2 and h.topic for rank, _, h in matches)
        result = []
        for rank, overlap, item in matches:
            if direct_topic and rank[0] == 1 and (item.topic or item.kind == "experience"):
                continue
            if (
                item.topic
                and not rank[1]
                and any(
                    other.id != item.id
                    and other.topic
                    and other.kind == item.kind
                    and other_rank[0] == rank[0]
                    and overlap <= other_overlap
                    for other_rank, other_overlap, other in matches
                )
            ):
                # Shared fragments cannot choose between competing topics.
                continue
            result.append(item)
        return result
