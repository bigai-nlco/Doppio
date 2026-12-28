"""Purpose-specific projections of local memory. Never send a raw task snapshot."""

import json
import re
import time
from copy import deepcopy
from dataclasses import dataclass, field

from ..domain.context import Conversation, Frame
from ..domain.decisions import Rejected, question
from ..domain.memory import Episode, RecallQuery, Timeline, WorkingMemory
from ..domain.planning import TaskSpec
from ..domain.saved_memory import terms
from ..domain.tasks import Task, TaskBook, surface
from .ports import Decisions
from .saved_memory import SavedMemory
from .scope import QUOTED
from .workflows.visual_memory import VisualWindow

RECENT_OPERATIONS = 6
RECENT_SPANS = 6


def brief(summary: str) -> str:
    """Shared budget for speculative, interruption and semantic requests."""
    return summary[-500:]


def _quoted_span(spans: list[dict], text: str) -> dict | None:
    # Resolve one explicit quotation locally. Ambiguity never widens the window.
    quotes = [m.group(m.lastindex) for m in QUOTED.finditer(text)]
    if len(quotes) != 1 or not quotes[0].strip():
        return None
    matches = [item for item in spans if quotes[0] in item["text"]]
    if len(matches) != 1 or matches[0].get("interrupted") or matches[0].get("unconfirmed_operation"):
        return None
    return matches[0]


def _select_spans(spans: list[dict], old: dict | None) -> list[dict]:
    recent = spans[-RECENT_SPANS:]
    if not old or old in recent:
        return recent
    # A recalled request occupies existing history slots. Keep the latest request and
    # all warnings. If the original cannot fit verbatim, fall back to the usual tail.
    retained = recent.copy()
    remaining = len(old["text"])
    for item in recent[:-1]:
        if item.get("unconfirmed_operation") or item.get("interrupted"):
            continue
        retained.remove(item)
        remaining -= len(item["text"])
        if remaining <= 0:
            return [old, *retained]
    return recent


def reply_context(
    state: Conversation,
    *,
    task_id: int | None,
    quote_request: str = "",
    recall: "RecallContext | None" = None,
) -> Conversation:
    """Read-only questions cannot answer a clarification or mutate the ongoing job."""
    view = deepcopy(state)
    view.clarification = None
    scoped = [item for item in view.spans if item.get("_task") == task_id]
    view.spans.clear()
    quoted = _quoted_span(scoped, quote_request)
    view.spans.extend(_select_spans(scoped, quoted))
    if recall and quoted and quoted in view.spans and len(quoted["text"]) <= 800:
        recall.quoted_turn = quoted["turn"]
    # An aside cannot reuse literals, coordinates or readback from an earlier effect.
    view.history.clear()
    return view


def planning_context(state: WorkingMemory, *, conversation: bool = False) -> dict:
    # Idle questions can be recalled by another question. They never supply an
    # action planner with a literal or replace a warning from a prior operation.
    selected = [
        item for item in state.spans if conversation or "_task" not in item or item["_task"] is not None
    ][-RECENT_SPANS:]
    return {
        "memory": state.memory,
        "recent_user_spans": [{k: v for k, v in item.items() if k != "_task"} for item in selected],
        "recent_operations": deepcopy(list(state.history)[-RECENT_OPERATIONS:]),
    }


# Soft budgets for optional history. Estimates are for selection, never billing.
MEMORY_TOKENS = {"route": 128, "text": 760, "screen": 480, "lookup": 600, "plan": 1100}


def estimated_tokens(value) -> int:
    data = json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    return (len(data) + 2) // 3


def routing_context(
    book: TaskBook, state: Conversation, frame: Frame | None, saved: SavedMemory | None, text: str
) -> dict | None:
    """Give the committed intent vote small, non-executable clues. No historical text."""
    target = surface(frame)
    task = book.current or book.interrupted
    if not task and state.spans:
        last = book.records.get(state.last_task_id)
        if last and last.status == "finished":
            task = last
    result = {}
    if task and (task.bookmark or not task.recallable or not target or task.target != target):
        return None
    if task:
        result["task"] = {
            "status": task.status,
            "amended": bool(task.changes),
            "has_reply": any(
                e.kind == "reply"
                and e.task == task.id
                and e.version == task.spec.version
                and e.view is None
                for e in book.timeline.events
            ),
        }
    if saved:
        matches = saved.routing(target[0] if target else None, text, frame=frame)
        while matches and estimated_tokens(result | {"notes": matches}) > MEMORY_TOKENS["route"]:
            matches.pop()
        if matches:
            result["notes"] = matches
    return result or None


