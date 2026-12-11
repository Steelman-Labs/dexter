"""One-still screen capture for the toolbox.

Three roads to the same picture, chosen by what the target is:

    X11 window      XGetImage, ~40 ms, exact pixels, no portal at all
    native Wayland  portal Screenshot (whole desktop) cut to the window frame, ~0.9 s
    desktop         portal Screenshot as is

ScreenCast is deliberately not used here: a still does not need 30 fps, and the
screenshot portal never shows a permission dialog.
"""
from __future__ import annotations

import math
import time
from dataclasses import dataclass

import numpy as np
from vla_protocol import Rect

from .geometry import Geometry


@dataclass
class Still:
    pixels: np.ndarray  # HxWx4 BGRX
    rect: Rect
    backend: str
    seconds: float

    @property
    def size(self) -> tuple[int, int]:
        return (int(self.pixels.shape[1]), int(self.pixels.shape[0]))


def rect_of(window: dict) -> Rect:
    return Rect(x=int(window["x"]), y=int(window["y"]), w=int(window["w"]), h=int(window["h"]))


def window_frame(bridge, title: str) -> Rect:
    """KWin's frameGeometry for the first window whose title contains `title`."""
    wanted = title.lower()
    for window in bridge.windows().get("windows", []):
        if wanted in (window.get("title") or "").lower():
            return Rect(x=int(window["x"]), y=int(window["y"]),
                        w=int(window["w"]), h=int(window["h"]))
    raise ValueError(f"no window whose title contains {title!r}")


def x11_rect_for(rect: Rect, tolerance: int = 40, scale: float = 1.0,
                 origin: tuple[int, int] = (0, 0)) -> Rect | None:
    """The Xwayland client rect (logical) that belongs to a KWin frame rect."""
    try:
        from .x11 import _open_display, window_rect
    except Exception:
        return None
    display = None
    try:
        display = _open_display(scale)
        root = display.screen().root
        for candidate in root.query_tree().children:
            try:
                where = window_rect(display, candidate, scale, origin)
            except Exception:
                continue
            if (abs(where.x - rect.x) <= tolerance and abs(where.y - rect.y) <= tolerance
                    and abs(where.w - rect.w) <= tolerance and abs(where.h - rect.h) <= tolerance):
                return where
    except Exception:
        return None
    finally:
        if display is not None:
            try:
                display.close()
            except Exception:
                pass
    return None


def _grab_x11(rect: Rect | None = None, title: str | None = None,
              tolerance: int = 40, scale: float = 1.0,
              origin: tuple[int, int] = (0, 0)) -> Still | None:
    """XGetImage of an Xwayland window, matched by logical frame geometry.

    Pixels come back physical and are reduced to the logical rect when the output is
    scaled, so a Still is always logical pixels plus a logical rect, like its portal
    twin.  With scale 1.0 (and a (0, 0) desktop origin) this is the previous behaviour.
    """
    try:
        from .x11 import _open_display, find_window, window_rect
    except Exception:
        return None
    display = None
    started = time.time()
    try:
        display = _open_display(scale)
        window = None
        if rect is not None:
            root = display.screen().root
            for candidate in root.query_tree().children:
                try:
                    where = window_rect(display, candidate, scale, origin)
                except Exception:
                    continue
                if (abs(where.x - rect.x) <= tolerance and abs(where.y - rect.y) <= tolerance
                        and abs(where.w - rect.w) <= tolerance and abs(where.h - rect.h) <= tolerance):
                    window = candidate
                    break
        if window is None and title:
            window = find_window(display, title)
        if window is None:
            return None
        logical = window_rect(display, window, scale, origin)
        physical = window_rect(display, window)
        image = window.get_image(0, 0, physical.w, physical.h, 2, 0xFFFFFFFF)
        pixels = np.frombuffer(image.data, dtype=np.uint8).reshape(
            physical.h, physical.w, 4)
        pixels = numpy_copy(pixels)
        if (physical.w, physical.h) != (logical.w, logical.h):
            pixels = _resize_bgrx(pixels, logical.w, logical.h)
        return Still(pixels=pixels, rect=logical, backend="x11",
                     seconds=time.time() - started)
    finally:
        if display is not None:
            try:
                display.close()
            except Exception:
                pass


def numpy_copy(pixels) -> np.ndarray:
    return np.array(pixels, copy=True)


def _resize_bgrx(pixels: np.ndarray, width: int, height: int) -> np.ndarray:
    """LANCZOS-downscale physical pixels to logical size, keeping the BGRX layout."""
    from PIL import Image

    image = Image.fromarray(pixels[:, :, :3][:, :, ::-1], "RGB")
    image = image.resize((width, height), Image.LANCZOS)
    rgb = np.asarray(image)
    resized = np.empty((height, width, 4), dtype=np.uint8)
    resized[:, :, :3] = rgb[:, :, ::-1]
    resized[:, :, 3] = 255
    return resized


def _bridge_geometry(bridge) -> Geometry | None:
    """KWin's output layout, or None when the bridge cannot describe it (old KWin)."""
    if bridge is None:
        return None
    try:
        return Geometry.from_report(bridge.outputs())
    except Exception:
        return None


