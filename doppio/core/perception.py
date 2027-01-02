"""Small image proposals from visible pixels only. No access to page data or the target generator."""

import base64
import hashlib
import io
import re
from dataclasses import dataclass, field

from PIL import Image, ImageChops, ImageDraw

from ..domain.actions import RegionCondition
from ..domain.context import AreaFingerprint


@dataclass(frozen=True, slots=True)
class LinkPanel:
    image: str = field(repr=False)
    points: dict[str, tuple[float, float]]


# Merge glyphs across modest gaps in one row, never across line breaks.
_INK = re.compile(rb"\xff+(?:\x00{1,12}\xff+)*")


def _title_boxes(mask: Image.Image) -> list[tuple[int, int, int, int]]:
    """Propose text-like bands. The projector cannot decide what any text means."""
    width, height = mask.size
    data = mask.tobytes()
    bands: list[list[int]] = []
    for y in range(height // 9, height - 2):
        offset = y * width
        for ink in _INK.finditer(data, offset, offset + width):
            left, right = ink.start() - offset, ink.end() - offset
            if right - left < 14 or right - left > 0.88 * width:
                continue
            for box in reversed(bands):
                if box[3] >= y - 1 and left < box[2] and box[0] < right:
                    box[0], box[2], box[3] = min(left, box[0]), max(right, box[2]), y + 1
                    break
            else:
                bands.append([left, y, right, y + 1])
                if len(bands) > 400:
                    return []
    # A glyph can split at an ascender, then rejoin on a lower scanline.
    # Merge overlapping fragments before deciding which bands look like titles.
    merged: list[list[int]] = []
    for left, top, right, bottom in bands:
        for i in range(len(merged) - 1, -1, -1):
            x0, y0, x1, y1 = merged[i]
            if min(bottom, y1) <= max(top, y0) or min(right, x1) < max(left, x0):
                continue
            left, top, right, bottom = min(left, x0), min(top, y0), max(right, x1), max(bottom, y1)
            del merged[i]
        merged.append([left, top, right, bottom])
    boxes = []
    for left, top, right, bottom in merged:
        width_px, height_px = right - left, bottom - top
        if not (5 <= height_px <= 52 and 1.4 * height_px < width_px < 0.88 * width):
            continue
        if left < 3 or right >= width - 3 or bottom >= height - 3:
            continue
        sample = mask.crop((left, top, right, bottom))
        if not 0.08 < sample.histogram()[255] / (width_px * height_px) < 0.79:
            continue
        boxes.append((left, top, right, bottom))
    # Prefer larger headings over inline links, then present them in reading order.
    boxes.sort(key=lambda b: b[1] - b[3])
    return sorted(boxes[:7], key=lambda b: (b[1], b[0]))


def link_panel(image: str) -> LinkPanel | None:
    """Show the model a finite choice of marked titles and the site information above."""
    if not image or len(image) > 3_000_000:
        return None
    try:
        with Image.open(io.BytesIO(base64.b64decode(image, validate=True))) as source:
            if source.format not in ("JPEG", "PNG") or min(source.size) < 200 or max(source.size) > 2048:
                return None
            view = source.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        return None
    red, green, blue = view.split()
    mask = ImageChops.subtract(blue, ImageChops.lighter(red, green)).point(
        lambda value: 255 if value >= 18 else 0
    )
    boxes = _title_boxes(mask)
    if not boxes:
        return None
    width, height = view.size
    sheet = Image.new("RGB", (940, max(280, 194 * len(boxes))), "#282934")
    pen = ImageDraw.Draw(sheet)
    points = {}
    for i, (left, top, right, bottom) in enumerate(boxes):
        line = bottom - top
        name = f"L{i + 1}"
        x0, y0 = max(0, left - 2 * line), max(0, top - 5 * line)
        x1, y1 = min(width, max(right + line, left + 34 * line)), min(height, bottom + 2 * line)
        crop = view.crop((x0, y0, x1, y1))
        scale = min(856 / crop.width, 180 / crop.height, 3.5)
        size = round(scale * crop.width), round(scale * crop.height)
        dy = 194 * i + 6
        sheet.paste(crop.resize(size, Image.Resampling.LANCZOS), (76, dy))
        pen.text((8, dy + 64), name, fill="white", font_size=30)
        pen.rectangle(
            (
                76 + (left - x0) * scale - 3,
                dy + (top - y0) * scale - 3,
                76 + (right - x0) * scale + 3,
                dy + (bottom - y0) * scale + 3,
            ),
            outline="#e00079",
            width=2,
        )
        points[name] = ((left + right) / (2 * width), (top + bottom) / (2 * height))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=91)
    return LinkPanel(base64.b64encode(buf.getvalue()).decode("ascii"), points)