def budget_history(state: dict, purpose: str) -> dict:
    """Rank optional spans but emit them in time order. Never truncate evidence."""
    spans = state.get("recent_user_spans", [])
    if len(spans) < 2:
        return state
    keep = {
        i
        for i, item in enumerate(spans)
        if (
            i == len(spans) - 1
            or item["turn"] == state.get("quoted_turn")
            or item.get("interrupted")
            or item.get("unconfirmed_operation")
        )
    }
    charge = {
        key: state[key]
        for key in (
            "memory",
            "current_requirements",
            "recent_replies",
            "recalled_events",
            "saved_hints",
            "prior_workflow",
            "task_spec",
            "recent_operations",
        )
        if state.get(key)
    }
    charge["recent_user_spans"] = [spans[i] for i in sorted(keep)]
    remaining = MEMORY_TOKENS[purpose] - estimated_tokens(charge)
    chars = 1200 - sum(len(spans[i]["text"]) for i in keep) if purpose != "plan" else None
    words = terms(state.get("current_request", ""))
    overlap = [terms(span["text"]) & words for span in spans]
    order = sorted(
        (i for i in range(len(spans)) if i not in keep),
        key=lambda i: (len(overlap[i]), i),
        reverse=True,
    )
    # Once a scoped timeline is available, spend the remaining budget on relevant
    # spans and a short conversational tail. A lookup already supplies its own history.
    tail = None
    if purpose == "lookup" and state.get("recalled_events"):
        tail = 1
    elif purpose in {"text", "screen"} and "text" in state.get("recall_available", ()):
        tail = 2
    elif purpose == "plan" and state.get("task_spec") and not state.get("resumed_task"):
        tail = 2
    # Repeated boilerplate should not keep an entire thread in the prompt.
    common = set.intersection(*overlap) if tail else set()
    for i in order:
        if tail is not None and i < len(spans) - tail and not overlap[i] - common:
            continue
        size = estimated_tokens(spans[i]) + 1
        length = len(spans[i]["text"])
        if size <= remaining and (chars is None or length <= chars):
            keep.add(i)
            remaining -= size
            if chars is not None:
                chars -= length
    return state | {"recent_user_spans": [spans[i] for i in sorted(keep)]}


def _strongest_span(state: dict) -> dict | None:
    """Resolve ties before trimming. Interruptions can supersede any earlier claim."""
    words = terms(state.get("current_request", ""))
    best = None
    score = 0
    for item in state.get("recent_user_spans", ()):
        if item.get("interrupted") or item.get("unconfirmed_operation"):
            return None
        overlap = len(words & terms(item["text"]))
        if overlap > score:
            best, score = item, overlap
        elif overlap == score:
            best = None
    return best


def _reply_source(state: dict) -> str:
    if not state.get("reply_only") or any(
        key in state
        for key in (
            "quoted_turn",
            "recalled_events",
            "current_requirements",
            "saved_hints",
            "unverified_task_effect",
            "historical_view_ages_ms",
            "ambiguous_history",
            "pending_question",
            "verify_outcome",
        )
    ):
        return ""
    item = _strongest_span(state)
    return item["text"] if item else ""


def verbatim_support(state: dict, answer: str) -> list[str]:
    """Return only request terms. Never disclose the source span or infer correctness."""
    phrase = answer.strip()
    if not 3 <= len(phrase) <= 120:
        return []
    source = _reply_source(state)
    # Reject substrings of compound values, including dotted and hyphenated IDs.
    if not source or not re.search(
        r"(?<!\w)(?<!\w[./-])" + re.escape(phrase) + r"(?!\w|[./-]\w)", source
    ):
        return []
    shared = terms(state["current_request"]) & terms(source)
    return sorted((term for term in shared if len(term) <= 24), key=lambda term: (-len(term), term))[:3]


