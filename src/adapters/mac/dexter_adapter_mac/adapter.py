from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from dexter_adapter_mac.config import APP_SUPPORT_PARTS
from dexter_adapter_mac.desktop import MacDesktop
from dexter_adapter_mac.frames import SckFrameSource
from dexter_adapter_mac.mouse_watch import MacUserMouse
from dexter_adapter_mac.permissions import MacPermissions
from dexter_client.adapter import MouseWatch, ScreenLock, UserMouseHandler, WatchFailureHandler
from dexter_client.file_lock import FileScreenLock
from dexter_client.permissions import Permissions
from vla_client.screen import FrameSource, InputSurface
from vla_protocol import Platform


class MacAdapter:
    name = Platform.MACOS

    def __init__(self, hidden_app_pid: int | None = None) -> None:
        self.mac_desktop = MacDesktop()
        self.hidden_app_pid = hidden_app_pid

    def desktop(self) -> InputSurface:
        return self.mac_desktop

    def capture(self) -> FrameSource:
        return SckFrameSource(hidden_app_pid=self.hidden_app_pid)

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        watch = MacUserMouse(callback, on_failure)
        watch.start()
        return watch

    def screen_lock(self) -> ScreenLock:
        return FileScreenLock(Path.home().joinpath(*APP_SUPPORT_PARTS))

    @contextmanager
    def permissions(self) -> Iterator[Permissions]:
        yield MacPermissions()