def editor_comparison(before: str, after: str) -> str | None:
    """A before/after pair for visual verification only. Ignore tiny hover and caret changes."""
    frames = []
    for encoded in (before, after):
        if not encoded or len(encoded) > 3_000_000:
            return None
        try:
            with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as source:
                if (
                    source.format not in ("JPEG", "PNG")
                    or not 128 <= min(source.size) <= max(source.size) <= 2048
                ):
                    return None
                frames.append(source.convert("RGB"))
        except (OSError, ValueError, Image.DecompressionBombError):
            return None
    if frames[0].size != frames[1].size:
        return None
    delta = ImageChops.difference(*frames).convert("L")
    width, height = delta.size
    if sum(delta.histogram()[32:]) < width * height * 0.001:
        return None
    for frame in frames:
        frame.thumbnail((1060, 650), Image.Resampling.LANCZOS)
    w, h = frames[0].size
    sheet = Image.new("RGB", (w, h * 2 + 8), "#444444")
    sheet.paste(frames[0])
    sheet.paste(frames[1], (0, h + 8))
    buf = io.BytesIO()
    sheet.save(buf, "JPEG", quality=91)
    return base64.b64encode(buf.getvalue()).decode("ascii")


def _outcome_image(encoded: str) -> Image.Image | None:
    if not encoded or len(encoded) > 3_000_000:
        return None
    try:
        with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as source:
            if source.format in ("JPEG", "PNG") and max(source.size) <= 2048:
                return source.convert("RGB")
    except (OSError, ValueError, Image.DecompressionBombError):
        pass
    return None


def changed_area(before: str, after: str) -> AreaFingerprint | None:
    """Keep a digest of the entire bounding box, including vacated pixels."""
    a, b = _outcome_image(before), _outcome_image(after)
    if a is None or b is None or a.size != b.size:
        return None
    box = ImageChops.difference(a, b).getbbox()
    if not box or box == (0, 0, *a.size):
        return None
    return AreaFingerprint(a.size, box, hashlib.sha256(a.crop(box).tobytes()).digest())


def area_matches(image: str, area: AreaFingerprint) -> bool:
    view = _outcome_image(image)
    return bool(
        view
        and view.size == area.size
        and hashlib.sha256(view.crop(area.box).tobytes()).digest() == area.digest
    )


def region_sample(image: str, region: RegionCondition) -> tuple[tuple[int, int], bytes] | None:
    """Bound decoding as for outcome checks. Never return a crop to the model."""
    view = _outcome_image(image)
    if not view:
        return None
    left, top = round(region.x * view.width), round(region.y * view.height)
    right = round((region.x + region.width) * view.width)
    bottom = round((region.y + region.height) * view.height)
    if left >= right or top >= bottom:
        return None
    crop = view.crop((left, top, right, bottom))
    return view.size, crop.convert("L").resize((64, 36), Image.Resampling.BOX).tobytes()


