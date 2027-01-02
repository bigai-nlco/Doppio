"""Normalize provider image inputs without changing unit coordinates."""

import base64
import io
from dataclasses import dataclass, field

from PIL import Image, ImageDraw

from ..domain.actions import Overlay, Point


@dataclass(frozen=True, slots=True)
class TextDetail:
    """One magnified neighborhood on the original frame, with an invertible pixel map."""

    image: str = field(repr=False)
    size: tuple[int, int]
    origin: tuple[int, int]
    extent: tuple[int, int]
    anchor: tuple[int, int]

    @classmethod
    def crop(cls, image: str, point: Point):
        with Image.open(io.BytesIO(base64.b64decode(image, validate=True))) as source:
            if source.format not in ("PNG", "JPEG") or min(source.size) < 2:
                raise ValueError("Unsupported editor image")
            size = source.size
            w, h = min(432, source.width), min(144, source.height)
            x, y = round(point.x * (source.width - 1)), round(point.y * (source.height - 1))
            left = min(max(0, x - w // 2), source.width - w)
            top = min(max(0, y - h // 2), source.height - h)
            view = source.crop((left, top, left + w, top + h)).convert("RGB")
        buf = io.BytesIO()
        view.resize((w * 3, h * 3), Image.Resampling.LANCZOS).save(buf, format="PNG")
        return cls(base64.b64encode(buf.getvalue()).decode(), size, (left, top), (w, h), (x, y))

    def local_anchor(self) -> dict[str, float]:
        return {
            name: round((a - start) / (length - 1), 4)
            for name, a, start, length in zip("xy", self.anchor, self.origin, self.extent, strict=True)
        }

    def project(self, local: Point) -> Point | None:
        x = self.origin[0] + local.x * (self.extent[0] - 1)
        y = self.origin[1] + local.y * (self.extent[1] - 1)
        # Never turn a small correction into a jump to a different control.
        if abs(x - self.anchor[0]) > 48 or abs(y - self.anchor[1]) > 32:
            return None
        return Point(x=x / (self.size[0] - 1), y=y / (self.size[1] - 1))


def review_point(candidate: Overlay) -> tuple[float, float] | None:
    """Choose one unambiguous pointer tip, never a label attachment or control action."""
    targets = [
        mark.end or mark
        for mark in candidate.marks
        if mark.shape in {"ring", "arrow"} and not mark.target
    ]
    if len(targets) != 1:
        return None
    return targets[0].x, targets[0].y


def target_detail(image: str, point: tuple[float, float]) -> tuple[str, str]:
    """Pair an unmarked overview with a magnified, edge-safe crop of the same frame."""
    with Image.open(io.BytesIO(base64.b64decode(image, validate=True))) as source:
        if source.format not in ("PNG", "JPEG"):
            raise ValueError("Unsupported decision image")
        view = source.convert("RGB")
    width, height = view.size
    x, y = (round(v * (length - 1)) for v, length in zip(point, view.size, strict=True))
    # Keep adjacent icons in view at the edges. The marker follows the tip,
    # not the center of a crop that may have shifted to keep content visible.
    w, h = min(width, 240), min(height, 90)
    left = min(max(0, x - w // 2), width - w)
    top = min(max(0, y - h // 2), height - h)
    zoom = 4
    detail = view.crop((left, top, left + w, top + h)).resize(
        (w * zoom, h * zoom), Image.Resampling.LANCZOS
    )
    view.thumbnail((1248, 1120), Image.Resampling.LANCZOS)
    pad = 40
    result = Image.new(
        "RGB",
        (max(280, view.width, detail.width + 2 * pad), view.height + 2 * pad + max(200, detail.height)),
        "#202128",
    )
    result.paste(view, ((result.width - view.width) // 2, 0))
    dx, dy = (result.width - detail.width) // 2, view.height + pad
    result.paste(detail, (dx, dy))
    cx = dx + (x - left) * zoom + zoom // 2
    cy = dy + (y - top) * zoom + zoom // 2
    pen = ImageDraw.Draw(result)
    for i in (-1, 1):
        for j in (-1, 1):
            corner = [(cx + i * a, cy + j * b) for a, b in ((19, 34), (34, 34), (34, 19))]
            pen.line(corner, fill="white", width=7)
            pen.line(corner, fill="#ED008B", width=4)
    buf = io.BytesIO()
    result.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode(), "jpg"


def decision_image(image: str, *, preview: bool = False, compact: bool = False) -> tuple[str, str]:
    """Keep unit coordinates invariant across Jev's 280..1568 pixel input range."""
    with Image.open(io.BytesIO(base64.b64decode(image, validate=True))) as source:
        if source.format not in ("PNG", "JPEG"):
            raise ValueError("Unsupported decision image")
        if preview and max(source.size) > 2048:
            raise ValueError("Image too large for background preparation")
        # Closed movement choices need context and large-scale geometry, not
        # pixel aiming. Preserve the complete view including focus and overlays.
        limit = 768 if compact else 1568
        if min(source.size) >= 280 and max(source.size) <= limit:
            return image, "png" if source.format == "PNG" else "jpg"
        scale = max(280 / min(source.size), min(1, limit / max(source.size)))
        size = tuple(max(280, min(1568, round(v * scale))) for v in source.size)
        buf = io.BytesIO()
        source.convert("RGB").resize(size).save(buf, format="JPEG", quality=85)
        return base64.b64encode(buf.getvalue()).decode(), "jpg"
