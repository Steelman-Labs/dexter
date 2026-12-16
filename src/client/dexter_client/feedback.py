"""Interpolate direct input while preserving model command timing."""

import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from threading import Event

from dexter_client.actions import Action
from dexter_client.mouse import CursorUnavailable, motion_path, paced_drag
from vla_client.screen import ButtonName, Desktop, MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect


def visible(point: ScreenPoint, displays: tuple[Rect, ...]) -> bool:
    return any(r.x <= point.x < r.x + r.w and r.y <= point.y < r.y + r.h for r in displays)


@contextmanager
def action_feedback(desktop: Desktop, action: Action | str, stopped: Event) -> Iterator[None]:
    if not isinstance(desktop, FeedbackDesktop) or stopped.is_set():
        yield
        return
    tool = action if isinstance(action, str) else getattr(action, "tool", "")
    desktop.active.scroll = stopped if tool == "scroll" else None
    try:
        yield
    finally:
        desktop.active.scroll = None


class FeedbackDesktop:
    def __init__(
        self,
        desktop: Desktop,
        *,
        smooth: bool,
        displays: tuple[Rect, ...] = (),
    ) -> None:
        self.desktop = desktop
        self.smooth = smooth
        self.displays = displays
        # A raw scroll uses apply() on the player thread. Other threads may replay VLA commands.
        self.active = threading.local()

    def __getattr__(self, name: str):
        return getattr(self.desktop, name)

    def cursor(self) -> ScreenPoint | None:
        try:
            return self.desktop.position()
        except CursorUnavailable:
            # The cursor can be outside the shared monitor. Keep the backend's own checks on the target.
            return None

    def approach(self, target: ScreenPoint, stopped: Event) -> None:
        if stopped.is_set():
            return
        start = self.cursor()
        if not self.smooth or start is None or start == target:
            return
        displays = self.displays or self.display_rects()
        if not visible(target, displays):
            return
        for point in motion_path(start, target, stopped):
            # Each platform primitive already sends the final position, including click and drag.
            if point == target or stopped.is_set():
                break
            if visible(point, displays):
                self.desktop.move(point, stopped)

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        self.approach(to, stopped)
        if not stopped.is_set():
            self.desktop.move(to, stopped)

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        self.approach(at, stopped)
        if not stopped.is_set():
            self.desktop.click(at, button, count, stopped)

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> None:
        if self.displays and not stopped.is_set() and not visible(end, self.displays):
            raise ValueError(f"{end} is outside the available monitors")
        self.approach(start, stopped)
        if stopped.is_set():
            return
        drag_with_path = getattr(self.desktop, "drag_with_path", None)
        if drag_with_path is None:
            self.desktop.drag(start, end, stopped)
        else:
            drag_with_path(start, self.drag_points(start, end, stopped), stopped)

    def drag_points(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> Iterator[ScreenPoint]:
        path = motion_path(start, end, stopped, dragging=True) if self.smooth else paced_drag(start, end, stopped)
        for point in path:
            if self.displays and point != end and not visible(point, self.displays):
                continue
            yield point

    def apply(self, command: MouseCommand) -> None:
        stopped = getattr(self.active, "scroll", None)
        if stopped is None:
            self.desktop.apply(command)
            return
        self.approach(command.position, stopped)
        if not stopped.is_set():
            send = getattr(self.desktop, "apply_cancellable", None)
            if send is None:
                self.desktop.apply(command)
            else:
                send(command, stopped)

    def display_rects(self) -> tuple[Rect, ...]:
        return self.desktop.display_rects()

    def list_windows(self) -> tuple[WindowInfo, ...]:
        return self.desktop.list_windows()

    def position(self) -> ScreenPoint:
        return self.desktop.position()

    def release_all(self) -> None:
        self.desktop.release_all()

    def type_text(self, text: str, stopped: Event) -> None:
        self.desktop.type_text(text, stopped)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.desktop.press_keys(keys, stopped)