def event_support(state: dict, answer: str) -> int | None:
    """Identify one literal match in already shared evidence. Never infer correctness."""
    value = answer.strip()
    if not 2 <= len(value) <= 120 or not value.isprintable():
        return None
    events = state.get("recalled_events", state.get("recent_replies", ()))
    # Non-spacing scripts can abut a value, but fragments of compound IDs
    # and words in other alphabets must not supply a match.
    word = r"[^\W一-鿿ぁ-ヿ가-힣]"
    pattern = re.compile(rf"(?<!{word})(?<!\w[./-])" + re.escape(value) + rf"(?!{word}|[./-]\w)")
    hits = [
        e
        for e in events
        if e["kind"] in {"request", "reply", "revision", "detail", "constraint"}
        and pattern.search(e.get("text", ""))
    ]
    if len(hits) == 1 and not hits[0].get("truncated"):
        return hits[0].get("id")
    return None


def adjacent_statement(state: dict, answer: str) -> dict[str, str] | None:
    """Match a leading field and value using only text already visible to review."""
    source = _reply_source(state)
    value = answer.strip()
    if value.endswith(("。", ".")):
        value = value[:-1]
    if (
        not source
        or not 2 <= len(value) <= 120
        or value.endswith(("。", "."))
        or source.count(value) != 1
    ):
        return None
    before, _, after = source.partition(value)
    # Keep the entire prefix. Never remove a qualifier to manufacture a match.
    if after and not re.match(r"^(?:。|[.]($|\s)|[\r\n])", after):
        return None
    label = before.strip().rstrip(":：").rstrip()
    if not 2 <= len(label) <= 48 or not label.isprintable() or not value.isprintable():
        return None
    continuous = r"[一-鿿ぁ-ヿ가-힣]"
    if not before.endswith((" ", ":", "：", "\t")) and not re.fullmatch(continuous, label[-1]):
        return None
    words = terms(label)
    if not words or words & terms(after):
        return None
    # Word boundaries would reject Chinese and Japanese questions without spaces.
    left = "" if re.fullmatch(continuous, label[0]) else r"(?<!\w)"
    right = "" if re.fullmatch(continuous, label[-1]) else r"(?!\w)"
    matches = re.findall(left + re.escape(label) + right, state["current_request"], re.IGNORECASE)
    if len(matches) != 1 or matches[0].casefold() != label.casefold():
        return None
    return {"request_phrase": matches[0], "following_value": value}


def compact_reply(state: dict) -> bool:
    """Keep pinned evidence and report if trimming changed the unique best span."""
    original = state.get("recent_user_spans", [])
    pinned = state.get("quoted_turn")
    purpose = (
        "lookup"
        if "recalled_events" in state
        else "screen"
        if "app" in state or "historical_view_ages_ms" in state
        else "text"
    )
    state.update(budget_history(state, purpose))
    # Remove optional empty fields and duplicate history from the second pass.
    if not any(state.get("preferences", ())):
        state.pop("preferences", None)
    for key in ("recent_operations", "marks", "controls", "recent_user_spans"):
        if not state.get(key):
            state.pop(key, None)
    state.pop("assisted_enabled", None)
    if "recalled_events" in state:
        seen = {
            e.get("text")
            for e in state["recalled_events"]
            if e["kind"] == "request" and not e.get("truncated")
        }
        state["recent_user_spans"] = [
            span
            for span in state.get("recent_user_spans", [])
            if span["text"] not in seen
            or span["turn"] == pinned
            or span.get("interrupted")
            or span.get("unconfirmed_operation")
        ]

    kept = state.get("recent_user_spans", [])
    return len(kept) != len(original) and _strongest_span(state) is not _strongest_span(
        state | {"recent_user_spans": original}
    )


def _entry(item: Episode, now: float) -> dict:
    record = dict(
        id=item.number,
        kind=item.kind,
        source=item.source,
        version=item.version,
        age_seconds=round(max(0, now - item.when), 1),
    )
    if item.text:
        record["text"] = item.text
    if item.truncated:
        record["truncated"] = True
    if item.operation is not None:
        record["operation"] = item.operation
    return record


