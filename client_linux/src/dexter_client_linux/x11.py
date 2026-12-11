"""X11 (Xwayland) window capture for the dshcu stack.

KWin can hand us a PipeWire stream, but every ScreenCast session can raise a consent
dialog.  When the target is an ordinary Xwayland window, XGetImage is enough: it returns
the exact window pixels in ~40 ms and needs no consent at all.
"""
from __future__ import annotations

import math
import os
import threading
import time

import numpy as np
from vla_client.screen import CaptureLost, FrameSlot, ScreenStream, StreamFrame
from vla_protocol import Rect


def _default_xauthority() -> str | None:
    """A logind session has no XAUTHORITY in the environment of a system service."""
    if os.environ.get("XAUTHORITY"):
        return os.environ["XAUTHORITY"]
    import glob

    candidates = sorted(glob.glob(f"/run/user/{os.getuid()}/xauth_*"))
    return candidates[0] if candidates else None


def _open_display(scale: float = 1.0) -> "any":
    """Open the Xwayland display, remembering the output scale for the caller."""
    from Xlib import display as xdisplay

    name = os.environ.get("DSHCU_X11_DISPLAY") or os.environ.get("DISPLAY") or ":0"
    authority = _default_xauthority()
    if authority and not os.environ.get("XAUTHORITY"):
        os.environ["XAUTHORITY"] = authority
    display = xdisplay.Display(name)
    display.dshcu_scale = scale
    return display


def _title(display, window) -> str:
    try:
        prop = window.get_full_property(display.intern_atom("_NET_WM_NAME"), 0)
        if prop:
            return prop.value.decode("utf-8", "ignore")
    except Exception:
        pass
    try:
        return window.get_wm_name() or ""
    except Exception:
        return ""


def find_window(display, title: str):
    """Top-level window whose title contains `title` (case-insensitive)."""
    root = display.screen().root
    wanted = title.lower()
    for window in root.query_tree().children:
        if wanted in _title(display, window).lower():
            return window
    return None


def _logical(value: int, scale: float) -> int:
    """Physical pixel count -> logical point count (round half up)."""
    return math.floor(value / scale + 0.5)


def window_rect(display, window, scale: float = 1.0,
                origin: tuple[int, int] = (0, 0)) -> Rect:
    """Window rect in logical points: Xwayland reports its root in physical pixels.

    `scale` is the KWin devicePixelRatio of the window's output; `origin` is the logical
    top-left corner of the desktop (non-zero when a monitor sits left of or above the
    primary one).  The defaults are the identity mapping, i.e. pre-HiDPI behaviour.
    """
    root = display.screen().root
    offset = window.translate_coords(root, 0, 0)
    geometry = window.get_geometry()
    # translate_coords returns the offset of window inside root as negative values
    x = -offset.x if offset.x < 0 else offset.x
    y = -offset.y if offset.y < 0 else offset.y
    if scale == 1.0 and origin == (0, 0):
        return Rect(x=x, y=y, w=geometry.width, h=geometry.height)
    return Rect(
        x=_logical(x, scale) + origin[0],
        y=_logical(y, scale) + origin[1],
        w=max(1, _logical(geometry.width, scale)),
        h=max(1, _logical(geometry.height, scale)),
    )


ARROW = (
    "X...........",
    "XX..........",
    "X.X.........",
    "X..X........",
    "X...X.......",
    "X....X......",
    "X.....X.....",
    "X......X....",
    "X.......X...",
    "X........X..",
    "X.....XXXXX.",
    "X..X..X.....",
    "X..XX.X.....",
    "X..X..XX....",
    "...X..XX....",
    "....X.XX....",
    "....XX......",
    ".....X......",
)


