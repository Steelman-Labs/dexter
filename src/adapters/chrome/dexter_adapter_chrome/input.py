from dexter_adapter_chrome.browser import Browser
from dexter_client.mouse import ButtonChange
from dexter_client.page import PageInput
from vla_client.screen import ScreenPoint
from vla_protocol.config import SCROLL_PX_PER_NOTCH

CHROME_KEY_NAMES = {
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


def playwright_key(key: str) -> str:
    return key if len(key) == 1 else CHROME_KEY_NAMES[key]


class ChromeInput(PageInput):
    def __init__(self, browser: Browser):
        super().__init__(browser, "Chrome", browser.display)
        self.page = browser.page
        center = self.position()
        self.browser.run(self.page.mouse.move(center.x, center.y))

    def send_motion(self, point: ScreenPoint) -> None:
        self.browser.run(self.page.mouse.move(point.x, point.y))

    def send_button(self, change: ButtonChange) -> None:
        send = self.page.mouse.down if change.down else self.page.mouse.up
        self.browser.run(send(button=change.button, click_count=change.count))

    def scroll(self, ticks: int) -> None:
        self.browser.run(self.page.mouse.wheel(0, -ticks * SCROLL_PX_PER_NOTCH))

    def insert_text(self, text: str) -> None:
        self.browser.run(self.page.keyboard.insert_text(text))

    def press(self, key: str) -> None:
        self.browser.run(self.page.keyboard.down(playwright_key(key)))

    def release(self, key: str) -> None:
        self.browser.run(self.page.keyboard.up(playwright_key(key)))