def _mask_blink(
    origin: Image.Image,
    current: Image.Image,
    previous: Image.Image,
    target: tuple[float, float] | None = None,
) -> bool:
    """Exclude a small alternating region only outside the observed edit.

    The two candidate frames must be byte-identical outside the mask. One
    variant must match the original throughout the region and its margin.
    No similarity threshold is used for pixels supporting the result.
    """
    if previous.size != current.size:
        return False
    box = ImageChops.difference(previous, current).getbbox()
    if not box:
        return False
    x, y, right, bottom = box
    w, h = current.size
    if target:
        # Never mask a change around the last pointer target. This veto
        # supplements the global comparison and supplies no authority.
        px, py = target[0] * (w - 1), target[1] * (h - 1)
        radius = max(24, round(min(w, h) * 0.05))
        if x - radius <= px <= right + radius and y - radius <= py <= bottom + radius:
            return False
    if right - x > w / 8 or bottom - y > h / 8 or (right - x) * (bottom - y) > w * h / 200:
        return False
    margin = (max(0, x - 16), max(0, y - 16), min(w, right + 16), min(h, bottom + 16))
    original = origin.crop(margin)
    if all(ImageChops.difference(original, view.crop(margin)).getbbox() for view in (previous, current)):
        return False
    # The same mask appears on BOTH sides. Removing the only difference
    # must not manufacture evidence where there was no other change.
    for view in (origin, current):
        view.paste((96, 96, 96), box)
    return True


def outcome_evidence(
    before: str, after: str, previous: str = "", target: tuple[float, float] | None = None
) -> tuple[str | None, bool]:
    """Build a comparison and say whether it covers both observed variants."""
    pair, masked, _ = outcome_panel(before, after, previous, target)
    return pair, masked