def draw_cursor(pixels, x: int, y: int) -> None:
    """Paint a classic arrow at (x, y) into an HxWx4 BGRx frame, in place.

    XGetImage never includes the pointer, and Dexter-1 was trained on frames where the
    cursor is visible (it crops a zoomed patch around it), so the stack draws it.
    """
    height, width = pixels.shape[0], pixels.shape[1]
    for row, line in enumerate(ARROW):
        py = y + row
        if not 0 <= py < height:
            continue
        below = ARROW[row + 1] if row + 1 < len(ARROW) else "." * len(line)
        for column, cell in enumerate(line):
            if cell != "X":
                continue
            px = x + column
            if not 0 <= px < width:
                continue
            right = line[column + 1] if column + 1 < len(line) else "."
            edge = column == 0 or right == "." or below[column] == "."
            pixels[py, px] = (0, 0, 0, 255) if edge else (255, 255, 255, 255)

class X11Stream(ScreenStream):
    """ScreenStream that grabs one Xwayland window with XGetImage."""

    def __init__(self, title: str, fps: float = 30.0, display=None, cursor=None,
                 scale: float = 1.0, origin: tuple[int, int] = (0, 0)) -> None:
        self.title = title
        self.cursor = cursor
        # Frames stay physical (XGetImage is pixel exact), while `display`, the cursor
        # and clicks are logical: crop_pixels maps between them by the pixel ratio.
        self.scale = scale
        self.origin = origin
        self.min_interval = 1.0 / fps if fps > 0 else 0.0
        self.slot: FrameSlot | None = None
        self.display = None
        self._display = display
        self._window = None
        self._thread = None
        self._running = False
        self._frames = 0

    @staticmethod
    def available(title: str) -> bool:
        """True when an X11 window with that title exists (i.e. the client is Xwayland)."""
        if not title:
            return False
        x11 = None
        try:
            x11 = _open_display()
            return find_window(x11, title) is not None
        except Exception:
            return False
        finally:
            if x11 is not None:
                try:
                    x11.close()
                except Exception:
                    pass

    # -- ScreenStream ---------------------------------------------------
    def start(self, display: Rect) -> None:
        if self._thread is not None and self._running:
            return
        x11 = self._display or _open_display(self.scale)
        self._display = x11
        window = find_window(x11, self.title)
        if window is None:
            raise CaptureLost(f"no X11 window with title {self.title!r}")
        self._window = window
        rect = window_rect(x11, window, self.scale, self.origin)
        self.display = rect
        self.slot = FrameSlot(rect)
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="dshcu-x11", daemon=True)
        self._thread.start()

    def latest(self) -> StreamFrame:
        if self.slot is None:
            raise RuntimeError("capture is not started")
        return self.slot.get()

    def stop(self) -> None:
        self._running = False
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(2.0)

    @property
    def stats(self) -> dict[str, int]:
        return {"frames": self._frames}

    # -- internals ------------------------------------------------------
    def _loop(self) -> None:
        assert self.slot is not None and self._display is not None
        while self._running:
            began = time.monotonic()
            try:
                rect = window_rect(self._display, self._window, self.scale, self.origin)
                physical = window_rect(self._display, self._window)
                width, height = physical.w, physical.h
                image = self._window.get_image(0, 0, width, height, 2, 0xFFFFFFFF)
                pixels = np.frombuffer(image.data, dtype=np.uint8).reshape(height, width, 4)
                if self.cursor is not None:
                    # np.frombuffer is read-only, and painting needs a private copy
                    pixels = np.array(pixels, copy=True)
                    where = self.cursor()
                    if where is not None:
                        # Pixels are physical, the cursor is logical: paint at the ratio.
                        draw_cursor(pixels,
                                    round((where[0] - rect.x) * self.scale),
                                    round((where[1] - rect.y) * self.scale))
                self.slot.display = rect
                self.display = rect
                self.slot.put(pixels, time.monotonic())
                self._frames += 1
            except Exception as error:  # the window can vanish between grabs
                self.slot.fail(CaptureLost(f"window grab failed: {error}"))
                self._running = False
                return
            spent = time.monotonic() - began
            if spent < self.min_interval:
                time.sleep(self.min_interval - spent)
