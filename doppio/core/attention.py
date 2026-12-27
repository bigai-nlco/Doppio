"""Local, read-only attention for one observed interval. No action or model API."""

import asyncio
from dataclasses import dataclass

from PIL import Image, ImageChops

from ..domain.decisions import Rejected
from ..domain.perception import ChangeKind, ModalState, SceneRevision, SceneSnapshot
from .perception import _outcome_image
from .ports import Perception


@dataclass(frozen=True, slots=True)
class VisualChange:
    """Coarse location in the shared image. Never an input target."""

    regions: tuple[str, ...]
    widespread: bool = False


def regional_change(before: str, after: str) -> VisualChange | None:
    """Inspect only two bounded images. Resizes and malformed data have no alignment."""
    a = _outcome_image(before)
    if a is None:
        return None
    b = _outcome_image(after)
    if b is None or a.size != b.size or min(a.size) < 9:
        return None
    # Use all channels, including nearly isoluminant changes. Thresholds
    # affect only where to look, never whether a view or action is valid.
    r, g, blue = ImageChops.difference(a, b).split()
    mask = ImageChops.lighter(ImageChops.lighter(r, g), blue).point(lambda x: 255 if x >= 32 else 0)
    grid = mask.resize((3, 3), Image.Resampling.BOX)
    ranked = []
    for row, y in enumerate(("top", "middle", "bottom")):
        for col, x in enumerate(("left", "center", "right")):
            weight = grid.getpixel((col, row))
            if weight:
                ranked.append((weight, f"{y}-{x}"))
    ranked.sort(key=lambda pair: -pair[0])
    if len(ranked) > 4:
        return VisualChange((), widespread=True)
    return VisualChange(tuple(region for _, region in ranked[:3]))


@dataclass(frozen=True, slots=True)
class Attention:
    revision: SceneRevision
    focus: str
    modal: ModalState
    scan: str
    changes: tuple[str, ...] = ()
    inventory: tuple[int, int, int] | None = None
    visual: VisualChange | None = None
    during_speech: bool = False

    def current(self, reader: Perception) -> bool:
        scene = reader.snapshot()
        return bool(
            scene and scene.revision == self.revision and scene.frame.foreground and scene.frame.image
        )

    def hint(self) -> dict:
        """Only categories, counts and coarse regions reach an existing request."""
        hint = dict(focus=self.focus, modal=self.modal.name.lower(), scan=self.scan)
        if self.changes:
            hint["during_speech" if self.during_speech else "since_last_view"] = list(self.changes)
        if self.inventory is not None:
            added, removed, updated = self.inventory
            hint["visible_controls"] = dict(added=added, removed=removed, updated=updated)
        if self.visual and self.visual.regions:
            hint["changed_regions"] = list(self.visual.regions)
        if self.visual and self.visual.widespread:
            hint["widespread_change"] = True
        return hint


def _focus(scene: SceneSnapshot, kinds: frozenset[ChangeKind], visual: VisualChange | None) -> str:
    if scene.modal_active:
        return "dialog"
    if scene.frame.review_blocked:
        return "unresolved_scan"
    if ChangeKind.MODAL_DISMISSED in kinds and scene.modal_state is ModalState.ABSENT:
        return "dialog_closed"
    if ChangeKind.CONTROLS_CHANGED in kinds and scene.controls_complete:
        return "controls"
    if visual and visual.regions:
        return "local_change"
    if ChangeKind.WINDOWS_CHANGED in kinds:
        return "windows"
    return "current_view"


def _categories(kinds: frozenset[ChangeKind]) -> tuple[str, ...]:
    return tuple(sorted(kind.name.lower() for kind in kinds))


async def attend(reader: Perception, before: SceneSnapshot | None, current: SceneSnapshot) -> Attention:
    """Analyze a previously authorized comparison. Never join unrelated surfaces."""
    latest = reader.snapshot()
    if (
        not latest
        or latest.revision != current.revision
        or not current.frame.foreground
        or current.frame.desktop
        or not current.frame.image
    ):
        raise Rejected("No foreground image for observation.")
    visual = inventory = None
    kinds = frozenset()
    if before:
        diff = reader.diff(before, current)
        history = reader.changes_since(before)
        if diff.same_surface and history.complete:
            kinds = history.kinds
            if diff.controls_comparable:
                inventory = (
                    len(diff.controls_added),
                    len(diff.controls_removed),
                    len(diff.controls_updated),
                )
            if diff.image_changed and not current.modal_active and not current.frame.review_blocked:
                visual = await asyncio.to_thread(
                    regional_change, before.frame.image, current.frame.image
                )
    result = Attention(
        current.revision,
        _focus(current, kinds, visual),
        current.modal_state,
        current.scan_status.name.lower(),
        _categories(kinds),
        inventory,
        visual,
    )
    if not result.current(reader):
        raise Rejected("View changed during visual analysis.")
    return result


def speech_attention(reader: Perception, start: SceneRevision | None) -> Attention | None:
    """Carry only categories across the commit barrier. Never retain an onset image."""
    scene = reader.snapshot()
    if start is None or not scene or not scene.frame.foreground or scene.frame.desktop:
        return None
    change = reader.changes_since(start)
    if not change.complete or not change.changes or ChangeKind.SURFACE_CHANGED in change.kinds:
        return None
    return Attention(
        scene.revision,
        _focus(scene, change.kinds, None),
        scene.modal_state,
        scene.scan_status.name.lower(),
        _categories(change.kinds),
        during_speech=True,
    )
