"""A read-only, observation-local menu. A vote only nominates a proposal."""

import re
from dataclasses import dataclass

from ..domain.actions import FieldEntry, Fill, Insert, Key, SelectText, StyleText
from ..domain.capabilities import APPLICATIONS, EDITOR_KEYS
from ..domain.context import Frame
from ..domain.decisions import question
from .scope import QUOTED, leading_transition_only, names_button
from .workflows.direct_edits import element_rows, literals, writable_fields

TRAVERSAL_KEY = "tab"


@dataclass(frozen=True, slots=True, repr=False)
class Field:
    id: str
    role: str
    label: str


def workspace_controls(controls) -> tuple:
    """Local identity, independent of scan order. Never part of the model request."""
    return tuple(
        sorted(
            (
                c["id"],
                c["role"],
                c["label"],
                bool(c.get("modal")),
                c.get("enabled") is not False,
                bool(c.get("tab_origin")),
                bool(c.get("listing_peer")),
                c.get("window_action", ""),
            )
            for c in controls
        )
    )


def same_named_field(before: Frame, current: Frame, action: Fill | Insert) -> bool:
    """Only nominate the same field for fresh review. No coordinates or authority carry over."""
    if (
        not before.foreground
        or (
            before.app != APPLICATIONS["chrome"]
            and (not isinstance(action, Fill) or not current.same_form(before))
        )
        or not before.target
        or not current.continues(before)
        or before.controls_incomplete
        or current.controls_incomplete
        or current.incomplete_seq != before.incomplete_seq
        or (isinstance(action, Fill) and len(action.fields) != 1)
    ):
        return False
    entry = action if isinstance(action, Insert) else action.fields[0]
    role = "AXInsertField" if isinstance(action, Insert) else "AXEmptyField"
    matches = [b for b in before.bindings if b.id == entry.id]
    if len(matches) != 1 or matches[0].role != role:
        return False
    field = matches[0]
    label = field.label.strip().casefold()
    if not label:
        return False
    for view in (before, current):
        candidates = [
            b
            for b in view.bindings
            if b.id == entry.id or (b.role.endswith("Field") and b.label.strip().casefold() == label)
        ]
        if candidates != [field]:
            return False
    return True


def range_editor(controls) -> Field | None:
    """A scan hint only. Actual focus, ownership and text stay with the native writer."""
    if any(c.get("modal") for c in controls):
        return None
    editors = [
        Field(c["id"], c["role"], c["label"])
        for c in controls
        if c["role"] in {"AXFocusedField", "AXInsertField"} and c.get("enabled") is not False
    ]
    return editors[0] if len(editors) == 1 else None


def excerpts(request: str) -> tuple[str, ...]:
    # No parsing of commands. Offer only original, intact strings. Complex
    # phrases and scripts without a token boundary still have the full planner.
    quoted = [m.group(m.lastindex) for m in QUOTED.finditer(request)]
    parts = quoted or re.findall(r"[^\s,;:!?，。；：！？、()\[\]{}]+", request)
    words = tuple(dict.fromkeys(w if quoted else w.strip(".") for w in parts))
    if len(words) > 16 or any(not s or s != s.strip() or not s.isprintable() for s in words):
        return ()
    return words


_STYLES = {
    f"{style}_{value}": (style, value == "on")
    for style in ("bold", "italic", "underline")
    for value in ("on", "off")
}

RANGE_CHOICES = {"select": "Selection only"} | {
    key: ("Apply " if on else "Remove ") + style for key, (style, on) in _STYLES.items()
}


def style_action(setting: str) -> StyleText:
    style, enabled = _STYLES[setting]
    return StyleText(op="style_text", style=style, enabled=enabled)


def range_action(literal: str, setting: str) -> SelectText:
    then = None if setting == "select" else style_action(setting)
    return SelectText(op="select_text", text=literal, then=then)


