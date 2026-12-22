"""What the desktop and the mouse watch of one session share."""

import threading
import time
from collections.abc import Callable
from threading import Event

from dexter_adapter_linux.hyprland import config, ipc
from vla_client.screen import ScreenPoint
from vla_protocol import Rect


class TargetMissed(RuntimeError):
    pass


def cursor() -> ScreenPoint:
    position = ipc.query("cursorpos")
    return ScreenPoint(position["x"], position["y"])


def distance(a: ScreenPoint, b: ScreenPoint) -> int:
    return max(abs(a.x - b.x), abs(a.y - b.y))


def contains(rect: Rect, point: ScreenPoint) -> bool:
    return rect.x <= point.x < rect.x + rect.w and rect.y <= point.y < rect.y + rect.h


def virtual_input():
    # Imported here: only an open session needs pywayland.
    from dexter_adapter_linux.hyprland.input import VirtualInput  # noqa: PLC0415

    return VirtualInput()


class Link:
    """Tells Dexter's own cursor moves from the user's.

    The cursor is compared with where Dexter left it. A move reads the cursor
    first, so motion of the user's between polls is not taken for Dexter's, and
    the lock keeps a poll from landing between a move and its record. Moves only
    note what they see: the watch thread reports it, so a takeover never starts
    on the thread that is sending input. It reports under the lock, so a takeover
    lands between two input commands and the next one sees the session's stop.
    """

    def __init__(
        self,
        input_factory: Callable[[], object] = virtual_input,
        position: Callable[[], ScreenPoint] = cursor,
        rects: Callable[[], tuple[Rect, ...]] = ipc.monitor_rects,
    ) -> None:
        self.position = position
        self.rects = rects
        self.bounds = ipc.layout(rects())
        self.lock = threading.RLock()
        self.expected = position()
        self.seen: list[float] = []
        self.input = input_factory()
        self.closed = False

    def observe(self) -> None:
        point = self.position()
        if point != self.expected:
            self.seen.append(time.monotonic())
        self.expected = point

    def check(self) -> list[float]:
        """Return the times the user moved the mouse since the last check."""
        with self.lock:
            if self.closed:
                return []
            self.observe()
            seen, self.seen = self.seen, []
        return seen

    def report(self, callback: Callable[[float], None], stopped: Event) -> None:
        """Hand the user's moves to callback without letting go of the lock in between."""
        with self.lock:
            for at in self.check():
                if stopped.is_set():
                    return
                callback(at)

    def require_open(self) -> None:
        if self.closed:
            raise RuntimeError("the Hyprland session is closed")

    def move(self, to: ScreenPoint, stopped: Event | None = None) -> None:
        with self.lock:
            self.require_open()
            # Checked under the lock, and again after the cursor query: both can wait while the action stops.
            if stopped is not None and stopped.is_set():
                return
            self.observe()
            if stopped is not None and stopped.is_set():
                return
            self.reach(to, stopped)

    def reach(self, to: ScreenPoint, stopped: Event | None) -> None:
        """Send the move, and tell why the cursor is elsewhere when it is.

        The same move ends at the same point, so two misses at one point are the desktop's doing, and
        misses that differ are the user's hand. A hand is noted for the watch and does not fail the move:
        the takeover rule decides about it. The layout is read again after a miss, because Hyprland maps
        moves onto the monitors it has now.
        """
        missed: ScreenPoint | None = None
        for _ in range(config.MOVE_TRIES):
            self.send(to)
            actual = self.position()
            self.expected = actual
            if distance(to, actual) <= config.REACH_TOLERANCE_PX:
                if missed is not None:
                    self.seen.append(time.monotonic())
                return
            if actual == missed:
                break
            if not self.layout_changed():
                missed = actual
            if stopped is not None and stopped.is_set():
                return
        else:
            if missed is not None and distance(to, actual) <= config.USER_DRIFT_PX:
                self.seen.append(time.monotonic())
                return
        raise TargetMissed(
            f"the cursor stopped at {actual} on the way to {to}. Check the monitor layout and any pointer lock."
        )

    def send(self, to: ScreenPoint) -> None:
        if not contains(self.bounds, to):
            # A monitor added since the last move can hold the point.
            self.layout_changed()
        self.input.move(to, self.bounds)

    def layout_changed(self) -> bool:
        """Read the monitor layout again and return whether it differs from the last one."""
        before, self.bounds = self.bounds, ipc.layout(self.rects())
        return self.bounds != before

    def close(self) -> None:
        # Input holds the lock for at most a Wayland sync; past STOP_JOIN_S a takeover handler is stuck,
        # and the session closes without the lock rather than never.
        acquired = self.lock.acquire(timeout=config.STOP_JOIN_S)
        try:
            if self.closed:
                return
            self.closed = True
            self.input.close()
        finally:
            if acquired:
                self.lock.release()
