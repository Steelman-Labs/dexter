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
    evdev keycode and types text through keymaps of its own, grim captures and
    Hyprland's socket tells where the cursor is and which windows are open. Input and the mouse watch
    live as long as the permissions context, which closes both.
    """

    name = Platform.LINUX

    def __init__(self, link_factory: Callable[[], Link] = Link) -> None:
        self.link_factory = link_factory
        self.active = False
        self.link: Link | None = None
        self.watches: list[HyprlandMouseWatch] = []

    def require_link(self, what: str) -> Link:
        if not self.active:
            raise RuntimeError(f"{what} needs an open Hyprland session. Enter adapter.permissions() first.")
        if self.link is None:
            self.link = self.link_factory()
        return self.link

    def desktop(self) -> Desktop:
        return HyprlandDesktop(self.require_link("input"))

    def capture(self) -> FrameSource:
        return grim_frame_source()

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        watch = HyprlandMouseWatch(self.require_link("mouse watching"), callback, on_failure)
        self.watches.append(watch)
        watch.start()
        return watch

    def screen_lock(self) -> ScreenLock:
        return screen_lock()

    @contextmanager
    def permissions(self) -> Iterator[HyprlandPermissions]:
        if self.active:
            raise RuntimeError("one HyprlandAdapter serves one session at a time")
        self.active = True
        try:
            yield HyprlandPermissions()
        finally:
            self.active = False
            link, self.link = self.link, None
            watches, self.watches = self.watches, []
            try:
                for watch in watches:
                    watch.stop()
            finally:
                if link is not None:
                    link.close()
