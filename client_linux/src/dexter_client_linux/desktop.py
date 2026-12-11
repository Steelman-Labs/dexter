"""Desktop side of the dshcu stack: KWin windows + libei input."""
from __future__ import annotations

import os
import sys
import threading
from collections.abc import Sequence

from vla_client.screen import MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect

from .kwin import KwinBridge


class DshcuDesktop:
    """A vla_client Desktop backed by the KWin bridge and an input backend."""

    def __init__(self, input_device, bridge: KwinBridge, display: Rect | None = None,
                 keyboard=None) -> None:
        self.input_device = input_device
        self.keyboard = keyboard
        self.bridge = bridge
        self._display = display
        self._lock = threading.Lock()
        self._left = False
        self._right = False
        self._last = ScreenPoint(x=-1, y=-1)
        self._closed = False

    # -- vla_client Desktop -------------------------------------------
    def display_rects(self) -> tuple[Rect, ...]:
        if self._display is not None:
            return (self._display,)
        rects = []
        for output in self.bridge.outputs().get("outputs", []):
            rects.append(Rect(x=output["x"], y=output["y"], w=output["w"], h=output["h"]))
        return tuple(rects) or (Rect(x=0, y=0, w=1920, h=1080),)

    def list_windows(self) -> tuple[WindowInfo, ...]:
        raw = self.bridge.windows().get("windows", [])
        found = []
        for window in raw:
            rect = Rect(x=window["x"], y=window["y"], w=window["w"], h=window["h"])
            found.append(WindowInfo(
                id=abs(hash(window["uuid"])) % (10 ** 9),
                owner=window.get("cls") or "",
                title=window.get("title") or "",
                rect=rect,
            ))
        return tuple(found)

    def position(self) -> ScreenPoint:
        cursor = self.bridge.call("list").get("cursor") or {}
        if isinstance(cursor, dict):
            return ScreenPoint(x=int(cursor.get("x", 0)), y=int(cursor.get("y", 0)))
        return ScreenPoint(x=int(cursor[0]), y=int(cursor[1]))

    def apply(self, command: MouseCommand) -> None:
        with self._lock:
            point = command.position
            if os.environ.get("DSHCU_LOG_MOUSE"):
                # stderr: the MCP server speaks JSON-RPC on stdout, a stray print breaks it
                sys.stderr.write(f"[mouse] -> ({point.x}, {point.y}) L={int(command.left_down)}"
                                 f" R={int(command.right_down)} scroll={command.scroll_ticks}\n")
            if (point.x, point.y) != (self._last.x, self._last.y):
                self.input_device.move(point.x, point.y)
                self._last = point
            if command.left_down != self._left:
                self.input_device.button(1, command.left_down)
                self._left = command.left_down
            if command.right_down != self._right:
                self.input_device.button(3, command.right_down)
                self._right = command.right_down
            if command.scroll_ticks:
                self.input_device.scroll(0, command.scroll_ticks)

    def release_all(self) -> None:
        with self._lock:
            self.input_device.release_all()
            self._left = False
            self._right = False

    def type_text(self, text: str) -> None:
        """Paste text through the Wayland clipboard (layout independent)."""
        if self.keyboard is None:
            raise NotImplementedError("no keyboard backend in this desktop")
        if not self.keyboard.type_text(text):
            raise RuntimeError("the clipboard copy failed; is wl-clipboard installed?")

    def press_keys(self, keys: Sequence[str]) -> None:
        if self.keyboard is None:
            raise NotImplementedError("no keyboard backend in this desktop")
        self.keyboard.press_keys(keys)

    # -- dshcu extras --------------------------------------------------
    def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        try:
            self.release_all()
        finally:
            self.input_device.close()