@dataclass(slots=True, repr=False)
class RecallContext:
    """Filter locally before building any model state. No authority crosses this boundary."""

    events: tuple[Episode, ...]
    version: int
    spec: TaskSpec | None = None
    needs_review: bool = False
    quoted_turn: int | None = None
    saved: list[dict] = field(default_factory=list, repr=False)
    compare: bool = False
    visual: VisualWindow | None = None
    binding: tuple = ()
    paint: int = -1
    used: bool = False
    expires: float | None = None
    missing_starts: frozenset[tuple[int, str]] = frozenset()

    async def compare_now(self, state: dict, frame: Frame) -> str:
        """Admit history while it is fresh. Never re-open the buffer for this answer."""
        self.used = True
        offered = state.pop("recall_available", ())
        state["historical_view_ages_ms"] = []
        if "visual" not in offered or not self.visual:
            return frame.image
        sheet, ages, deadline = await self.visual.render(frame, self.binding, self.paint)
        if not ages or deadline is None or time.monotonic() >= deadline:
            return frame.image
        state["historical_view_ages_ms"] = ages
        # Only the immutable read-only comparison can finish in flight. The original
        # observation, controls, task and owner must still be current at publication.
        self.expires = frame.received + 10
        return sheet

    def check_fresh(self):
        if self.expires is not None and time.monotonic() >= self.expires:
            raise Rejected("The recent screen comparison expired. Ask again on a current view.")

    @classmethod
    def capture(cls, timeline: Timeline, task: Task | None, *, view: tuple | None = None):
        scope = task.id if task else None
        spec = task.spec if task else None
        return cls(
            tuple(e for e in timeline.events if e.task == scope and (e.view is None or e.view == view)),
            spec.version if spec else 0,
            spec,
            bool(task and task.needs_review),
            missing_starts=timeline.missing_starts(scope, view),
        )

    def can_orient(self) -> bool:
        """An older conversation may exceed the planner's tail. Never widen its scope."""
        return (
            not self.spec
            and not self.saved
            and self.quoted_turn is None
            and not self.used
            and not any(e.view is not None for e in self.events)
            and sum(e.kind == "request" for e in self.events) > RECENT_SPANS
        )

    async def route(self, models: Decisions, text: str) -> RecallQuery | None:
        # Decide the source before exposing recent replies that may echo an
        # earlier value. The decision receives no history or screen content.
        focus = await models.ask(
            {"current_request": text},
            {
                "history_focus": question(
                    "Which original record does the user explicitly ask to recall?",
                    {
                        "first_request": "The first user message or a detail from it.",
                        "first_reply": "The assistant's first answer or suggestion.",
                        "early_details": "A detail the user gave earlier in this conversation, "
                        "without a specific position or recent correction.",
                        "latest_request": "The immediately preceding user message or correction.",
                        "latest_reply": "The most recent assistant answer or recommendation.",
                        "other": "General knowledge, new information, acknowledgment, "
                        "another position, other speaker, no recall or unclear.",
                    },
                )
            },
        )
        return self.directed_query(focus.get("history_focus", ""))

    def directed_query(self, focus: str) -> RecallQuery | None:
        if not self.can_orient():
            return None
        if focus in ("first_request", "first_reply", "latest_request", "latest_reply"):
            order, kind = focus.split("_")
            return RecallQuery(kinds=[kind], earliest=order == "first", position=1)
        if focus == "early_details":
            return RecallQuery(kinds=["request"], earliest=True)
        return None

    def initial(self, frame: Frame | None) -> dict:
        result = {}
        available = []
        if self.saved:
            result["saved_hints"] = [dict(item) for item in self.saved]
        if self.quoted_turn is not None:
            result["quoted_turn"] = self.quoted_turn
        if self.needs_review:
            result["unverified_task_effect"] = True
        if self.spec and self.spec.changes:
            result["current_requirements"] = self.spec.context()
        gaps = sorted(kind for version, kind in self.missing_starts if version == self.version)
        if gaps:
            result["missing_history_start"] = gaps
        if self.events or gaps:
            available.append("text")
            replies = []
            for event in reversed(self.events):
                if (
                    event.kind == "reply"
                    and event.version == self.version
                    and (not replies or replies[0].text != event.text)
                ):
                    replies.insert(0, event)
                    if len(replies) == 2:
                        break
            if replies:
                now = time.monotonic()
                result["recent_replies"] = [self._ranked_entry(e, now) for e in replies[-2:]]
        if frame and self.visual and self.visual.previous(frame, self.binding, self.paint):
            available.append("visual")
        if available:
            result["recall_available"] = available
        return result

    def _ranked_entry(self, event: Episode, now: float) -> dict:
        entry = _entry(event, now)
        if event.kind in {"request", "reply"}:
            # Count within the authorized history, before keyword, time or position filters.
            peers = [
                e.number for e in self.events if e.kind == event.kind and e.version == event.version
            ]
            entry["ordinal"] = peers.index(event.number) + 1
            entry["retained"] = len(peers)
            if (event.version, event.kind) in self.missing_starts:
                entry["start_missing"] = True
        return entry

    def search(self, query: RecallQuery, *, topic: str = "") -> list[dict]:
        return self._search(query, topic)[0]

    def _search(self, query: RecallQuery, topic: str) -> tuple[list[dict], str]:
        now = time.monotonic()
        version = query.version or self.version
        if (
            query.earliest
            and query.position is not None
            and not (query.event or query.since_seconds)
            and any(
                v == version and (not query.kinds or kind in query.kinds)
                for v, kind in self.missing_starts
            )
        ):
            return [], "start_missing"
        matches = [
            e
            for e in self.events
            if e.version == version
            and (not query.kinds or e.kind in query.kinds)
            and (not query.event or query.event == e.number)
            and (not query.since_seconds or now - e.when <= query.since_seconds)
            and query.keyword.casefold() in e.text.casefold()
        ]
        # Show the latest status of each proposal unless a specific earlier event was requested.
        compact = {}
        for event in matches:
            key = ("operation", event.operation) if event.operation else ("event", event.number)
            compact[key] = event
        ordered = sorted(compact.values(), key=lambda e: e.number, reverse=not query.earliest)
        if query.position is not None:
            ordered = ordered[query.position - 1 : query.position]
        elif topic:
            # Reserve two relevant slots before adding opening context for
            # cross-language recall. Charge in priority order, present in time order.
            words = terms(topic)
            overlap = {e.number: len(words & terms(e.text)) for e in ordered}
            ranked = sorted(ordered, key=lambda e: (-overlap[e.number], e.truncated))
            best = [e for e in ranked[:2] if overlap[e.number]]
            ordered = list(dict.fromkeys([*best, *ordered[:2], *ranked]))
        budget = 1600
        result = []
        overflow = False
        for event in ordered:
            if len(result) == 4:
                break
            if len(event.text) > budget:
                overflow = True
                continue
            result.append(self._ranked_entry(event, now))
            budget -= len(event.text)
        result.sort(key=lambda e: e["id"])
        return result, "budget_limited" if overflow else "matched" if result else "no_match"

    async def resolve(
        self, query: RecallQuery, state: dict, image: str, frame: Frame | None, *, directed=False
    ):
        if self.used or not state.get("recall_available") or not state.get("reply_only"):
            raise Rejected("Recall is unavailable for this request.")
        self.used = True
        result = state.copy()
        available = result.pop("recall_available")
        result.pop("recent_replies", None)
        topic = state["current_request"] if directed and query.position is None else ""
        result["recalled_events"] = []
        if not query.visual or query.kinds or query.keyword or query.event:
            result["recalled_events"], result["history_lookup"] = self._search(query, topic)
        if self.spec:
            result["current_requirements"] = self.spec.context()
        if query.visual:
            if "visual" not in available or not self.visual or not frame or not image:
                raise Rejected("No recent shared views are available.")
            image, ages, self.expires = await self.visual.render(frame, self.binding, self.paint)
            result["historical_view_ages_ms"] = ages
        compact_reply(result)
        return result, image
