import importlib
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from pathlib import Path

from dexter_adapter_linux.lock import screen_lock
from dexter_adapter_linux.overlay import with_feedback
from dexter_adapter_linux.wayland import config
from dexter_adapter_linux.wayland.capture import WaylandFrameSource
from dexter_adapter_linux.wayland.desktop import WaylandDesktop
from dexter_adapter_linux.wayland.link import RECOVERY, Link
from dexter_adapter_linux.wayland.permissions import WaylandPermissions
from dexter_adapter_linux.wayland.portal import CURSOR_METADATA, Bus, PortalDenied, open_portal
from dexter_adapter_linux.wayland.tokens import MemoryTokenStore, RestoreTokenStore
from dexter_adapter_linux.wayland.watch import WaylandWatch
from dexter_client.adapter import MouseWatch, ScreenLock, UserMouseHandler, WatchFailureHandler
from vla_client.screen import Desktop, FrameSource
from vla_protocol import Platform


class MissingCaptureChild(RuntimeError):
    pass


def default_child_command() -> list[str]:
    return [str(Path(__file__).with_name(config.CHILD_NAME))]


def default_bus() -> Bus:
    return importlib.import_module("dexter_adapter_linux.wayland.bus").open_session_bus()


class WaylandAdapter:
    name = Platform.LINUX
    cursor_mode = CURSOR_METADATA

    def __init__(
        self,
        token_store: RestoreTokenStore | None = None,
        *,
        bus_factory: Callable[[], Bus] = default_bus,
        child_command: list[str] | None = None,
        clipboard_typing: bool = False,
    ) -> None:
        self.tokens: RestoreTokenStore = MemoryTokenStore() if token_store is None else token_store
        self.bus_factory = bus_factory
        self.child_command = default_child_command() if child_command is None else child_command
        self.clipboard_typing = clipboard_typing
        self.link: Link | None = None
        self.denial: str | None = None
        self.watch: WaylandWatch | None = None

    def require_link(self, what: str) -> Link:
        link = self.link
        if link is None:
            raise RuntimeError(
                f"{what} needs an open Wayland session. Enter adapter.permissions() first. "
                "One WaylandAdapter serves one session at a time."
            )
        return link

    def recovery(self) -> str:
        if self.denial is None:
            return RECOVERY
        return f"{self.denial}. {RECOVERY} Tick \"Allow Remote Interaction\" in the prompt."

    def desktop(self) -> Desktop:
        desktop = WaylandDesktop(self.require_link("input"), clipboard_typing=self.clipboard_typing)
        return with_feedback(desktop, enabled_by_default=False)

    def capture(self) -> FrameSource:
        return WaylandFrameSource(self.require_link("capture"))

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        watch = WaylandWatch(self.require_link("mouse watching"), callback, on_failure)
        watch.start()
        self.watch = watch
        return watch

    def screen_lock(self) -> ScreenLock:
        return screen_lock()

    def restorable(self) -> bool:
        return self.tokens.load() is not None

    def attempt(self) -> None:
        self.denial = None
        bus = self.bus_factory()
        try:
            portal = open_portal(bus, self.tokens, cursor_mode=self.cursor_mode)
        except PortalDenied as denied:
            bus.close()
            self.denial = str(denied)
            return
        except BaseException:
            bus.close()
            raise
        self.link = Link(portal, bus, self.tokens, self.child_command)

    def require_child(self) -> None:
        executable = Path(self.child_command[0])
        if not executable.is_file():
            raise MissingCaptureChild(
                f"the Wayland capture executable {executable} is missing. Install the dexter-adapter-linux release wheel "
                "or run .venv/bin/python src/adapters/linux/hatch_build.py in a development checkout."
            )

    @contextmanager
    def permissions(self) -> Iterator[WaylandPermissions]:
        self.require_child()
        permissions = WaylandPermissions(self)
        try:
            permissions.restore()
            yield permissions
        finally:
            link, self.link = self.link, None
            watch, self.watch = self.watch, None
            try:
                if watch is not None:
                    watch.stop()
            finally:
                if link is not None:
                    link.close()
