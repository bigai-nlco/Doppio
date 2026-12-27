"""Consumer-specific freshness rules. Evidence never supplies desktop authority."""

import time
from dataclasses import dataclass

from ..domain.context import Frame
from ..domain.perception import SceneSnapshot
from .candidates import workspace_controls
from .ports import SceneReader


def intent_evidence(scene: SceneSnapshot | None) -> tuple:
    """Preserve every control property and window order, ignoring AX traversal order.

    A committed transcript may adopt its own preview across a turn barrier.
    The intent service checks transcript, task context and surface separately.
    """
    if scene is None:
        return ()
    return (
        scene.windows,
        scene.revision.environment,
        scene.revision.paint,
        scene.revision.controls,
        scene.scan_status,
        scene.modal_state,
        scene.shortcut_scope,
        scene.service,
        scene.editor,
        tuple(sorted(scene.controls, key=lambda c: c.id)),
    )


@dataclass(frozen=True, slots=True, repr=False)
class Observation:
    frame: Frame
    service: str | None
    scope: str | None
    controls: tuple
    revision: int
    paint: int
    generation: object
    modal: bool

    @classmethod
    def capture(cls, desktop: SceneReader, frame: Frame) -> "Observation":
        return cls(
            frame,
            desktop.service,
            desktop.shortcut_scope,
            workspace_controls(desktop.controls),
            desktop.control_revision,
            desktop.image_revision,
            desktop.generation,
            desktop.modal_active,
        )

    def current(self, desktop: SceneReader, *, transition=False) -> bool:
        """A verified native selection may change pixels on the same editor."""
        latest = desktop.frame
        return bool(
            latest
            and self.generation is desktop.generation
            and self.modal == desktop.modal_active
            and latest.review_blocked == self.frame.review_blocked
            and latest.foreground
            and latest.image
            and latest.surface_seq <= self.frame.seq
            and time.monotonic() - self.frame.received < 12
            and (
                latest.continues(self.frame)
                or (
                    self.frame.same_view(latest)
                    and latest.seq >= self.frame.seq
                    and latest.captured_at_ns == self.frame.captured_at_ns
                )
            )
            and (transition or self.paint == desktop.image_revision and self.frame.same_view(latest))
            and self.revision == desktop.control_revision
            and self.service == desktop.service
            and self.scope == desktop.shortcut_scope
            and self.controls == workspace_controls(desktop.controls)
        )


def reviewable(desktop: SceneReader, frame: Frame | None) -> bool:
    """Visual tasks can proceed without AX unless a known scan or dialog blocks them."""
    return bool(
        frame
        and frame.foreground
        and frame.image
        and not frame.review_blocked
        and desktop.modal_active is not True
    )


def same_control(action: dict, reviewed: Frame, current: Frame) -> bool:
    """Only an uninterrupted, unambiguous named target can survive a repaint."""
    if (
        not reviewed.same_surface(current)
        or current.surface_seq > reviewed.seq
        or current.seq < reviewed.seq
        or reviewed.review_blocked
        or current.review_blocked
        or reviewed.incomplete_seq != current.incomplete_seq
    ):
        return False
    if action["op"] == "fill" and len(action.get("fields", ())) == 1:
        key, roles = action["fields"][0]["id"], {"AXEmptyField"}
    elif action["op"] == "press":
        key, roles = action.get("id"), {"AXButton", "AXLink", "AXSearchResult"}
    elif action["op"] == "insert":
        key, roles = action.get("id"), {"AXInsertField"}
    else:
        return False
    original = [item for item in reviewed.bindings if item.id == key]
    latest = [item for item in current.bindings if item.id == key]
    return (
        len(original) == 1
        and latest == original
        and original[0].role in roles
        and all(
            sum(
                b.role == original[0].role and b.label.casefold() == original[0].label.casefold()
                for b in view.bindings
            )
            == 1
            for view in (reviewed, current)
        )
    )
