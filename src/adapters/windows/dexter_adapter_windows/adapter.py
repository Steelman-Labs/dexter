import sys
from collections.abc import Iterator
from contextlib import contextmanager

from dexter_adapter_windows.config import lock_directory
from dexter_adapter_windows.permissions import WindowsPermissions
from dexter_client.adapter import MouseWatch, ScreenLock, UserMouseHandler, WatchFailureHandler
from dexter_client.permissions import Permissions
from vla_client.screen import FrameSource, InputSurface
from vla_protocol import Platform

if sys.platform == "win32":
    from dexter_adapter_windows.capture import WgcFrameSource
    from dexter_adapter_windows.desktop import WindowsDesktop
    from dexter_adapter_windows.lock import WindowsScreenLock
    from dexter_adapter_windows.watch import WindowsUserMouse


class WindowsAdapter:
    name = Platform.WINDOWS

    def desktop(self) -> InputSurface:
        return WindowsDesktop()

    def capture(self) -> FrameSource:
        return WgcFrameSource()

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        watch = WindowsUserMouse(callback, on_failure)
        watch.start()
        return watch

    def screen_lock(self) -> ScreenLock:
        return WindowsScreenLock(lock_directory())

    @contextmanager
    def permissions(self) -> Iterator[Permissions]:
        yield WindowsPermissions()
