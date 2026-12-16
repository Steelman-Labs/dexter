import math
import time
from collections.abc import Iterator
from threading import Event

from vla_client.screen import ButtonName, ScreenPoint

DRAG_STEPS = 20
MOTION_HZ = 120
MIN_MOVE_S = 0.04
MAX_MOVE_S = 0.18
MAX_DRAG_S = 0.32

__all__ = ["DRAG_STEPS", "ButtonName", "CursorUnavailable", "drag_path", "motion_path", "paced_drag"]


class CursorUnavailable(RuntimeError):
    """No cursor position on this monitor. The input transport itself is still available."""


def drag_path(start: ScreenPoint, end: ScreenPoint) -> list[ScreenPoint]:
    return [
        ScreenPoint(
            round(start.x + (end.x - start.x) * step / DRAG_STEPS),
            round(start.y + (end.y - start.y) * step / DRAG_STEPS),
        )
        for step in range(1, DRAG_STEPS + 1)
    ]


def paced_drag(start: ScreenPoint, end: ScreenPoint, stopped: Event, step_s: float = 0.01) -> Iterator[ScreenPoint]:
    for point in drag_path(start, end):
        if stopped.is_set():
            return
        yield point
        if stopped.wait(step_s):
            return


def motion_path(start: ScreenPoint, end: ScreenPoint, stopped: Event, *, dragging: bool = False) -> Iterator[ScreenPoint]:
    """Interpolate at absolute deadlines so a slow input transport cannot accumulate delays."""
    dx, dy = end.x - start.x, end.y - start.y
    distance = math.hypot(dx, dy)
    if not distance:
        return
    duration = min(MAX_DRAG_S, 0.12 + distance / 6000) if dragging else min(MAX_MOVE_S, MIN_MOVE_S + distance / 9000)
    steps = min(max(abs(dx), abs(dy)), math.ceil(duration * MOTION_HZ))
    origin = time.monotonic()
    previous = start
    step = 1
    while step <= steps:
        if stopped.wait(max(0.0, origin + step * duration / steps - time.monotonic())):
            return
        # Skip stale samples if the backend took more than one frame to send a point.
        step = min(steps, max(step, int((time.monotonic() - origin) * steps / duration)))
        t = step / steps
        fraction = t * t * (3 - 2 * t)
        point = ScreenPoint(start.x + round(dx * fraction), start.y + round(dy * fraction))
        if point != previous and not stopped.is_set():
            yield point
            previous = point
        step += 1
