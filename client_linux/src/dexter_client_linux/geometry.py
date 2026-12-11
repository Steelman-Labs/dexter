"""Logical <-> physical coordinates for the KDE Wayland desktop.

KWin speaks in *logical* points: output geometry, window frames, the cursor, the
virtual desktop size and the absolute uinput pointer all live there.  The capture
backends speak in *physical* pixels: the xdg-desktop-portal Screenshot frame, the
ScreenCast stream and the Xwayland root window are sized in device pixels.

On a fractional scale (1.25 / 1.5 / 2.0) the two differ by the output
``devicePixelRatio``, so a logical rect must be scaled before it is used as a crop
box and cropped pixels must be scaled back before the model sees them.  This module
is the single place where that conversion lives; capture code asks a `Geometry`
instead of multiplying by a scale of its own.

Frame-relative mapping
----------------------
Both coordinate systems have their origin at the top-left corner of the virtual
desktop: a physical frame starts at (0, 0) with the first logical point of the
desktop, which is `Geometry.virtual.x/y`.  With every output at non-negative
coordinates (the usual layout) that origin is (0, 0) and the mapping is therefore a
plain multiplication by the output scale, exactly as the callers expect.

Mixed-scale desktops
--------------------
Every output can carry its own scale.  A rect that straddles a scale boundary cannot
be converted exactly by a single factor, because the compositor decides how the
physical frame packs differently scaled outputs.  The mapping here is exact while all
outputs touched by the rect share one scale (the common case) and an approximation
across a boundary: the output covering most of the rect wins (`best_output`).
Callers that care can detect the ambiguity with `Geometry.scales_for`.  A portal that
sizes its frame in logical points on some versions would also break the physical
assumption; callers see a frame smaller than ``virtual.w * scale`` and should fall
back to logical coordinates (documented gap, not guessed here).
"""
from __future__ import annotations

import math
from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from typing import Any

from vla_protocol import Rect


@dataclass(frozen=True)
class Output:
    """One KWin output: logical geometry plus its devicePixelRatio."""

    name: str
    x: int
    y: int
    w: int
    h: int
    scale: float = 1.0

    @property
    def rect(self) -> Rect:
        return Rect(x=self.x, y=self.y, w=self.w, h=self.h)


def outputs_from(report: dict[str, Any]) -> list[Output]:
    """Parse the KWin bridge ``outputs`` reply into logical outputs.

    ``scale`` is KWin's devicePixelRatio; a missing, zero or unparsable value falls
    back to 1.0, because a disabled output can report 0 and still occupy a rect.
    """
    outputs: list[Output] = []
    for item in report.get("outputs") or ():
        try:
            scale = float(item.get("scale"))
        except (TypeError, ValueError):
            scale = 0.0
        outputs.append(Output(
            name=str(item.get("name") or ""),
            x=int(item.get("x") or 0),
            y=int(item.get("y") or 0),
            w=int(item.get("w") or 0),
            h=int(item.get("h") or 0),
            scale=scale if scale > 0 else 1.0,
        ))
    return outputs


def union_rects(rects: Sequence[Rect]) -> Rect:
    """Smallest rect containing all `rects` (a rect covering every output)."""
    if not rects:
        raise ValueError("empty rect list")
    left = min(rect.x for rect in rects)
    top = min(rect.y for rect in rects)
    right = max(rect.x + rect.w for rect in rects)
    bottom = max(rect.y + rect.h for rect in rects)
    return Rect(x=left, y=top, w=right - left, h=bottom - top)


