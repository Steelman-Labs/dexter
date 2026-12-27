import sys
from abc import ABC, abstractmethod
from collections.abc import Callable, Iterator
from contextlib import AbstractContextManager, contextmanager
from dataclasses import dataclass
from threading import Event, Lock
from typing import Protocol, runtime_checkable

from dexter_client.errors import Cancelled, ScreenBusy, SessionError
from dexter_client.navigation import require_web_url
from dexter_client.page import PageInput
from dexter_client.permissions import Permissions
from vla_client.screen import FrameSource, InputSurface
from vla_protocol import Platform, Rect

__all__ = [
    "Holder",
    "MouseWatch",
    "Adapter",
    "DesktopAdapter",
    "PageAdapter",
    "ScreenBusy",
    "ScreenLock",
    "UserMouseHandler",
    "WatchFailureHandler",
]

UserMouseHandler = Callable[[float], None]
WatchFailureHandler = Callable[[Exception], None]


@dataclass(frozen=True)
class Holder:
    pid: int
    started_at: str


class MouseWatch(Protocol):
    def stop(self) -> None: ...


class ScreenLock(Protocol):
    def acquire(self) -> None: ...

    def release(self) -> None: ...


@runtime_checkable
class DesktopAdapter(Protocol):

    @property
    def name(self) -> Platform: ...

    def desktop(self) -> InputSurface: ...

    def capture(self) -> FrameSource: ...

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch: ...

    def screen_lock(self) -> ScreenLock: ...

    def permissions(self) -> AbstractContextManager[Permissions]: ...


def host_platform() -> Platform:
    platforms = {"darwin": Platform.MACOS, "linux": Platform.LINUX, "win32": Platform.WINDOWS}
    if sys.platform not in platforms:
        raise RuntimeError(f"Unsupported page platform: {sys.platform}")
    return platforms[sys.platform]


class PageAdapter(ABC):

    def __init__(self, start_url: str, size: tuple[int, int]) -> None:
        self.name = host_platform()
        self.start_url = require_web_url(start_url)
        self.display = Rect(0, 0, *size)
        self.lock = Lock()

    @abstractmethod
    def launch(self) -> AbstractContextManager[PageInput]: ...

    @contextmanager
    def open_page(self, stopped: Event | None = None) -> Iterator[PageInput]:
        if stopped is None:
            stopped = Event()
        if not self.lock.acquire(blocking=False):
            raise SessionError("This adapter is already in use. Close its session first.")
        try:
            with self.launch() as page:
                if stopped.is_set():
                    raise Cancelled
                page.open_url(self.start_url, stopped)
                if stopped.is_set():
                    raise Cancelled
                yield page
        finally:
            self.lock.release()


Adapter = DesktopAdapter | PageAdapter
