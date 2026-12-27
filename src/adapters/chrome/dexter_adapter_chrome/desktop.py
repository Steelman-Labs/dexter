import time
from dataclasses import dataclass
from typing import ClassVar

from dexter_adapter_chrome.browser import Browser, require_web_url
from dexter_client.actions import Action
from dexter_client.mouse import drag_path
from vla_client.config import DOUBLE_CLICK_PX, DOUBLE_CLICK_S
from vla_client.screen import MouseCommand, ScreenPoint, WindowInfo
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


@dataclass(frozen=True)
class Press:
    button: str
    at: ScreenPoint
    started: float
    count: int

    def continues(self, button, at, now):
        distance = max(abs(at.x - self.at.x), abs(at.y - self.at.y))
        return self.button == button and distance <= DOUBLE_CLICK_PX and now - self.started <= DOUBLE_CLICK_S


class ChromeDesktop:
    def __init__(self, browser: Browser):
        self.browser = browser
        self.page = browser.page
        self.held: dict[str, int] = {}
        self.previous: Press | None = None

    def display_rects(self):
        return (self.browser.display,)

    def list_windows(self):
        return (WindowInfo(1, "Chrome", self.browser.run(self.page.title()), self.browser.display),)

    def position(self):
        return self.browser.cursor

    def apply(self, command: MouseCommand):
        self.browser.run(self.send(command))

    async def press(self, button, point):
        now = time.monotonic()
        last = self.previous
        count = last.count + 1 if last and last.continues(button, point, now) else 1
        await self.page.mouse.down(button=button, click_count=count)
        self.held[button] = count
        self.previous = Press(button, point, now, count)

    async def send(self, command):
        point = command.position
        mouse = self.page.mouse
        if point != self.position():
            await mouse.move(point.x, point.y)
            self.browser.cursor = point
        for button, down in [("left", command.left_down), ("right", command.right_down)]:
            if down and button not in self.held:
                await self.press(button, point)
            elif not down and button in self.held:
                await mouse.up(button=button, click_count=self.held[button])
                del self.held[button]
        if command.scroll_ticks:
            await mouse.wheel(0, -command.scroll_ticks * SCROLL_PX_PER_NOTCH)

    def move(self, to, stopped):
        if not stopped.is_set():
            self.apply(MouseCommand(to, False, False, 0))

    def click(self, at, button, count, stopped):
        if not stopped.is_set():
            self.browser.run(self.page.mouse.click(at.x, at.y, button=button, click_count=count))
            self.browser.cursor = at
            self.previous = None

    def drag(self, start, end, stopped):
        try:
            for point in [start, *drag_path(start, end)]:
                if stopped.is_set():
                    break
                self.apply(MouseCommand(point, True, False, 0))
        finally:
            self.release_all()

    def release_all(self):
        if self.held and not self.browser.failure:
            self.apply(MouseCommand(self.position(), False, False, 0))

    def type_text(self, text, stopped):
        if not stopped.is_set():
            self.browser.run(self.page.keyboard.insert_text(text))

    def require_keys(self, keys):
        for key in keys:
            key_name(key)

    def press_keys(self, keys, stopped):
        names = [key_name(k) for k in keys]
        if not stopped.is_set():
            self.browser.run(self.chord(names))

    async def chord(self, names):
        held = []
        try:
            for name in names:
                await self.page.keyboard.down(name)
                held.append(name)
        finally:
            for name in reversed(held):
                await self.page.keyboard.up(name)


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
            browser.run(browser.navigate(self.url, stopped))
