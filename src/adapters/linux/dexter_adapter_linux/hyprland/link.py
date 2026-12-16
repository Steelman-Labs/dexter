"""What the desktop and the mouse watch of one session share."""

import threading
import time
from collections.abc import Callable

from dexter_adapter_linux.hyprland import config, ipc
from dexter_adapter_linux.hyprland.input import VirtualInput
from vla_client.screen import ScreenPoint
from vla_protocol import Rect


class TargetMissed(RuntimeError):
    pass


def cursor() -> ScreenPoint:
    position = ipc.query("cursorpos")
    return ScreenPoint(position["x"], position["y"])


class Link:
    """Tells Dexter's own cursor moves from the user's.

    The watch polls the cursor and compares it with where Dexter left it. A move
    reads the cursor first, so motion of the user's between polls is not taken for
    Dexter's, and the lock keeps a poll from landing between a move and its record.
    """

    def __init__(
        self,
        input_factory: Callable[[], VirtualInput] = VirtualInput,
        position: Callable[[], ScreenPoint] = cursor,
        rects: Callable[[], tuple[Rect, ...]] = ipc.monitor_rects,
    ) -> None:
        self.position = position
        self.bounds = ipc.layout(rects())
        self.lock = threading.RLock()
        self.expected = position()
        self.user_moved: Callable[[float], None] | None = None
        self.input = input_factory()
        self.closed = False

    def check(self) -> None:
        with self.lock:
            point = self.position()
            moved = point != self.expected
            self.expected = point
        callback = self.user_moved
        if moved and callback is not None:
            callback(time.monotonic())

    def require_open(self) -> None:
        if self.closed:
            raise RuntimeError("the Hyprland session is closed")

    def move(self, to: ScreenPoint) -> None:
        self.check()
        with self.lock:
            self.require_open()
            self.input.move(to, self.bounds)
            actual = self.position()
            self.expected = actual
        tolerance = config.REACH_TOLERANCE_PX
        if abs(to.x - actual.x) > tolerance or abs(to.y - actual.y) > tolerance:
            raise TargetMissed(
                f"the cursor stopped at {actual} on the way to {to}. Check the monitor layout and any pointer lock."
            )

    def close(self) -> None:
        with self.lock:
            if self.closed:
                return
            self.closed = True
            self.input.close()
