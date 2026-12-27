import logging
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import ExitStack, contextmanager
from dataclasses import dataclass

import mss
import Quartz
from pynput import keyboard
from pynput._util.darwin import get_unicode_to_keycode_map
from pynput.keyboard import Controller as KeyboardController

from dexter_adapter_mac.config import TYPE_KEY_GAP_S
from dexter_client.config import DRAG_HOLD_S, DRAG_STEP_S
from dexter_client.mouse import ButtonChange, PointerInput
from vla_client.config import NORMAL_WINDOW_LAYER
from vla_client.screen import ButtonName, ScreenPoint, WindowInfo, sizeable
from vla_protocol import Rect
from vla_protocol.config import SCROLL_PX_PER_NOTCH

PynputKey = keyboard.Key | keyboard.KeyCode
CHROME_PX_PER_LINE = 40
LINES_PER_NOTCH = SCROLL_PX_PER_NOTCH // CHROME_PX_PER_LINE
KEYPAD_KEYCODES = range(0x41, 0x5D)

logger = logging.getLogger(__name__)


@dataclass
class LeftPress:
    started_s: float
    at: ScreenPoint
    drag_events: int = 0


SHIFT_KEYS = (keyboard.Key.shift, keyboard.Key.shift_l, keyboard.Key.shift_r)
US_KEYS = {
    "a": 0x00,
    "s": 0x01,
    "d": 0x02,
    "f": 0x03,
    "h": 0x04,
    "g": 0x05,
    "z": 0x06,
    "x": 0x07,
    "c": 0x08,
    "v": 0x09,
    "b": 0x0B,
    "q": 0x0C,
    "w": 0x0D,
    "e": 0x0E,
    "r": 0x0F,
    "y": 0x10,
    "t": 0x11,
    "1": 0x12,
    "2": 0x13,
    "3": 0x14,
    "4": 0x15,
    "6": 0x16,
    "5": 0x17,
    "=": 0x18,
    "9": 0x19,
    "7": 0x1A,
    "-": 0x1B,
    "8": 0x1C,
    "0": 0x1D,
    "]": 0x1E,
    "o": 0x1F,
    "u": 0x20,
    "[": 0x21,
    "i": 0x22,
    "p": 0x23,
    "l": 0x25,
    "j": 0x26,
    "'": 0x27,
    "k": 0x28,
    ";": 0x29,
    "\\": 0x2A,
    ",": 0x2B,
    "/": 0x2C,
    "n": 0x2D,
    "m": 0x2E,
    ".": 0x2F,
    "`": 0x32,
}

BUTTON_EVENTS = {
    "left": (Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp, Quartz.kCGMouseButtonLeft),
    "right": (Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp, Quartz.kCGMouseButtonRight),
}


def resolve_key(name: str) -> PynputKey:
    if len(name) == 1 and name.lower() in US_KEYS:
        return keyboard.KeyCode.from_vk(US_KEYS[name.lower()])
    if name in keyboard.Key.__members__:
        return keyboard.Key[name]
    if len(name) == 1:
        return keyboard.KeyCode.from_char(name)
    raise ValueError(f"unknown key {name!r}; use a pynput Key name or one character")


def keypad_characters() -> frozenset[str]:
    keys = get_unicode_to_keycode_map().items()
    return frozenset(character for character, code in keys if code in KEYPAD_KEYCODES and character.isprintable())


def resolve_keys(names: Sequence[str]) -> list[PynputKey]:
    if not names:
        raise ValueError("no keys given")
    keys = [resolve_key(name) for name in names]
    first_capital = next((index for index, name in enumerate(names) if is_capital(name)), None)
    if first_capital is not None:
        place_shift_before(keys, first_capital)
    return keys


def is_capital(name: str) -> bool:
    return len(name) == 1 and name.isupper() and name.lower() in US_KEYS


def place_shift_before(keys: list[PynputKey], index: int) -> None:
    if any(key in SHIFT_KEYS for key in keys[:index]):
        return
    later = next((at for at in range(index, len(keys)) if keys[at] in SHIFT_KEYS), None)
    shift = keys.pop(later) if later is not None else keyboard.Key.shift
    keys.insert(index, shift)


def monitor_rect(monitor: dict) -> Rect:
    return Rect(monitor["left"], monitor["top"], monitor["width"], monitor["height"])


def window_info(window: dict) -> WindowInfo:
    bounds = window["kCGWindowBounds"]
    rect = Rect(int(bounds["X"]), int(bounds["Y"]), int(bounds["Width"]), int(bounds["Height"]))
    return WindowInfo(
        int(window["kCGWindowNumber"]),
        window.get("kCGWindowOwnerName", "") or "",
        window.get("kCGWindowName", "") or "",
        rect,
    )