def _detail_region(delta: Image.Image) -> tuple[int, int, int, int] | None:
    """Choose a localized detail for inspection, never an input point or verdict."""
    w, h = delta.size
    if w < 880 or h < 480:
        return None
    # Ignore compression noise only for choosing the detail. Keep both full
    # views and sample exactly the same unmodified area in each.
    box = delta.convert("L").point(lambda v: 255 if v >= 40 else 0).getbbox()
    if not box:
        return None
    left, top, right, bottom = box
    if right - left > 160 or bottom - top > 196:
        return None
    x = min(max((left + right) // 2 - 112, 0), w - 224)
    y = min(max((top + bottom) // 2 - 128, 0), h - 256)
    return x, y, x + 224, y + 256


def outcome_panel(
    before: str,
    after: str,
    previous: str = "",
    target: tuple[float, float] | None = None,
    *,
    detail: bool = False,
) -> tuple[str | None, bool, bool]:
    """Build a read-only pair, optionally showing a small change at higher resolution."""
    origin, current = _outcome_image(before), _outcome_image(after)
    if origin is None or current is None or origin.size != current.size:
        return None, False, False
    prior = _outcome_image(previous) if previous else None
    masked = prior is not None and _mask_blink(origin, current, prior, target)
    region = _detail_region(ImageChops.difference(origin, current)) if detail and not masked else None
    crops = [v.crop(region) for v in (origin, current)] if region else []
    for view in (origin, current):
        view.thumbnail((1140 if region else 1568, 776), Image.Resampling.LANCZOS)
    if not ImageChops.difference(origin, current).getbbox():
        return None, False, False
    width, height = origin.size
    zoom = min(416 / 224, height / 256)
    extra = round(224 * zoom) + 12 if crops and zoom > 1 else 0
    pair = Image.new("RGB", (max(width + extra, 280), max(height * 2 + 12, 280)), "#424242")
    for index, view in enumerate((origin, current)):
        y = index * (height + 12)
        pair.paste(view, (0, y))
        if extra:
            size = (extra - 12, round(256 * zoom))
            pair.paste(
                crops[index].resize(size, Image.Resampling.NEAREST),
                (width + 12, y + (height - size[1]) // 2),
            )
    data = io.BytesIO()
    pair.save(data, "JPEG", quality=91)
    return base64.b64encode(data.getvalue()).decode("ascii"), masked, bool(extra)


def outcome_comparison(before: str, after: str, *, detail: bool = False) -> str | None:
    """Two bounded, full views of one surface. Never map input coordinates from this image."""
    return outcome_panel(before, after, detail=detail)[0]


def edit_comparison(before: str, after: str) -> str | None:
    """Stack the same local region before and after a change. No OCR or expected text."""
    frames = []
    for encoded in (before, after):
        with Image.open(io.BytesIO(base64.b64decode(encoded, validate=True))) as source:
            if source.format not in ("JPEG", "PNG") or max(source.size) > 2048:
                return None
            frames.append(source.convert("RGB"))
    if frames[0].size != frames[1].size:
        return None
    delta = ImageChops.difference(*frames).convert("L").point(lambda x: 255 if x > 40 else 0)
    bounds = delta.getbbox()
    if not bounds:
        return None
    left, top, right, bottom = bounds
    # Avoid treating a cursor blink, scrolling, or a major layout change as an insertion.
    if right - left < 5 or bottom - top < 5 or bottom - top > 360:
        return None
    w, h = delta.size
    region = max(0, left - 240), max(0, top - 65), min(w, right + 180), min(h, bottom + 65)
    first, last = [im.crop(region) for im in frames]
    scale = min(2, 1350 / first.width, 680 / first.height)
    width, height = max(1, round(first.width * scale)), max(1, round(first.height * scale))
    pair = Image.new("RGB", (max(width, 280), max(280, 2 * height + 12)), "#565656")
    for i, frame in enumerate((first, last)):
        pair.paste(frame.resize((width, height), Image.Resampling.LANCZOS), (0, i * (height + 12)))
    buffer = io.BytesIO()
    pair.save(buffer, "JPEG", quality=94)
    return base64.b64encode(buffer.getvalue()).decode("ascii")


def islands(image: str) -> list[dict]:
    with Image.open(io.BytesIO(base64.b64decode(image, validate=True))) as source:
        w = 256
        h = max(1, min(384, round(w * source.height / source.width)))
        r, g, b = source.convert("RGB").resize((w, h)).split()
    hi = ImageChops.lighter(ImageChops.lighter(r, g), b)
    lo = ImageChops.darker(ImageChops.darker(r, g), b)
    mask = ImageChops.subtract(hi, lo).point(lambda v: 255 if v > 100 else 0)
    pixels = bytearray(mask.tobytes())
    found = []
    for i, value in enumerate(pixels):
        if not value:
            continue
        queue = [i]
        pixels[i] = 0
        xs, ys = [], []
        for index in queue:
            x, y = index % w, index // w
            xs.append(x)
            ys.append(y)
            for j in (index - 1, index + 1, index - w, index + w):
                if 0 <= j < len(pixels) and pixels[j] and abs(j % w - x) <= 1:
                    pixels[j] = 0
                    queue.append(j)
        count = len(xs)
        if not 10 <= count <= w * h * 0.06:
            continue
        dx, dy = max(xs) - min(xs) + 1, max(ys) - min(ys) + 1
        if not 0.65 < dx / dy < 1.55 or count / (dx * dy) < 0.48:
            continue
        cx, cy = int(sum(xs) / count), int(sum(ys) / count)
        found.append(
            {
                "x": (cx + 0.5) / w,
                "y": (cy + 0.5) / h,
                "rgb": [c.getpixel((cx, cy)) for c in (r, g, b)],
                "width": dx,
                "height": dy,
                "pixels": count,
            }
        )
    return sorted(found, key=lambda a: -a["pixels"])[:10]


def describe_target(candidate: dict, *, compact: bool = False) -> str:
    """Explain a connected component using only measured color, fill and position."""
    from colorsys import rgb_to_hsv

    rgb = candidate["rgb"]
    hue, saturation, light = rgb_to_hsv(*(v / 255 for v in rgb))
    hues = (
        "red",
        "orange",
        "yellow",
        "lime",
        "green",
        "teal",
        "cyan",
        "azure",
        "blue",
        "violet",
        "magenta",
        "pink",
    )
    color = hues[round(hue * len(hues)) % len(hues)]
    if saturation < 0.2 or light < 0.15:
        color = "neutral"
    fill = candidate["pixels"] / (candidate["width"] * candidate["height"])
    if 0.66 <= fill <= 0.9:
        shape = "roughly round disk"
    elif fill > 0.9:
        shape = "rectangular patch"
    else:
        shape = "irregular patch"
    if compact:
        return f"single {color} {shape.removeprefix('roughly round ')}"
    return (
        f"isolated {color} {shape}, RGB {tuple(rgb)}, "
        f"center ({candidate['x']:.2f}, {candidate['y']:.2f})"
    )