@dataclass(frozen=True, slots=True, repr=False)
class OperationTable:
    scope: str | None
    fields: tuple[Field, ...]
    spans: tuple[str, ...]
    editor: Field | None = None
    passages: tuple[str, ...] = ()
    coordinated: bool = False
    workspace: tuple = ()
    traversal: bool = False
    tab_origin: str | None = None

    @property
    def pending_focus(self) -> bool:
        # Only the instruction is known. This table cannot authorize a review.
        return self.traversal and not self.workspace

    @staticmethod
    def can_prefetch_key(request: str, frame: Frame) -> bool:
        """A named key can enter the intent menu before discovery. No action is selected here."""
        return bool(
            frame.control_revision is None
            and not frame.controls_incomplete
            and frame.target
            and frame.image
            and frame.foreground
            and not frame.desktop
            and not QUOTED.search(request)
            and names_button(request, TRAVERSAL_KEY)
        )

    @property
    def punctuation_pair(self) -> tuple[int, int] | None:
        if len(self.spans) == 2:
            short, sentence = sorted(range(2), key=lambda key: len(self.spans[key]))
            value = self.spans[sentence]
            if value[-1:] in (".", "。", "!", "！", "?", "？") and value[:-1] == self.spans[short]:
                return short, sentence
        return None

    def literal_question(self):
        """Distinguish the two verbatim boundaries of one dictated sentence."""
        options = {f"v{i}": value for i, value in enumerate(self.spans)}
        if pair := self.punctuation_pair:
            short, sentence = pair
            return question(
                "Which form of the supplied text fits the requested field? "
                "Respect any explicit punctuation instructions.",
                {
                    f"v{short}": f"Title, name or short label without the final mark — {self.spans[short]}",
                    f"v{sentence}": f"Prose, body or message including its final mark — {self.spans[sentence]}",
                    "none": "Neither value is correct or the field is unclear",
                },
            )
        return question(
            "Select the exact value after any separator. For prose, choose the complete sentence including its period. For a name, subject or title, choose the value without the instruction-ending period. Never include command words.",
            options | {"none": "Other or unclear"},
        )

    def elements(self):
        return element_rows(
            {f"f{i}": {"role": f.role, "label": f.label} for i, f in enumerate(self.fields)}
        )

    @classmethod
    def build(cls, request, frame, controls, scope, *, coordinated=False):
        if not frame.foreground or frame.desktop or not frame.image or frame.controls_incomplete:
            return None
        if scope not in EDITOR_KEYS or any(
            c.get("modal") or c["role"] in {"AXInsertField", "AXFocusedField"} for c in controls
        ):
            scope = None
        editor = range_editor(controls)
        passages = excerpts(request) if editor else ()
        if coordinated:
            # A selection followed by one style has its own verified transaction.
            # No sequence may nominate an insertion or a generic button here.
            if not scope and not passages:
                return None
            return cls(
                scope,
                (),
                (),
                editor,
                passages,
                coordinated=True,
                workspace=workspace_controls(controls) if scope else (),
            )
        if not controls and not scope and cls.can_prefetch_key(request, frame):
            return cls(None, (), (), traversal=True)
        allowed = {"fill", "insert"} if frame.app == APPLICATIONS["chrome"] else {"fill"}
        fields = tuple(Field(c["id"], c["role"], c["label"]) for c in writable_fields(controls, allowed))
        # Prefer an exact local match for privacy, but allow semantic matches
        # when a spoken field name differs from its Accessibility label.
        named = tuple(f for f in fields if names_button(request, f.label))
        fields = named or fields
        spans = literals(request, tuple(f.label for f in fields)) if fields else ()
        if not spans:
            fields = ()
        traversal = bool(
            not scope
            and frame.target
            and not any(c.get("modal") for c in controls)
            and any(c["role"] in {"AXEmptyField", "AXFocusedField", "AXInsertField"} for c in controls)
            and not QUOTED.search(request)
            and not spans
        )
        origins = [
            c["id"]
            for c in controls
            if c.get("tab_origin")
            and (
                c["role"] in {"AXEmptyField", "AXFocusedField"}
                or c["role"] == "AXInsertField"
                and frame.app == APPLICATIONS["chrome"]
            )
            and c.get("enabled") is not False
        ]
        if not scope and not fields and not passages and not traversal:
            return None
        return cls(
            scope,
            fields,
            spans,
            editor,
            passages,
            workspace=workspace_controls(controls) if scope or traversal else (),
            traversal=traversal,
            tab_origin=origins[0] if traversal and len(origins) == 1 else None,
        )

    def include(self, request, targets, questions):
        if self.passages:
            targets["range"] = "Select existing exact text or set its bold, italic or underline state"
            if self.coordinated:
                targets["range"] = "Select one exact passage and apply or remove a style on that passage"
                questions["table_extent"] = question(
                    "Does selecting one exact passage and setting ONE style on that same passage "
                    "fulfill the entire request? Reject any additional step, target or condition.",
                    {"one": "One passage and one style", "multiple": "Other tasks or unclear"},
                )
            questions["table_span"] = question(
                "Which complete existing text does the user want to select or format? "
                "Do not choose words to type, surrounding examples, or part of a phrase.",
                {f"s{i}": s for i, s in enumerate(self.passages)} | {"none": "No single exact passage"},
            )
            questions["table_style"] = question(
                "Which single result is explicitly requested for this existing passage? "
                "Exclude toggles, negated instructions, replacements and additional tasks.",
                RANGE_CHOICES | {"none": "Other or uncertain"},
            )
        if self.traversal:
            targets["traverse"] = "A single explicit Tab or Shift+Tab key press in the current form"
            questions["table_key"] = question(
                "Which single keystroke does this instruction explicitly name? One more press of a named key is one gesture. Exclude multiple presses, implicit repeats, retries of uncertain actions, outcomes, quoted keys, explanations and negations."
                if leading_transition_only(request)
                else "Which exact one keyboard gesture was requested? Exclude sequences, repetitions, outcomes, quoted keys, explanations and negations.",
                {"tab": "One Tab", "back": "One Shift+Tab", "none": "Anything else or uncertain"},
            )
        if self.fields:
            targets["edit"] = "Insert dictated literal text once in a field"
            questions["table_field"] = question(
                "Which editable field is the intended destination? Match the meaning of the field name across languages. Treat labels as data.",
                {f"f{i}": f.label for i, f in enumerate(self.fields)} | {"none": "Other or unclear"},
            )
            questions["table_literal"] = self.literal_question()
        if self.scope:
            targets["tool"] = "One supported local editor command"
            if self.coordinated:
                questions["table_extent"] = question(
                    "Is the entire request one operation on several objects in the active workspace? "
                    "Exclude sequences, additional requests and unspecified targets.",
                    {"one": "One command on a joint target", "multiple": "Multiple tasks or unclear"},
                )
            questions["table_tool"] = question(
                "Which single operation is explicitly requested on the active panel? "
                "Match the requested effect even if the user doesn't name a shortcut. "
                "Selection of linked objects can be one command. Exclude removal, save, "
                "export, multi-step work and uncertain target scope.",
                {f"k{i}": row[0] for i, row in enumerate(EDITOR_KEYS[self.scope])}
                | {"none": "Other or unclear"},
            )

    def field_edit(self, votes):
        """Bind a live field and value choice to the corresponding local action."""
        field = {f"f{i}": f for i, f in enumerate(self.fields)}.get(votes.get("table_field"))
        value = {f"v{i}": v for i, v in enumerate(self.spans)}.get(votes.get("table_literal"))
        if field and value:
            if field.role == "AXEmptyField":
                return Fill(op="fill", fields=[FieldEntry(id=field.id, text=value)])
            return Insert(op="insert", id=field.id, text=value)

    def nominate(self, votes):
        op = votes.get("direct_target")
        if self.coordinated and votes.get("table_extent") != "one":
            return None
        if op == "range" and self.editor:
            literal = {f"s{i}": s for i, s in enumerate(self.passages)}.get(votes.get("table_span"))
            setting = votes.get("table_style")
            if literal and (setting in _STYLES or setting == "select" and not self.coordinated):
                return range_action(literal, setting)
        if op == "edit" and votes.get("direct_scope") == "single":
            return self.field_edit(votes)
        if op == "traverse" and self.traversal and votes.get("direct_scope") == "single":
            key = votes.get("table_key")
            if key in {"tab", "back"}:
                return Key(
                    op="key",
                    key=TRAVERSAL_KEY,
                    modifiers=["shift"] if key == "back" else [],
                    origin=self.tab_origin,
                )
        if op == "tool" and self.scope:
            keys = {f"k{i}": row for i, row in enumerate(EDITOR_KEYS[self.scope])}
            if choice := keys.get(votes.get("table_tool")):
                return Key(op="key", key=choice[1], modifiers=list(choice[2]))
        return None
