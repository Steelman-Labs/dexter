import time
from collections.abc import Sequence
from threading import Event

from dexter_adapter_linux.wayland import config
from dexter_adapter_linux.wayland.keysyms import keysym_for_character, keysym_for_key
from dexter_adapter_linux.wayland.link import Link
from dexter_client.config import DRAG_STEP_S
from dexter_client.keyboard import HeldKeys, resolve_chord
from dexter_client.mouse import ButtonChange, PointerInput
from vla_client.screen import ButtonName, ScreenPoint, WindowInfo
from vla_protocol import Rect

TYPEABLE_NAMED = "\n\t"


class CursorUnavailable(RuntimeError):
    pass


def keysym_for_typed_character(character: str, index: int) -> int:
    if character in TYPEABLE_NAMED or " " <= character <= "~":
        return keysym_for_character(character)
    raise ValueError(
        f"cannot type {character!r} at position {index}: Wayland gives no access to the keyboard layout, "
        "so Dexter types only ASCII there"
    )


class WaylandDesktop(PointerInput):
    def __init__(self, link: Link) -> None:
        super().__init__(drag_hold_s=config.DRAG_HOLD_S, drag_step_s=DRAG_STEP_S)
        self.link = link
        self.chord = HeldKeys[int](self)

    def display_rects(self) -> tuple[Rect, ...]:
        return (self.link.display,)

    def list_windows(self) -> tuple[WindowInfo, ...]:
        return ()

    def position(self) -> ScreenPoint:
        observation = self.link.observe()
        if observation.x is None or observation.y is None:
            raise CursorUnavailable("the stream reports no cursor position")
        return ScreenPoint(round(observation.x), round(observation.y))

    def scroll(self, ticks: int) -> None:
        self.link.notify("NotifyPointerAxisDiscrete", "ui", (config.AXIS_VERTICAL, -ticks))

    def send_clicks(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        self.move(at, stopped)
        for index in range(count):
            if stopped.is_set():
                return
            self.press_button(button, index + 1)
            try:
                stopped.wait(config.CLICK_HOLD_S)
            finally:
                self.release_button(button, releasing=True)
            if index + 1 < count:
                stopped.wait(config.CLICK_GAP_S)

    def release_all(self) -> None:
        try:
            self.release_buttons()
        finally:
            self.chord.release_all()

    def type_text(self, text: str, stopped: Event) -> None:
        keysyms = [keysym_for_typed_character(character, index) for index, character in enumerate(text)]
        for keysym in keysyms:
            if stopped.is_set():
                return
            self.chord.play([keysym], stopped)

    def require_keys(self, keys: Sequence[str]) -> None:
        resolve_chord(keys, keysym_for_key)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.chord.play(resolve_chord(keys, keysym_for_key), stopped)

    def press(self, key: int) -> None:
        self.link.notify("NotifyKeyboardKeysym", "iu", (key, config.KEY_PRESSED))

    def release(self, key: int) -> None:
        self.link.notify("NotifyKeyboardKeysym", "iu", (key, config.KEY_RELEASED), releasing=True)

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

    def send_button(self, change: ButtonChange) -> None:
        state = config.BUTTON_PRESSED if change.down else config.BUTTON_RELEASED
        self.link.notify(
            "NotifyPointerButton", "iu", (config.BUTTON_CODES[change.button], state), releasing=change.releasing
        )
