"""Immutable, local observations. The change history contains metadata only."""

from dataclasses import dataclass, field
from enum import Enum, auto

from .context import Frame


class ScanStatus(Enum):
    PENDING = auto()
    PARTIAL = auto()
    INCOMPLETE = auto()
    COMPLETE = auto()


class ModalState(Enum):
    UNKNOWN = auto()
    PRESENT = auto()
    ABSENT = auto()


class ChangeKind(Enum):
    SURFACE_CHANGED = auto()
    FOREGROUND_CHANGED = auto()
    WINDOWS_CHANGED = auto()
    IMAGE_CHANGED = auto()
    CONTROLS_CHANGED = auto()
    MODAL_APPEARED = auto()
    MODAL_DISMISSED = auto()
    SCAN_PENDING = auto()
    SCAN_PARTIAL = auto()
    SCAN_INCOMPLETE = auto()
    SCAN_COMPLETED = auto()
    OBSERVATION_REVOKED = auto()


@dataclass(frozen=True, slots=True)
class SceneRevision:
    generation: object = field(repr=False)
    serial: int
    paint: int
    controls: int
    scan: int
    # Survives a speech commit barrier, unlike the per-generation timeline.
    environment: int = 0


@dataclass(frozen=True, slots=True, repr=False)
class SceneControl:
    id: str
    role: str
    label: str
    enabled: bool | None = None
    modal: bool | None = None
    tab_origin: bool | None = None


@dataclass(frozen=True, slots=True, repr=False)
class SceneWindow:
    key: str
    name: str
    front: bool


@dataclass(frozen=True, slots=True, repr=False)
class SceneSnapshot:
    frame: Frame
    revision: SceneRevision
    windows: tuple[SceneWindow, ...]
    controls: tuple[SceneControl, ...]
    service: str | None
    editor: bool
    shortcut_scope: str | None
    modal_state: ModalState
    scan_status: ScanStatus

    @property
    def modal_active(self) -> bool:
        return self.modal_state is ModalState.PRESENT

    @property
    def controls_complete(self) -> bool:
        return self.scan_status is ScanStatus.COMPLETE


@dataclass(frozen=True, slots=True)
class SceneChange:
    serial: int
    seq: int
    observed_at: float
    kinds: frozenset[ChangeKind]


@dataclass(frozen=True, slots=True)
class SceneDelta:
    """An incomplete range can never establish continuity."""

    changes: tuple[SceneChange, ...]
    complete: bool

    @property
    def kinds(self) -> frozenset[ChangeKind]:
        return frozenset(kind for change in self.changes for kind in change.kinds)


@dataclass(frozen=True, slots=True, repr=False)
class SceneDiff:
    """Endpoint facts only. Interval continuity belongs to SceneDelta."""

    same_surface: bool
    focus_changed: bool
    windows_changed: bool
    image_changed: bool
    modal_transition: tuple[ModalState, ModalState] | None
    scan_transition: tuple[ScanStatus, ScanStatus] | None
    controls_comparable: bool
    controls_added: tuple[SceneControl, ...] = ()
    controls_removed: tuple[SceneControl, ...] = ()
    controls_updated: tuple[tuple[SceneControl, SceneControl], ...] = ()


def scene_diff(before: SceneSnapshot, after: SceneSnapshot) -> SceneDiff:
    a, b = before.frame, after.frame
    same = (
        before.revision.generation is after.revision.generation
        and before.revision.serial <= after.revision.serial
        and a.seq <= b.seq
        and a.same_surface(b)
        and a.surface_seq == b.surface_seq
    )
    old = {c.id: c for c in before.controls}
    new = {c.id: c for c in after.controls}
    # A filtered inventory, duplicate ID or a change of modal scope can
    # hide a control. None of these establishes its removal.
    comparable = (
        same
        and before.controls_complete
        and after.controls_complete
        and before.modal_state is after.modal_state
        and len(old) == len(before.controls)
        and len(new) == len(after.controls)
    )
    return SceneDiff(
        same_surface=same,
        focus_changed=(a.foreground, a.app, a.window, a.target)
        != (b.foreground, b.app, b.window, b.target)
        or tuple(w.key for w in before.windows if w.front)
        != tuple(w.key for w in after.windows if w.front),
        windows_changed=before.windows != after.windows,
        image_changed=a.image != b.image,
        modal_transition=(before.modal_state, after.modal_state)
        if same and before.modal_state is not after.modal_state
        else None,
        scan_transition=(before.scan_status, after.scan_status)
        if same and before.scan_status is not after.scan_status
        else None,
        controls_comparable=comparable,
        controls_added=tuple(new[k] for k in sorted(new.keys() - old.keys())) if comparable else (),
        controls_removed=tuple(old[k] for k in sorted(old.keys() - new.keys())) if comparable else (),
        controls_updated=tuple(
            (old[k], new[k]) for k in sorted(old.keys() & new.keys()) if old[k] != new[k]
        )
        if comparable
        else (),
    )


@dataclass(frozen=True, slots=True)
class ModalAppeared:
    def matches(self, scene: SceneSnapshot) -> bool:
        return scene.controls_complete and scene.modal_active


@dataclass(frozen=True, slots=True)
class ScanCompleted:
    def matches(self, scene: SceneSnapshot) -> bool:
        return scene.controls_complete


@dataclass(frozen=True, slots=True, repr=False)
class ControlAvailable:
    control_id: str

    def matches(self, scene: SceneSnapshot) -> bool:
        return scene.controls_complete and sum(c.id == self.control_id for c in scene.controls) == 1


@dataclass(frozen=True, slots=True)
class HintsReady:
    """Navigation can use a partial route while waiting for editor controls."""

    route_only: bool = False

    def matches(self, scene: SceneSnapshot) -> bool:
        return scene.scan_status in (ScanStatus.PARTIAL, ScanStatus.COMPLETE) and (
            self.route_only or not scene.editor or bool(scene.controls)
        )


@dataclass(frozen=True, slots=True, repr=False)
class NewButton:
    excluded: frozenset[str]

    def matches(self, scene: SceneSnapshot) -> bool:
        return any(c.role == "AXButton" and c.id not in self.excluded for c in scene.controls)


SceneCondition = ModalAppeared | ScanCompleted | ControlAvailable | HintsReady | NewButton
