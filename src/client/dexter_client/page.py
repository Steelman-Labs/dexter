import re
from abc import abstractmethod
from collections.abc import Sequence
from threading import Event
from typing import Protocol

from dexter_client.keyboard import NAMED_KEYS, HeldKeys, resolve_chord
from dexter_client.mouse import PointerInput
from dexter_client.navigation import Navigator
from vla_client.screen import FrameSource, ScreenPoint, WindowInfo
from vla_protocol import Rect

PAGE_KEYS = (*NAMED_KEYS, "home", "end", "page_up", "page_down")


class PageSource(FrameSource, Navigator, Protocol):
    failure: str | None

    def title(self) -> str: ...


def require_page_key(name: str) -> str:
    if name in PAGE_KEYS or (len(name) == 1 and name.isascii() and name.isprintable()):
        return name
    raise ValueError(f"unknown page key {name!r}")


class PageInput(PointerInput):
    def __init__(self, browser: PageSource, owner: str, display: Rect):
        super().__init__(drag_hold_s=0, drag_step_s=0)
        self.browser = browser
        self.owner = owner
        self.display = display
        self.chord = HeldKeys[str](self)
        self.last_commanded_point = ScreenPoint(display.w // 2, display.h // 2)

    def display_rects(self):
        return (self.display,)

    def list_windows(self):
        return (WindowInfo(1, self.owner, self.browser.title(), self.display),)

    def position(self):
        return self.commanded_point()

    def release_all(self):
        if self.browser.failure:
            self.discard_buttons()
            self.chord.discard()
            return
        try:
            self.release_buttons()
        finally:
            self.chord.release_all()

    @abstractmethod
    def insert_text(self, text: str) -> None: ...

    @abstractmethod
    def press(self, key: str) -> None: ...

    @abstractmethod
    def release(self, key: str) -> None: ...

    def type_text(self, text: str, stopped: Event) -> None:
        for part in re.split(r"(\r\n|[\r\n\t])", text):
            if stopped.is_set():
                return
            if part == "\t":
                self.press_keys(["tab"], stopped)
            elif part in {"\r", "\n", "\r\n"}:
                self.press_keys(["enter"], stopped)
            elif part:
                self.insert_text(part)

    def require_keys(self, keys: Sequence[str]) -> None:
        resolve_chord(keys, require_page_key)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.chord.play(resolve_chord(keys, require_page_key), stopped)

    def open_url(self, url: str, stopped: Event) -> None:
        self.browser.open_url(url, stopped)
