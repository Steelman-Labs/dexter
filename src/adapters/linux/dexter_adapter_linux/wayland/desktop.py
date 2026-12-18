import threading
import time
from collections.abc import Iterable, Sequence
from threading import Event

from dexter_adapter_linux.clipboard import ClipboardUnavailable, paste_text
from dexter_adapter_linux.wayland import config
from dexter_adapter_linux.wayland.keysyms import keysym_for_character, keysym_for_key
from dexter_adapter_linux.wayland.link import Link
from dexter_client.mouse import CursorUnavailable, paced_drag
from vla_client.screen import ButtonName, MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect

TYPEABLE_NAMED = "\n\t"


def keysym_for_typed_character(character: str, index: int) -> int:
    if character in TYPEABLE_NAMED or " " <= character <= "~":
        return keysym_for_character(character)
    raise ValueError(
        f"cannot type {character!r} at position {index}: Wayland gives no access to the keyboard layout, "
        "so Dexter types only ASCII there"
    )


class WaylandDesktop:
    def __init__(self, link: Link, *, clipboard_typing: bool = False) -> None:
        self.link = link
        self.clipboard_typing = clipboard_typing
        self.left_down = False
        self.right_down = False
        self.held_keysyms: list[int] = []
        self.held_lock = threading.Lock()

    def display_rects(self) -> tuple[Rect, ...]:
        return (self.link.display,)

    def list_windows(self) -> tuple[WindowInfo, ...]:
        return ()

    def position(self) -> ScreenPoint:
        observation = self.link.observe()
        if observation.x is None or observation.y is None:
            raise CursorUnavailable("the stream reports no cursor position")
        return ScreenPoint(round(observation.x), round(observation.y))

    def apply(self, command: MouseCommand) -> None:
        self.apply_cancellable(command, None)

    def apply_cancellable(self, command: MouseCommand, stopped: Event | None) -> None:
        self.send_motion(command.position)
        if command.left_down != self.left_down:
            self.send_button("left", config.BUTTON_PRESSED if command.left_down else config.BUTTON_RELEASED)
        if command.right_down != self.right_down:
            self.send_button("right", config.BUTTON_PRESSED if command.right_down else config.BUTTON_RELEASED)
        if command.scroll_ticks and (stopped is None or not stopped.is_set()):
            self.link.notify("NotifyPointerAxisDiscrete", "ui", (config.AXIS_VERTICAL, -command.scroll_ticks))

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        if stopped.is_set():
            return
        self.send_motion(to)

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        if not 1 <= count <= config.MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {config.MAX_CLICK_COUNT}")
        self.move(at, stopped)
        for index in range(count):
            if stopped.is_set():
                return
            self.send_button(button, config.BUTTON_PRESSED)
            try:
                stopped.wait(config.CLICK_HOLD_S)
            finally:
                self.send_button(button, config.BUTTON_RELEASED, releasing=True)
            if index + 1 < count:
                stopped.wait(config.CLICK_GAP_S)

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> None:
        self.drag_with_path(start, paced_drag(start, end, stopped, config.DRAG_STEP_S), stopped)

    def drag_with_path(self, start: ScreenPoint, path: Iterable[ScreenPoint], stopped: Event) -> None:
        self.move(start, stopped)
        if stopped.is_set():
            return
        self.send_button("left", config.BUTTON_PRESSED)
        try:
            if stopped.wait(config.DRAG_HOLD_S):
                return
            for point in path:
                if stopped.is_set():
                    return
                self.send_motion(point)
        finally:
            self.send_button("left", config.BUTTON_RELEASED, releasing=True)

    def release_all(self) -> None:
        try:
            if self.left_down:
                self.send_button("left", config.BUTTON_RELEASED, releasing=True)
        finally:
            try:
                if self.right_down:
                    self.send_button("right", config.BUTTON_RELEASED, releasing=True)
            finally:
                with self.held_lock:
                    held = list(reversed(self.held_keysyms))
                self.release_keysyms(held)

    def type_text(self, text: str, stopped: Event) -> None:
        if not text or stopped.is_set():
            return
        if self.clipboard_typing:
            self.link.require_alive()
            try:
                paste_text(text, stopped, self.press_keys)
                return
            except ClipboardUnavailable:
                if not text.isascii():
                    raise
        keysyms = [keysym_for_typed_character(character, index) for index, character in enumerate(text)]
        for keysym in keysyms:
            if stopped.is_set():
                return
            self.press_keysyms([keysym])

    def paste_terminal(self, text: str, stopped: Event) -> None:
        if not self.clipboard_typing:
            raise ClipboardUnavailable("terminal paste requires Wayland clipboard typing")
        if text and not stopped.is_set():
            self.link.require_alive()
            paste_text(text, stopped, self.press_keys, terminal=True)

    def require_keys(self, keys: Sequence[str]) -> None:
        if not keys:
            raise ValueError("no keys given")
        for name in keys:
            keysym_for_key(name)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        if not keys:
            raise ValueError("no keys given")
        keysyms = [keysym_for_key(name) for name in keys]
        if stopped.is_set():
            return
        self.press_keysyms(keysyms, stopped)

    def press_keysyms(self, keysyms: list[int], stopped: Event | None = None) -> None:
        pressed: list[int] = []
        try:
            for keysym in keysyms:
                if stopped is not None and stopped.is_set():
                    return
                self.link.notify("NotifyKeyboardKeysym", "iu", (keysym, config.KEY_PRESSED))
                with self.held_lock:
                    self.held_keysyms.append(keysym)
                pressed.append(keysym)
        finally:
            self.release_keysyms(list(reversed(pressed)))

    def release_keysyms(self, keysyms: list[int]) -> None:
        failure: BaseException | None = None
        for keysym in keysyms:
            try:
                self.link.notify("NotifyKeyboardKeysym", "iu", (keysym, config.KEY_RELEASED), releasing=True)
            except BaseException as error:  # noqa: BLE001
                failure = failure or error
            with self.held_lock:
                if keysym in self.held_keysyms:
                    self.held_keysyms.remove(keysym)
        if failure is not None:
            raise failure

    def send_motion(self, point: ScreenPoint) -> None:
        display = self.link.display
        if not (display.x <= point.x < display.x + display.w and display.y <= point.y < display.y + display.h):
            raise ValueError(f"{point} is outside the shared display {display}")
        self.link.require_alive()
        self.link.sent.record(point, time.monotonic())
        self.link.notify(
            "NotifyPointerMotionAbsolute",
            "udd",
            (self.link.portal.node, float(point.x - display.x), float(point.y - display.y)),
        )

    def send_button(self, button: ButtonName, state: int, *, releasing: bool = False) -> None:
        self.link.notify("NotifyPointerButton", "iu", (config.BUTTON_CODES[button], state), releasing=releasing)
        down = state == config.BUTTON_PRESSED
        if button == "left":
            self.left_down = down
        else:
            self.right_down = down
