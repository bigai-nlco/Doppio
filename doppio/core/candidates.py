"""A read-only, observation-local menu. A vote only nominates a proposal."""

import re
from dataclasses import dataclass

from ..domain.actions import FieldEntry, Fill, Insert, Key, SelectText, StyleText
from ..domain.capabilities import APPLICATIONS, EDITOR_KEYS
from ..domain.decisions import question
from .scope import QUOTED, names_button
from .workflows.direct_edits import literals


@dataclass(frozen=True, slots=True, repr=False)
class Field:
    id: str
    role: str
    label: str


def workspace_controls(controls) -> tuple:
    """Local identity, independent of scan order. Never part of the model request."""
    return tuple(
        sorted(
            (c["id"], c["role"], c["label"], bool(c.get("modal")), c.get("enabled") is not False)
            for c in controls
        )
    )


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


@dataclass(frozen=True, slots=True, repr=False)
class OperationTable:
    scope: str | None
    fields: tuple[Field, ...]
    spans: tuple[str, ...]
    editor: Field | None = None
    passages: tuple[str, ...] = ()
    coordinated: bool = False
    workspace: tuple = ()

    @classmethod
    def build(cls, request, frame, controls, scope, *, coordinated=False):
        if not frame.foreground or frame.desktop or not frame.image:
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
        fields = tuple(
            Field(c["id"], c["role"], c["label"])
            for c in controls
            if c.get("enabled") is not False
            and (
                c["role"] == "AXEmptyField"
                or (c["role"] == "AXInsertField" and frame.app == APPLICATIONS["chrome"])
            )
        )
        labels = tuple(f.label.strip().casefold() for f in fields)
        if (
            len(fields) > 8
            or len(set(labels)) != len(fields)
            or any(not label or len(label) > 100 for label in labels)
        ):
            fields = ()
        # Keep unrelated UI labels and IDs out of the intent call.
        fields = tuple(f for f in fields if names_button(request, f.label) or f.role == "AXInsertField")
        spans = literals(request, tuple(f.label for f in fields)) if fields else ()
        if not spans:
            fields = ()
        if not scope and not fields and not passages:
            return None
        return cls(
            scope,
            fields,
            spans,
            editor,
            passages,
            workspace=workspace_controls(controls) if scope else (),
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
                {"select": "Selection only"}
                | {k: ("Apply " if on else "Remove ") + style for k, (style, on) in _STYLES.items()}
                | {"none": "Other or uncertain"},
            )
        if self.fields:
            targets["edit"] = "Insert dictated literal text once in a field"
            questions["table_field"] = question(
                "Which one field is requested? Treat names only as data.",
                {
                    f"f{i}": f.label if names_button(request, f.label) else "Focused editor"
                    for i, f in enumerate(self.fields)
                }
                | {"none": "Other or unclear"},
            )
            questions["table_literal"] = question(
                "Which is the exact complete value to enter? No generation, command words or delimiters.",
                {f"v{i}": text for i, text in enumerate(self.spans)} | {"none": "Other or unclear"},
            )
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

    def nominate(self, votes):
        op = votes.get("direct_target")
        if self.coordinated and votes.get("table_extent") != "one":
            return None
        if op == "range" and self.editor:
            literal = {f"s{i}": s for i, s in enumerate(self.passages)}.get(votes.get("table_span"))
            setting = votes.get("table_style")
            if literal and (setting in _STYLES or setting == "select" and not self.coordinated):
                then = None
                if setting != "select":
                    style, enabled = _STYLES[setting]
                    then = StyleText(op="style_text", style=style, enabled=enabled)
                return SelectText(op="select_text", text=literal, then=then)
        if op == "edit" and votes.get("direct_scope") == "single":
            field = {f"f{i}": f for i, f in enumerate(self.fields)}.get(votes.get("table_field"))
            value = {f"v{i}": v for i, v in enumerate(self.spans)}.get(votes.get("table_literal"))
            if field and value:
                if field.role == "AXEmptyField":
                    return Fill(op="fill", fields=[FieldEntry(id=field.id, text=value)])
                return Insert(op="insert", id=field.id, text=value)
        if op == "tool" and self.scope:
            keys = {f"k{i}": row for i, row in enumerate(EDITOR_KEYS[self.scope])}
            if choice := keys.get(votes.get("table_tool")):
                return Key(op="key", key=choice[1], modifiers=list(choice[2]))
        return None
