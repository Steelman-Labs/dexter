import re
from collections.abc import Sequence
from dataclasses import dataclass
from threading import Event
from typing import ClassVar

from dexter_adapter_chrome.browser import Browser, require_web_url
from dexter_client.actions import Action
from dexter_client.keyboard import HeldKeys, resolve_chord
from dexter_client.mouse import ButtonChange, PointerInput
from vla_client.screen import ScreenPoint, WindowInfo
from vla_protocol.config import SCROLL_PX_PER_NOTCH

KEY_NAMES = {
    "enter": "Enter",
    "esc": "Escape",
    "tab": "Tab",
    "space": "Space",
    "backspace": "Backspace",
    "delete": "Delete",
    "cmd": "Meta",
    "ctrl": "Control",
    "shift": "Shift",
    "alt": "Alt",
    "home": "Home",
    "end": "End",
    "page_up": "PageUp",
    "page_down": "PageDown",
    **{k: "Arrow" + k.title() for k in ("left", "right", "up", "down")},
}


def key_name(name):
    if len(name) == 1 and name.isascii() and name.isprintable():
        return name
    if name not in KEY_NAMES:
        raise ValueError(f"unknown Chrome key {name!r}")
    return KEY_NAMES[name]


class ChromeDesktop(PointerInput):
    def __init__(self, browser: Browser):
        super().__init__(drag_hold_s=0, drag_step_s=0)
        self.browser = browser
        self.page = browser.page
        self.chord = HeldKeys[str](self)
        self.cursor = browser.center

    def display_rects(self):
        return (self.browser.display,)

    def list_windows(self):
        return (WindowInfo(1, "Chrome", self.browser.run(self.page.title()), self.browser.display),)

    def position(self):
        return self.cursor

    def send_motion(self, point: ScreenPoint) -> None:
        if point != self.position():
            self.browser.run(self.page.mouse.move(point.x, point.y))
            self.cursor = point

    def send_button(self, change: ButtonChange) -> None:
        send = self.page.mouse.down if change.down else self.page.mouse.up
        self.browser.run(send(button=change.button, click_count=change.count))

    def scroll(self, ticks: int) -> None:
        self.browser.run(self.page.mouse.wheel(0, -ticks * SCROLL_PX_PER_NOTCH))

    def send_clicks(self, at, button, count, stopped):
        self.move(at, stopped)
        self.browser.run(self.page.mouse.click(at.x, at.y, button=button, click_count=count))

    def release_all(self):
        if self.browser.failure:
            self.held_buttons.clear()
            self.chord.discard()
            return
        try:
            self.release_buttons()
        finally:
            self.chord.release_all()

    def type_text(self, text, stopped):
        for part in re.split(r"(\r\n|[\r\n\t])", text):
            if stopped.is_set():
                return
            if part == "\t":
                self.press_keys(["tab"], stopped)
            elif part in {"\r", "\n", "\r\n"}:
                self.press_keys(["enter"], stopped)
            elif part:
                self.browser.run(self.page.keyboard.insert_text(part))

    def require_keys(self, keys: Sequence[str]) -> None:
        resolve_chord(keys, key_name)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.chord.play(resolve_chord(keys, key_name), stopped)

    def press(self, key: str) -> None:
        self.browser.run(self.page.keyboard.down(key))

    def release(self, key: str) -> None:
        self.browser.run(self.page.keyboard.up(key))


@dataclass(frozen=True)
class OpenUrl(Action):
    url: str
    tool: ClassVar[str] = "open_url"

    def __post_init__(self):
        super().__post_init__()
        require_web_url(self.url)

    def run(self, controls, stopped):
        if not isinstance(controls.desktop, ChromeDesktop):
            raise ValueError("open_url needs a background session")
        browser = controls.desktop.browser
        if not stopped.is_set():
            browser.open_url(self.url, stopped)
