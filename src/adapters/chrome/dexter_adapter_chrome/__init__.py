import sys
from contextlib import contextmanager
from threading import Lock

from dexter_adapter_chrome.browser import Browser, require_web_url
from dexter_adapter_chrome.desktop import ChromeDesktop, OpenUrl
from dexter_client import ScreenBusy
from vla_protocol import Platform, Rect

__all__ = ["ChromeAdapter", "OpenUrl"]


class SessionLock:
    def __init__(self):
        self.lock = Lock()

    def acquire(self):
        if not self.lock.acquire(blocking=False):
            raise ScreenBusy(None)

    def release(self):
        self.lock.release()


class NoPermissions:
    def missing(self):
        return []

    def request(self, permission):
        raise ValueError("Hidden Chrome needs no system permission")


class NoMouseWatch:
    def stop(self):
        pass


class ChromeAdapter:
    name = {"darwin": Platform.MACOS, "linux": Platform.LINUX, "win32": Platform.WINDOWS}[sys.platform]

    def __init__(self, start_url: str, size: tuple[int, int]):
        self.start_url = require_web_url(start_url)
        self.display = Rect(0, 0, *size)
        self.lock = SessionLock()
        self.active: ChromeDesktop | None = None

    def screen_lock(self):
        return self.lock

    @contextmanager
    def permissions(self):
        with Browser(self.display).running(self.start_url) as browser:
            self.active = ChromeDesktop(browser)
            try:
                yield NoPermissions()
            finally:
                self.active = None

    def desktop(self):
        if self.active is None:
            raise RuntimeError("Enter permissions before using Chrome")
        return self.active

    def capture(self):
        return self.desktop().browser

    def watch_mouse(self, callback, on_failure):
        return NoMouseWatch()