def best_output(outputs: Sequence[Output], rect: Rect) -> Output:
    """The output covering the largest area of `rect`.

    Ties keep the first output.  A rect that intersects no output (a gap between
    monitors, or a point outside the desktop) picks the output whose centre is closest:
    the caller still needs *a* pixel ratio and that one is the least wrong.
    """
    if not outputs:
        raise ValueError("no outputs to choose from")
    best = outputs[0]
    best_area = -1
    for output in outputs:
        area = _overlap_area(output.rect, rect)
        if area > best_area:
            best, best_area = output, area
    if best_area > 0:
        return best
    centre_x = rect.x + rect.w / 2
    centre_y = rect.y + rect.h / 2
    return min(
        outputs,
        key=lambda output: ((output.x + output.w / 2 - centre_x) ** 2
                           + (output.y + output.h / 2 - centre_y) ** 2),
    )


class Geometry:
    """Logical desktop made of `Output`s, able to convert rects for capture and clicks.

    `virtual` is the logical rect of the whole desktop (its origin may be negative
    when a monitor sits left of or above the primary one); it defaults to the bounding
    box of the outputs.
    """

    def __init__(self, outputs: Iterable[Output], virtual: Rect | None = None) -> None:
        self.outputs: tuple[Output, ...] = tuple(outputs)
        if virtual is not None:
            self.virtual: Rect = virtual
        elif self.outputs:
            self.virtual = union_rects([output.rect for output in self.outputs])
        else:
            raise ValueError("geometry needs at least one output or an explicit virtual rect")
        if self.virtual.w <= 0 or self.virtual.h <= 0:
            raise ValueError(f"the virtual desktop has an empty size: {self.virtual}")

    @classmethod
    def from_report(cls, report: dict[str, Any]) -> Geometry:
        """Build from the KWin bridge reply: `{"outputs": [...], "virtual": {w, h}}`.

        KWin reports the virtual desktop *size* only; its origin is the top-left of the
        output bounding box, so a monitor left of the primary one yields negative
        logical coordinates instead of a shifted desktop.
        """
        outputs = outputs_from(report)
        raw = report.get("virtual") or {}
        width = int(raw.get("w") or 0)
        height = int(raw.get("h") or 0)
        virtual: Rect | None = None
        if width > 0 and height > 0:
            virtual = Rect(
                x=min((output.x for output in outputs), default=0),
                y=min((output.y for output in outputs), default=0),
                w=width,
                h=height,
            )
        return cls(outputs, virtual)

    # -- queries ---------------------------------------------------------
    def contains(self, output: Output, point: tuple[int, int]) -> bool:
        """True when a logical point is inside the output (half-open bounds)."""
        x, y = point
        return (output.x <= x < output.x + output.w
                and output.y <= y < output.y + output.h)

    def output_at(self, point: tuple[int, int]) -> Output | None:
        """The output containing a logical point, or None for a gap/off-screen point."""
        for output in self.outputs:
            if self.contains(output, point):
                return output
        return None

    def output_for(self, rect: Rect) -> Output:
        """The output covering most of a logical rect (see `best_output`)."""
        return best_output(self.outputs, rect)

    def scale_for(self, rect: Rect) -> float:
        """The pixel ratio of the output covering most of a logical rect."""
        if not self.outputs:
            return 1.0
        return self.output_for(rect).scale

    def scales_for(self, rect: Rect) -> tuple[float, ...]:
        """Every distinct scale of the outputs a logical rect touches.

        More than one entry means the conversion of that rect is an approximation:
        the compositor packs differently scaled outputs in its own way.
        """
        return tuple(sorted({output.scale for output in self.outputs
                             if _overlap_area(output.rect, rect) > 0}))

    def uniform_scale(self) -> float | None:
        """The one scale of the desktop, or None when outputs disagree or are unknown."""
        scales = {output.scale for output in self.outputs}
        if len(scales) == 1:
            return scales.pop()
        return None

    def physical_rect(self, output: Output) -> Rect:
        """Where an output lands in the physical frame, as a top-left-relative rect."""
        left = _round((output.x - self.virtual.x) * output.scale)
        top = _round((output.y - self.virtual.y) * output.scale)
        right = _round((output.x + output.w - self.virtual.x) * output.scale)
        bottom = _round((output.y + output.h - self.virtual.y) * output.scale)
        return Rect(x=left, y=top, w=right - left, h=bottom - top)

    # -- conversions -----------------------------------------------------
    def logical_to_physical(self, rect: Rect) -> Rect:
        """Physical pixel rect covering a logical rect, relative to the frame origin.

        The scale of the output covering most of `rect` is used, so on a mixed-scale
        desktop a rect crossing the boundary is scaled as a whole (approximation, see
        the module docstring).  On a uniform desktop this is a plain multiplication,
        because `virtual` is (0, 0) whenever all outputs are at non-negative coords.
        """
        scale = self.scale_for(rect)
        left = _round((rect.x - self.virtual.x) * scale)
        top = _round((rect.y - self.virtual.y) * scale)
        right = _round((rect.x + rect.w - self.virtual.x) * scale)
        bottom = _round((rect.y + rect.h - self.virtual.y) * scale)
        return Rect(x=left, y=top, w=right - left, h=bottom - top)

    def physical_to_logical(self, rect: Rect) -> Rect:
        """Logical rect covered by a frame-relative physical rect (inverse mapping).

        The scale is chosen by overlapping `rect` with each output's physical footprint,
        so a mixed-scale crop is attributed to the output it shows most of.
        """
        scale = self.scale_for_physical(rect)
        left = _round(rect.x / scale) + self.virtual.x
        top = _round(rect.y / scale) + self.virtual.y
        right = _round((rect.x + rect.w) / scale) + self.virtual.x
        bottom = _round((rect.y + rect.h) / scale) + self.virtual.y
        return Rect(x=left, y=top, w=right - left, h=bottom - top)

    def scale_for_physical(self, rect: Rect) -> float:
        """Pixel ratio of the output that a frame-relative physical rect shows most of."""
        if not self.outputs:
            return 1.0
        best: Output | None = None
        best_area = -1
        for output in self.outputs:
            area = _overlap_area(self.physical_rect(output), rect)
            if area > best_area:
                best, best_area = output, area
        if best is None or best_area <= 0:
            # Outside every footprint (padding/rounding at a frame edge): fall back to
            # the logical heuristic, which is at worst one output away.
            return self.scale_for(rect)
        return best.scale

    def crop_plan(self, logical_rect: Rect) -> tuple[Rect, float]:
        """Physical crop box and scale for a logical rect.

        The box is relative to the frame origin (0, 0), i.e. ready for `Image.crop` or
        `Window.get_image`; `scale` is the pixel ratio it was built with, so a caller
        resizes the cropped frame to `logical_rect.w x logical_rect.h` when it is not
        1.0.  The box is never empty for a non-empty logical rect.
        """
        return self.logical_to_physical(logical_rect), self.scale_for(logical_rect)

    def click_point(self, point: tuple[int, int]) -> tuple[int, int]:
        """Clamp a logical point into the virtual desktop, where clicks are injected.

        The uinput pointer is an absolute device spanning the whole logical desktop, so
        the only thing that can go wrong is a point outside it (a window hanging past
        an edge, a stale cursor); clamping keeps the click on the desktop.
        """
        x = min(max(int(point[0]), self.virtual.x), self.virtual.x + self.virtual.w - 1)
        y = min(max(int(point[1]), self.virtual.y), self.virtual.y + self.virtual.h - 1)
        return x, y

    def __repr__(self) -> str:
        return f"Geometry(outputs={list(self.outputs)!r}, virtual={self.virtual!r})"


def _round(value: float) -> int:
    """Round half up, unlike `round`, so a negative edge does not drift twice."""
    return math.floor(value + 0.5)


def _overlap_area(a: Rect, b: Rect) -> int:
    width = min(a.x + a.w, b.x + b.w) - max(a.x, b.x)
    height = min(a.y + a.h, b.y + b.h) - max(a.y, b.y)
    if width <= 0 or height <= 0:
        return 0
    return width * height