class MacDesktop(PointerInput):
    def __init__(self) -> None:
        super().__init__(drag_hold_s=DRAG_HOLD_S, drag_step_s=DRAG_STEP_S)
        self.keys = KeyboardController()
        self.keypad_characters = keypad_characters()
        self.held_keys: list[PynputKey] = []
        self.held_keys_lock = threading.Lock()
        self.left_press: LeftPress | None = None

    def display_rects(self) -> tuple[Rect, ...]:
        with mss.MSS() as source:
            return tuple(monitor_rect(monitor) for monitor in source.monitors[1:])

    def list_windows(self) -> tuple[WindowInfo, ...]:
        options = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
        listed = Quartz.CGWindowListCopyWindowInfo(options, Quartz.kCGNullWindowID)
        normal = [w for w in listed if w.get("kCGWindowLayer", 0) == NORMAL_WINDOW_LAYER]
        return sizeable([window_info(window) for window in normal])

    def position(self) -> ScreenPoint:
        location = Quartz.CGEventGetLocation(Quartz.CGEventCreate(None))
        return ScreenPoint(int(location.x), int(location.y))

    def send_clicks(self, at: ScreenPoint, button: ButtonName, count: int, stopped: threading.Event) -> None:
        self.move(at, stopped)
        for index in range(1, count + 1):
            if stopped.is_set():
                return
            self._press(button, index)
            self._release(button, releasing=True)

    def send_button(self, change: ButtonChange) -> None:
        down_event, up_event, number = BUTTON_EVENTS[change.button]
        self.post_mouse(down_event if change.down else up_event, self.commanded_point(), number, change.count)
        if change.button == "left":
            self.trace_left_edge(down=change.down)

    def trace_left_edge(self, *, down: bool) -> None:
        point = self.commanded_point()
        if down:
            self.left_press = LeftPress(time.monotonic(), point)
            return
        press = self.left_press
        if press is None:
            return
        self.left_press = None
        logger.info(
            "left press held %.0f ms, press at (%d, %d), release at (%d, %d), %d drag events",
            (time.monotonic() - press.started_s) * 1000,
            press.at.x,
            press.at.y,
            point.x,
            point.y,
            press.drag_events,
        )

    def send_motion(self, point: ScreenPoint) -> None:
        if self.left_down:
            if self.left_press is not None:
                self.left_press.drag_events += 1
            self.post_mouse(Quartz.kCGEventLeftMouseDragged, point, Quartz.kCGMouseButtonLeft)
        elif self.right_down:
            self.post_mouse(Quartz.kCGEventRightMouseDragged, point, Quartz.kCGMouseButtonRight)
        else:
            self.post_mouse(Quartz.kCGEventMouseMoved, point, Quartz.kCGMouseButtonLeft)

    def post_mouse(self, event_type: int, point: ScreenPoint, button: int, click_state: int = 0) -> None:
        event = Quartz.CGEventCreateMouseEvent(None, event_type, (point.x, point.y), button)
        if click_state:
            Quartz.CGEventSetIntegerValueField(event, Quartz.kCGMouseEventClickState, click_state)
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def scroll(self, ticks: int) -> None:
        point = self.commanded_point()
        event = Quartz.CGEventCreateScrollWheelEvent(None, Quartz.kCGScrollEventUnitLine, 1, ticks * LINES_PER_NOTCH)
        Quartz.CGEventSetLocation(event, (point.x, point.y))
        Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def release_all(self) -> None:
        self.release_buttons()
        with self.held_keys_lock:
            held = list(self.held_keys)
        self.release_keys(held)

    def type_text(self, text: str, stopped: threading.Event) -> None:
        for index, character in enumerate(text):
            if index and stopped.wait(TYPE_KEY_GAP_S):
                return
            if stopped.is_set():
                return
            if character in self.keypad_characters:
                self.post_text(character)
                continue
            try:
                self.keys.type(character)
            except KeyboardController.InvalidCharacterException as error:
                raise ValueError(
                    f"cannot type {character!r} at position {index}; the {index} characters before it were typed"
                ) from error

    def post_text(self, character: str) -> None:
        for is_down in (True, False):
            event = Quartz.CGEventCreateKeyboardEvent(None, 0, is_down)
            Quartz.CGEventSetFlags(event, 0)
            Quartz.CGEventKeyboardSetUnicodeString(event, len(character), character)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, event)

    def require_keys(self, keys: Sequence[str]) -> None:
        resolve_keys(keys)

    def press_keys(self, keys: Sequence[str], stopped: threading.Event) -> None:
        if stopped.is_set():
            return
        with self.pressed(keys):
            pass

    @contextmanager
    def pressed(self, keys: Sequence[str]) -> Iterator[None]:
        pressed: list[PynputKey] = []
        try:
            for key in resolve_keys(keys):
                self.keys.press(key)
                with self.held_keys_lock:
                    self.held_keys.append(key)
                pressed.append(key)
            yield
        finally:
            self.release_keys(pressed)

    def release_keys(self, keys: list[PynputKey]) -> None:
        with ExitStack() as releases:
            for key in keys:
                releases.callback(self.release_key, key)

    def release_key(self, key: PynputKey) -> None:
        self.keys.release(key)
        with self.held_keys_lock:
            if key in self.held_keys:
                self.held_keys.remove(key)
