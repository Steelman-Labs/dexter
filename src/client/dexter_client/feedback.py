"""Report actions separately from cursor samples. Never retime model commands."""

import threading
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from threading import Event
from typing import Protocol

from dexter_client.actions import Action, Click, Drag, Move, Scroll
from dexter_client.mouse import CursorUnavailable, motion_path, paced_drag
from vla_client.screen import ButtonName, Desktop, MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect


class Indicator(Protocol):
    def notice(self, action: Action | str, point: ScreenPoint | None, detail: str) -> None: ...

    def pause(self) -> None: ...

    def show(self, tool: str, point: ScreenPoint | None) -> None: ...

    def hide(self, *, immediately: bool) -> None: ...

    def close(self) -> None: ...


def visible(point: ScreenPoint, displays: tuple[Rect, ...]) -> bool:
    return any(r.x <= point.x < r.x + r.w and r.y <= point.y < r.y + r.h for r in displays)


def destination(action: Action | str) -> ScreenPoint | None:
    if isinstance(action, (Click, Scroll)):
        return action.at
    if isinstance(action, Drag):
        return action.end
    if isinstance(action, Move):
        return action.to
    return None


@contextmanager
def action_feedback(
    desktop: Desktop, action: Action | str, stopped: Event, *, detail: str = ""
) -> Iterator[None]:
    if not isinstance(desktop, FeedbackDesktop) or stopped.is_set():
        yield
        return
    tool = action if isinstance(action, str) else getattr(action, "tool", "")
    indicator = desktop.indicator
    # Model input is timed. By default keep previous messages out of its
    # capture, then report the instruction and the actual press afterwards.
    deferred = tool == "pointer" and not desktop.indicate_model
    desktop.active.tool = tool
    desktop.active.scroll = stopped if tool == "scroll" else None
    desktop.active.press = None
    complete = False
    try:
        if indicator is not None:
            if deferred:
                indicator.pause()
            else:
                point = destination(action)
                if point is None and tool not in ("wait", "pointer", "click", "drag", "move", "scroll"):
                    point = desktop.cursor()
                    desktop.indicate(point)
                indicator.notice(action, point, detail)
        yield
        complete = True
    finally:
        press = desktop.active.press
        desktop.active.tool = desktop.active.scroll = desktop.active.press = None
        if indicator is not None:
            if deferred and complete and not stopped.is_set():
                indicator.notice(action, press, detail)
            indicator.hide(immediately=not complete or stopped.is_set())


class FeedbackDesktop:
    def __init__(
        self,
        desktop: Desktop,
        *,
        smooth: bool,
        indicator: Indicator | None = None,
        displays: tuple[Rect, ...] = (),
        indicate_model: bool = False,
    ) -> None:
        self.desktop = desktop
        self.smooth = smooth
        self.indicate_model = indicate_model
        self.indicator = indicator
        self.displays = displays
        # A raw scroll uses apply() on the player thread. Other threads may replay VLA commands.
        self.active = threading.local()

    def __getattr__(self, name: str):
        return getattr(self.desktop, name)

    def close_feedback(self) -> None:
        if self.indicator is not None:
            self.indicator.close()

    def indicate(self, point: ScreenPoint | None) -> None:
        tool = getattr(self.active, "tool", None)
        if self.indicator is not None and tool:
            self.indicator.show(tool, point)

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
        self.indicate(start)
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
                self.indicate(point)

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        self.approach(to, stopped)
        if not stopped.is_set():
            self.desktop.move(to, stopped)
            self.indicate(to)

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        self.approach(at, stopped)
        if not stopped.is_set():
            self.indicate(at)
            self.desktop.click(at, button, count, stopped)

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> None:
        if self.displays and not stopped.is_set() and not visible(end, self.displays):
            raise ValueError(f"{end} is outside the available monitors")
        self.approach(start, stopped)
        if stopped.is_set():
            return
        self.indicate(start)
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
            self.indicate(point)

    def apply(self, command: MouseCommand) -> None:
        stopped = getattr(self.active, "scroll", None)
        if stopped is None:
            self.desktop.apply(command)
            if getattr(self.active, "tool", None) == "pointer":
                if self.active.press is None and (command.left_down or command.right_down or command.scroll_ticks):
                    self.active.press = command.position
                if self.indicate_model:
                    self.indicate(command.position)
            return
        self.approach(command.position, stopped)
        if not stopped.is_set():
            self.indicate(command.position)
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

    def require_keys(self, keys: Sequence[str]) -> None:
        self.desktop.require_keys(keys)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.desktop.press_keys(keys, stopped)