def _scale_for(geometry: Geometry | None, rect: Rect | None) -> float:
    """DevicePixelRatio of the output holding `rect`, 1.0 when unknown."""
    if geometry is None or rect is None:
        return 1.0
    return geometry.scale_for(rect)


def _origin(geometry: Geometry | None) -> tuple[int, int]:
    """Logical top-left corner of the desktop: non-zero if a monitor sits left/top."""
    if geometry is None:
        return (0, 0)
    return geometry.virtual.x, geometry.virtual.y


def _plain_crop(rect: Rect, scale: float) -> Rect:
    """Physical crop box for a logical rect when the desktop origin is assumed (0, 0)."""
    left = math.floor(rect.x * scale + 0.5)
    top = math.floor(rect.y * scale + 0.5)
    right = math.floor((rect.x + rect.w) * scale + 0.5)
    bottom = math.floor((rect.y + rect.h) * scale + 0.5)
    return Rect(x=left, y=top, w=right - left, h=bottom - top)


def _grab_portal(rect: Rect | None, scale: float = 1.0,
                 geometry: Geometry | None = None) -> Still:
    """Screenshot portal frame; a physical-pixel frame is cut and reduced to logical size.

    The portal hands out device pixels, while KWin, the model view and the clicks work in
    logical points.  A Geometry plans the crop per output; without one a plain
    `rect * scale` is used, assuming the desktop origin is (0, 0).  Only a scale other
    than 1.0 resizes the frame, so the scale-1.0 path is unchanged.
    """
    from io import BytesIO

    from PIL import Image

    from .portal import Portal

    started = time.time()
    png = Portal().screenshot(timeout_s=20.0)
    image = Image.open(BytesIO(png))
    if image.mode != "RGB":
        image = image.convert("RGB")
    if rect is None:
        where = Rect(x=0, y=0, w=image.width, h=image.height)
        uniform = geometry.uniform_scale() if geometry is not None else None
        if geometry is not None and uniform is not None:
            frame = (geometry.virtual.w, geometry.virtual.h)
            if image.size == frame:
                where = geometry.virtual
            elif uniform != 1.0:
                # Whole desktop at one scale: logical pixels and a logical rect keep the
                # model's image coordinates equal to the click coordinates.
                image = image.resize(frame, Image.LANCZOS)
                where = geometry.virtual
    else:
        if geometry is not None:
            crop, used = geometry.crop_plan(rect)
        else:
            crop, used = _plain_crop(rect, scale), scale
        image = image.crop((crop.x, crop.y, crop.x + crop.w, crop.y + crop.h))
        where = rect
        if used != 1.0 and image.size != (rect.w, rect.h):
            image = image.resize((rect.w, rect.h), Image.LANCZOS)
    rgb = np.asarray(image)
    pixels = np.empty((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
    pixels[:, :, :3] = rgb[:, :, ::-1]
    pixels[:, :, 3] = 255
    return Still(pixels=pixels, rect=where, backend="portal-screenshot",
                 seconds=time.time() - started)


def canonical_rect(bridge, window: dict | None) -> Rect | None:
    """The rect screenshots and clicks must agree on.

    An Xwayland window is not where KWin's frameGeometry says: the client sits at its
    own origin (16 px wide / 10 px tall offsets are common) and is a couple of pixels
    larger, because the frame carries invisible borders. Cropping the frame therefore
    shifts every coordinate, so prefer the X11 client rect whenever the window has one.
    The result is logical, because Xwayland reports physical pixels and KWin does not.
    """
    if not window:
        return None
    if window.get("cls") and _x11_display_ok():
        geometry = _bridge_geometry(bridge)
        grabbed = _grab_x11(title=window.get("title"),
                            scale=_scale_for(geometry, rect_of(window)),
                            origin=_origin(geometry))
        if grabbed is not None:
            return grabbed.rect
    return rect_of(window)


def _x11_display_ok() -> bool:
    try:
        import Xlib  # noqa: F401
    except Exception:
        return False
    return True


def grab(bridge, target: str | None = None, rect: Rect | None = None) -> Still:
    """One still of a window (by title or frame rect) or of the whole desktop.

    A window that runs on Xwayland comes back through XGetImage in ~40 ms; a native
    Wayland window only through the desktop screenshot portal, cut to its frame.
    """
    geometry = _bridge_geometry(bridge)
    if rect is None and target and target not in ("desktop", "screen", ""):
        rect = window_frame(bridge, target)
    if rect is None:
        return _grab_portal(None, geometry=geometry)
    scale = _scale_for(geometry, rect)
    still = _grab_x11(rect, target, scale=scale, origin=_origin(geometry))
    if still is not None:
        return still
    return _grab_portal(rect, scale=scale, geometry=geometry)


def save_png(still: Still, path: str | None = None, max_width: int | None = None) -> str:
    from PIL import Image

    image = Image.fromarray(still.pixels[:, :, :3][:, :, ::-1], "RGB")
    if max_width and image.width > max_width:
        height = max(1, round(image.height * max_width / image.width))
        image = image.resize((max_width, height), Image.LANCZOS)
    path = path or f"/tmp/dshcu-shot-{int(time.time() * 1000)}.png"
    image.save(path)
    return path
