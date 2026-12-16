import importlib
from collections.abc import Iterator
from contextlib import contextmanager

from dexter_adapter_linux.lock import screen_lock
from dexter_adapter_linux.overlay import with_feedback
from dexter_client.adapter import MouseWatch, UserMouseHandler, WatchFailureHandler
from dexter_client.file_lock import FileScreenLock
from dexter_client.permissions import Permissions
from vla_client.screen import Desktop, FrameSource
from vla_protocol import Platform

__all__ = ["X11Adapter"]


def backend(module: str):
    return importlib.import_module(f"{__name__}.{module}")


class X11Adapter:

    @property
    def name(self) -> Platform:
        return Platform.LINUX

    def desktop(self) -> Desktop:
        desktop = backend("desktop").X11Desktop()
        return with_feedback(desktop, enabled_by_default=False)

    def capture(self) -> FrameSource:
        return backend("capture").x11_frame_source()

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        watch = backend("watch").X11MouseWatch(callback, on_failure)
        watch.start()
        return watch

    def screen_lock(self) -> FileScreenLock:
        return screen_lock()

    @contextmanager
    def permissions(self) -> Iterator[Permissions]:
        yield backend("permissions").X11Permissions()
