"""Brief foreground thumbnails for questions only. No dispatch or verification interface."""

import asyncio
import base64
import io
import time
from collections import deque
from dataclasses import replace

from PIL import Image

from ...domain.context import Frame
from ...domain.tasks import surface
from .evidence import comparison

LIFETIME = 2.0


def _thumbnail(image: str) -> str:
    try:
        with Image.open(io.BytesIO(base64.b64decode(image, validate=True))) as view:
            if view.format not in {"JPEG", "PNG"} or max(view.size) > 2048:
                return ""
            view.draft("RGB", (480, 270))
            view.thumbnail((480, 270))
            buf = io.BytesIO()
            view.convert("RGB").save(buf, "JPEG", quality=75)
            return base64.b64encode(buf.getvalue()).decode("ascii") if buf.tell() <= 96000 else ""
    except (ValueError, OSError, Image.DecompressionBombError):
        return ""


class VisualWindow:
    """One encode in flight and one replaceable pending paint. Heartbeats never refresh age."""

    def __init__(self):
        self.frames: deque[Frame] = deque(maxlen=8)
        self.binding = None
        self._worker: asyncio.Task | None = None
        self._pending: Frame | None = None
        self._timer: asyncio.TimerHandle | None = None
        self._generation = 0

    def clear(self):
        self._generation += 1
        self.binding = self._pending = None
        self.frames.clear()
        if self._timer:
            self._timer.cancel()
            self._timer = None

    async def drain(self):
        if self._worker:
            await asyncio.shield(self._worker)

    def _expire(self):
        self._timer = None
        now = time.monotonic()
        while self.frames and self.frames[0].received + LIFETIME <= now:
            self.frames.popleft()
        if self.frames:
            self._timer = asyncio.get_running_loop().call_later(
                self.frames[0].received + LIFETIME - now, self._expire
            )

    def observe(self, prior: Frame | None, frame: Frame, binding: tuple):
        if not surface(frame) or frame.controls_incomplete or frame.desktop_unavailable:
            self.clear()
            return
        if (
            self.binding != binding
            or not frame.same_surface(prior)
            or (prior and prior.surface_seq != frame.surface_seq)
        ):
            self.clear()
            self.binding = binding
        if frame.same_view(prior):
            return
        if prior and frame.same_surface(prior) and not frame.continues(prior):
            self.clear()
            return
        if len(frame.image) > 3_000_000 or not frame.image.startswith(("/9j/", "iVBOR")):
            return
        self._pending = replace(frame, bindings=(), transition=None)
        if not self._worker or self._worker.done():
            self._worker = asyncio.create_task(self._encode())

    async def _encode(self):
        while self._pending:
            frame, self._pending = self._pending, None
            generation = self._generation
            if time.monotonic() - frame.received >= LIFETIME:
                continue
            image = await asyncio.to_thread(_thumbnail, frame.image)
            if image and generation == self._generation and time.monotonic() - frame.received < LIFETIME:
                self.frames.append(replace(frame, image=image))
                if not self._timer:
                    self._expire()

    def previous(self, current: Frame, binding: tuple, paint: int) -> list[Frame]:
        if self.binding != binding or current.controls_incomplete or not surface(current):
            return []
        now = time.monotonic()
        eligible = [
            f
            for f in self.frames
            if f.seq < paint
            and current.continues(f)
            and current.surface_seq == f.surface_seq
            and 0 <= now - f.received < LIFETIME
            and (f.captured_at_ns is None or current.captured_at_ns - f.captured_at_ns < 2_000_000_000)
        ]
        return [eligible[0], eligible[-1]] if len(eligible) > 1 else eligible

    async def render(
        self, current: Frame, binding: tuple, paint: int
    ) -> tuple[str, list[int], float | None]:
        frames = self.previous(current, binding, paint)
        if frames:
            generation = self._generation
            sheet = await asyncio.to_thread(comparison, [*frames, current])
            now = time.monotonic()
            if sheet and generation == self._generation and now - frames[0].received < LIFETIME:
                return (
                    sheet,
                    [round((now - f.received) * 1000) for f in frames],
                    frames[0].received + LIFETIME,
                )
        return current.image, [], None
