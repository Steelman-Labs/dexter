from collections.abc import Sequence
from threading import Event

from dexter_client.mouse import ButtonName, drag_path
from vla_client.screen import MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect

DISPLAY = Rect(0, 0, 1000, 800)


UNKNOWN_KEY = "notakey"


class FakeDesktop:
    def __init__(
        self,
        fail_after_chars: int | None = None,
        drag_step_s: float = 0.001,
        drag_error: Exception | None = None,
        drag_error_step: int = 3,
        order: list[str] | None = None,
        windows: tuple[WindowInfo, ...] = (),
    ) -> None:
        self.fail_after_chars = fail_after_chars
        self.drag_step_s = drag_step_s
        self.drag_error = drag_error
        self.drag_error_step = drag_error_step
        self.order = order
        self.windows = windows
        self.drag_started = Event()
        self.type_gate: Event | None = None
        self.type_started = Event()
        self.events: list[tuple] = []
        self.held_buttons: list[ButtonName] = []
        self.held_keys: list[str] = []
        self.where = ScreenPoint(0, 0)

    def display_rects(self) -> tuple[Rect, ...]:
        return (DISPLAY,)

    def list_windows(self) -> tuple[WindowInfo, ...]:
        return self.windows

    def position(self) -> ScreenPoint:
        return self.where

    def apply(self, command: MouseCommand) -> None:
        self.events.append(("apply", command))
        self.where = command.position

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        if stopped.is_set():
            return
        self.where = to
        self.events.append(("move", to))

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        if not 1 <= count <= 3:
            raise ValueError("count must be between 1 and 3")
        self.move(at, stopped)
        for click_state in range(1, count + 1):
            if stopped.is_set():
                return
            self.held_buttons.append(button)
            self.events.append(("down", button, click_state))
            self.held_buttons.remove(button)
            self.events.append(("up", button, click_state))

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> None:
        self.move(start, stopped)
        self.held_buttons.append("left")
        self.events.append(("down", "left", 1))
        self.drag_started.set()
        last = start
        try:
            for index, point in enumerate(drag_path(start, end)):
                if stopped.is_set():
                    return
                if self.drag_error is not None and index == self.drag_error_step:
                    raise self.drag_error
                self.where = last = point
                self.events.append(("drag", point))
                stopped.wait(self.drag_step_s)
        finally:
            self.held_buttons.remove("left")
            self.events.append(("up", "left", last))
            if self.order is not None:
                self.order.append("drag_end")

    def type_text(self, text: str, stopped: Event) -> None:
        self.type_started.set()
        if self.type_gate is not None:
            self.type_gate.wait(10)
        for index, character in enumerate(text):
            if stopped.is_set():
                return
            if self.fail_after_chars is not None and index == self.fail_after_chars:
                raise ValueError(f"cannot type {character!r} at position {index}")
            self.events.append(("type", character))

    def require_keys(self, keys: Sequence[str]) -> None:
        if not keys or not all(keys) or UNKNOWN_KEY in keys:
            raise ValueError(f"unknown key in {list(keys)!r}")

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        pressed: list[str] = []
        try:
            for key in keys:
                if stopped.is_set():
                    return
                self.held_keys.append(key)
                pressed.append(key)
                self.events.append(("press", key))
        finally:
            for key in reversed(pressed):
                self.held_keys.remove(key)
                self.events.append(("release", key))

    def release_all(self) -> None:
        if self.order is not None:
            self.order.append("release_all")
        self.held_buttons.clear()
        self.held_keys.clear()


