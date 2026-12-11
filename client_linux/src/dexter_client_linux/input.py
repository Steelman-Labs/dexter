"""Input backends for the dshcu stack.

Both backends expose the same four calls the Desktop adapter needs: move, button,
scroll and release_all.  The portal/EIS backend is the preferred one (it is what KDE
expects an application to use), but it needs a user-visible consent dialog on every
session unless KDE has a stored permission.  The uinput backend needs nothing but
/dev/uinput, so it is the default on boxes where nobody is around to press "Allow".

The uinput absolute range does not land 1:1 on the compositor's logical desktop, so
UinputInput closes the loop with the KWin bridge: move, read the cursor, correct.
"""
from __future__ import annotations

import time

from .kwin import KwinBridge
from .uinput import UinputPointer


DRAG_STEPS = 20
DRAG_STEP_S = 0.01
DRAG_HOLD_S = 0.1


class UinputInput:
    """Pointer input through /dev/uinput with closed-loop positioning."""

    def __init__(
        self,
        bridge: KwinBridge,
        width: int,
        height: int,
        tolerance: float = 3.0,
        tries: int = 3,
    ) -> None:
        self.bridge = bridge
        self.width = max(1, width)
        self.height = max(1, height)
        self.tolerance = tolerance
        self.tries = tries
        self.pointer = UinputPointer(self.width, self.height)
        self._left = False
        self._right = False

    def position(self) -> tuple[int, int]:
        cursor = self.bridge.call("list").get("cursor") or {"x": 0, "y": 0}
        return int(cursor["x"]), int(cursor["y"])

    def move(self, x: float, y: float) -> None:
        """Move the pointer to (x, y) in compositor logical coordinates."""
        wanted_x = min(max(x, 0), self.width - 1)
        wanted_y = min(max(y, 0), self.height - 1)
        scale_x = 32767.0 / self.width
        scale_y = 32767.0 / self.height
        dev_x, dev_y = wanted_x, wanted_y
        for _ in range(self.tries):
            self.pointer.move(dev_x, dev_y)
            got_x, got_y = self.position()
            error_x = wanted_x - got_x
            error_y = wanted_y - got_y
            if abs(error_x) <= self.tolerance and abs(error_y) <= self.tolerance:
                return
            dev_x = min(max(dev_x + error_x * scale_x * 1.02, 0), 32767)
            dev_y = min(max(dev_y + error_y * scale_y * 1.02, 0), 32767)

    def button(self, number: int, down: bool) -> None:
        self.pointer.button(number, down)
        if number == 1:
            self._left = down
        elif number == 3:
            self._right = down

    def click(self, number: int = 1, count: int = 1) -> None:
        for _ in range(max(1, count)):
            self.button(number, True)
            time.sleep(0.02)
            self.button(number, False)
            time.sleep(0.02)

    def scroll(self, dx: int, dy: int) -> None:
        self.pointer.scroll(dy)

    def drag(self, start, end, steps: int = DRAG_STEPS, step_s: float = DRAG_STEP_S,
             hold_s: float = DRAG_HOLD_S) -> float:
        """Press, glide, release - the macOS gesture, not the VLA one.

        The 0.8B policy answers "complete" for a drag it never performed, so drags are
        driven by explicit coordinates: press at start, interpolate 'steps' moves
        'step_s' apart, hold, release at end.
        """
        import time as _time

        started = _time.monotonic()
        self.move(int(start[0]), int(start[1]))
        self.button(1, True)
        _time.sleep(hold_s)
        try:
            for step in range(1, steps + 1):
                x = int(round(start[0] + (end[0] - start[0]) * step / steps))
                y = int(round(start[1] + (end[1] - start[1]) * step / steps))
                self.move(x, y)
                _time.sleep(step_s)
            _time.sleep(hold_s)
        finally:
            self.button(1, False)
        return _time.monotonic() - started

    def release_all(self) -> None:
        if self._left:
            self.button(1, False)
        if self._right:
            self.button(3, False)

    def close(self) -> None:
        # never leave a button down: a stale press poisons every later session
        try:
            self.device.release_all()
        except Exception:
            pass
        try:
            self.release_all()
        finally:
            self.pointer.close()
