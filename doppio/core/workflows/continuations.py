"""Bind completion choices to the same finite operations used at intent time."""

from ...domain.actions import Action, Key, Open, Press, Scroll, SelectText
from ...domain.capabilities import EDITOR_KEYS, PARENT_SERVICE
from ..candidates import RANGE_CHOICES, OperationTable, style_action
from .context import Work
from .windows import WindowRoute


def choices(work: Work, text: str, allowed: set[str]) -> dict[str, tuple[str, Action]]:
    desktop = work.desktop
    frame = desktop.frame
    if not frame or not frame.foreground or desktop.modal_active or frame.desktop:
        return {}
    offered = {}
    attempted = [item.get("action") for item in work.state.history if item.get("turn") == work.ui.turn]

    def add(key, label, action):
        if not action or action.op not in allowed:
            return
        if not isinstance(action, (Key, Scroll)) and action.model_dump() in attempted:
            return
        offered[key] = (label, action)

    for key in ("pageup", "pagedown"):
        add(key, "Move one screen with " + key, Key(op="key", key=key))
    for i, c in enumerate(desktop.controls):
        if (
            c["role"] == "AXButton"
            and c.get("enabled") is not False
            and not c.get("window_action")
            and not frame.controls_incomplete
        ):
            add(f"b{i}", "Press button " + c["label"][:96], Press(op="press", id=c["id"]))
    if frame.document_focus or desktop.service or desktop.editor:
        for n in range(1, 13):
            for direction, sign in (("up", 1), ("down", -1)):
                add(
                    f"scroll_{direction}_{n}",
                    f"Scroll {direction} {n} lines",
                    Scroll(op="scroll", x=0.5, y=0.5, lines=n * sign),
                )

    route = WindowRoute.snapshot(frame, desktop.windows, work.state.task_window)
    if route:
        route.nominate(desktop.controls)
        if route.focused_document:
            route.edit_scope = "exact"
            route.offer_literals(text)
            for key, literal in route.dictation.items():
                route.document_intent = key
                add(key, f"Insert exactly {literal!r} once at the caret", route.document_action(work))
            if route.passage:
                route.document_intent = "select"
                add(
                    "select",
                    f"Select the existing passage {route.passage!r}",
                    route.document_action(work),
                )
            if frame.document_focus and work.state.screen_answer:
                route.document_intent = "select_read"
                add("select_read", "Select the exact passage just read", route.document_action(work))
    selection = work.state.selection
    if selection and selection.current(frame) and selection.turn in {work.ui.turn, work.ui.turn - 1}:
        for key, label in RANGE_CHOICES.items():
            if key != "select":
                add(key, label + " on the verified selection", style_action(key))

    table = OperationTable.build(text, frame, desktop.controls, desktop.shortcut_scope)
    if table:
        for i, field in enumerate(table.fields):
            for j, literal in enumerate(table.spans):
                action = table.field_edit({"table_field": f"f{i}", "table_literal": f"v{j}"})
                add(f"edit_{i}_{j}", f"Enter {literal!r} once in {field.label!r}", action)
        if table.tab_origin:
            for key, label in (("tab", "Next field"), ("back", "Previous field")):
                add(
                    key,
                    label,
                    table.nominate(
                        {"direct_target": "traverse", "direct_scope": "single", "table_key": key}
                    ),
                )
        if table.scope:
            for i, (label, _, _) in enumerate(EDITOR_KEYS[table.scope]):
                add(f"k{i}", label, table.nominate({"direct_target": "tool", "table_tool": f"k{i}"}))
        for i, passage in enumerate(table.passages):
            if len(passage) <= 120 and not any(
                isinstance(a, SelectText) and a.text == passage for _, a in offered.values()
            ):
                add(
                    f"s{i}",
                    f"Select existing text {passage!r}",
                    table.nominate(
                        {"direct_target": "range", "table_span": f"s{i}", "table_style": "select"}
                    ),
                )
    for i, target in enumerate(
        sorted(work.settings.applications.difference(PARENT_SERVICE, {"photobooth"}))
    ):
        add(f"d{i}", "Open " + target, Open(op="open", target=target))
    return offered
