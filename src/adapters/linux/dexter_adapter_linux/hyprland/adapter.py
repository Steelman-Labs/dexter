from collections.abc import Callable, Iterator
from contextlib import contextmanager

from dexter_adapter_linux.hyprland.capture import grim_frame_source
from dexter_adapter_linux.hyprland.desktop import HyprlandDesktop
from dexter_adapter_linux.hyprland.link import Link
from dexter_adapter_linux.hyprland.permissions import HyprlandPermissions
from dexter_adapter_linux.hyprland.watch import HyprlandMouseWatch
from dexter_adapter_linux.lock import screen_lock
from dexter_client.adapter import MouseWatch, ScreenLock, UserMouseHandler, WatchFailureHandler
from vla_client.screen import Desktop, FrameSource
from vla_protocol import Platform


class HyprlandAdapter:
    """Drives Hyprland through its own protocols, as its portal offers no RemoteDesktop.

    A wlr virtual pointer moves the mouse, a virtual keyboard presses keys by
    evdev keycode, wtype types text, grim captures and Hyprland's socket tells
    where the cursor is and which windows are open.
    """

    name = Platform.LINUX

    def __init__(self, link_factory: Callable[[], Link] = Link) -> None:
        self.link_factory = link_factory
        self.link: Link | None = None

    def require_link(self) -> Link:
        if self.link is None:
            self.link = self.link_factory()
        return self.link

    def desktop(self) -> Desktop:
        return HyprlandDesktop(self.require_link())

    def capture(self) -> FrameSource:
        return grim_frame_source()

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        watch = HyprlandMouseWatch(self.require_link(), callback, on_failure)
        watch.start()
        return watch

    def screen_lock(self) -> ScreenLock:
        return screen_lock()

    @contextmanager
    def permissions(self) -> Iterator[HyprlandPermissions]:
        try:
            yield HyprlandPermissions()
        finally:
            link, self.link = self.link, None
            if link is not None:
                link.close()
