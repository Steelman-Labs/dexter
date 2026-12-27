import time
from abc import ABC, abstractmethod
from contextlib import ExitStack
from dataclasses import dataclass
from threading import Event, Lock
from typing import get_args

from dexter_client.config import MAX_CLICK_COUNT
from vla_client.config import DOUBLE_CLICK_PX, DOUBLE_CLICK_S
from vla_client.screen import ButtonName, MouseCommand, ScreenPoint

DRAG_STEPS = 20

__all__ = ["DRAG_STEPS", "ButtonName", "drag_path", "PointerInput", "ButtonChange", "ClickRun", "require_click_count", "require_button", "DeviceInput"]


def drag_path(start: ScreenPoint, end: ScreenPoint) -> list[ScreenPoint]:
    return [
        ScreenPoint(
            round(start.x + (end.x - start.x) * step / DRAG_STEPS),
            round(start.y + (end.y - start.y) * step / DRAG_STEPS),
        )
        for step in range(1, DRAG_STEPS + 1)
    ]


def require_button(button: str) -> None:
    buttons = get_args(ButtonName)
    if button not in buttons:
        raise ValueError(f"button must be one of {', '.join(buttons)}")


def require_click_count(count: int) -> None:
    if isinstance(count, bool) or not isinstance(count, int):
        raise ValueError(f"count must be an integer between 1 and {MAX_CLICK_COUNT}")
    if not 1 <= count <= MAX_CLICK_COUNT:
        raise ValueError(f"count must be between 1 and {MAX_CLICK_COUNT}")


@dataclass(frozen=True)
class ClickRun:
    button: ButtonName
    point: ScreenPoint
    pressed_at: float
    count: int

    def continues(self, button: ButtonName, point: ScreenPoint, now: float) -> bool:
        distance = max(abs(point.x - self.point.x), abs(point.y - self.point.y))
        return button == self.button and distance <= DOUBLE_CLICK_PX and now - self.pressed_at <= DOUBLE_CLICK_S


@dataclass(frozen=True)
class ButtonChange:
    button: ButtonName
    down: bool
    count: int
    releasing: bool


class PointerInput(ABC):
    click_hold_s = 0.0
    click_gap_s = 0.0

    def __init__(self, *, drag_hold_s: float, drag_step_s: float) -> None:
        self.drag_hold_s = drag_hold_s
        self.drag_step_s = drag_step_s
        self.button_lock = Lock()
        self.held_buttons: dict[ButtonName, int] = {}
        self.previous: ClickRun | None = None
        self.last_commanded_point: ScreenPoint | None = None

    @property
    def left_down(self) -> bool:
        return "left" in self.held_buttons

    @property
    def right_down(self) -> bool:
        return "right" in self.held_buttons

    def commanded_point(self) -> ScreenPoint:
        if self.last_commanded_point is None:
            raise RuntimeError("a button edge or scroll needs a commanded point first")
        return self.last_commanded_point

    def apply(self, command: MouseCommand) -> None:
        self._move_to(command.position)
        self._change_button("left", down=command.left_down)
        self._change_button("right", down=command.right_down)
        if command.scroll_ticks:
            self.scroll(command.scroll_ticks)

    def _change_button(self, button: ButtonName, *, down: bool) -> None:
        if down == (button in self.held_buttons):
            return
        if not down:
            self.release_button(button, releasing=False)
            return
        now = time.monotonic()
        point = self.commanded_point()
        last = self.previous
        count = last.count + 1 if last and last.continues(button, point, now) else 1
        self.press_button(button, count)
        self.previous = ClickRun(button, point, now, count)

    def press_button(self, button: ButtonName, count: int) -> None:
        with self.button_lock:
            self.require_free_button(button)
            self.held_buttons[button] = count
            try:
                self.send_button(ButtonChange(button, True, count, False))
            except BaseException:
                self._send_release(button, count, releasing=True)
                raise

    def release_button(self, button: ButtonName, *, releasing: bool) -> None:
        with self.button_lock:
            count = self.held_buttons.get(button)
            if count is not None:
                self._send_release(button, count, releasing=releasing)

    def _send_release(self, button: ButtonName, count: int, *, releasing: bool) -> None:
        self.send_button(ButtonChange(button, False, count, releasing))
        del self.held_buttons[button]

    def release_buttons(self) -> None:
        with self.button_lock:
            buttons = tuple(self.held_buttons)
        with ExitStack() as cleanup:
            for button in buttons:
                cleanup.callback(self.release_button, button, releasing=True)

    def discard_buttons(self) -> None:
        with self.button_lock:
            self.held_buttons.clear()

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        if not stopped.is_set():
            self._move_to(to)

    def _move_to(self, point: ScreenPoint) -> None:
        self.send_motion(point)
        self.last_commanded_point = point

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        require_button(button)
        require_click_count(count)
        if not stopped.is_set():
            self.require_free_button(button)
            self.previous = None
            self.send_clicks(at, button, count, stopped)

    def send_clicks(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        self.move(at, stopped)
        for index in range(1, count + 1):
            if stopped.is_set() or (index > 1 and self.click_gap_s and stopped.wait(self.click_gap_s)):
                return
            self.send_click(button, index, stopped)

    def send_click(self, button: ButtonName, index: int, stopped: Event) -> None:
        self.press_button(button, index)
        try:
            if self.click_hold_s:
                stopped.wait(self.click_hold_s)
        finally:
            self.release_button(button, releasing=True)

    def require_free_button(self, button: ButtonName) -> None:
        if button in self.held_buttons:
            raise ValueError(f"{button} button is already held")

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> None:
        if stopped.is_set():
            return
        self.require_free_button("left")
        self.move(start, stopped)
        if stopped.is_set():
            return
        self.previous = None
        self.press_button("left", 1)
        try:
            if stopped.wait(self.drag_hold_s):
                return
            for point in drag_path(start, end):
                if stopped.is_set() or not self.left_down:
                    return
                self._move_to(point)
                if stopped.wait(self.drag_step_s):
                    return
        finally:
            self.release_button("left", releasing=True)

    @abstractmethod
    def send_motion(self, point: ScreenPoint) -> None: ...

    @abstractmethod
    def send_button(self, change: ButtonChange) -> None: ...

    @abstractmethod
    def scroll(self, ticks: int) -> None: ...


class DeviceInput(PointerInput):
    @abstractmethod
    def release_held(self) -> None: ...

    def release_all(self) -> None:
        try:
            self.release_buttons()
        finally:
            self.release_held()
