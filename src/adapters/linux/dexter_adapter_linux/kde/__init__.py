"""KWin window selection and focus guards for the stock Linux adapters."""

import time
from collections.abc import Iterator
from contextlib import ExitStack, contextmanager
from threading import Event

from Xlib import X

from dexter_adapter_linux.clipboard import ClipboardUnavailable, paste_text
from dexter_adapter_linux.kde.bridge import open_kwin
from dexter_adapter_linux.kde.screencast import Screens, open_screens
from dexter_adapter_linux.kde.uinput import UInput, open_device
from dexter_adapter_linux.kde.windows import WindowControls, Workspace, bounds
from dexter_adapter_linux.overlay import with_feedback
from dexter_adapter_linux.wayland import RestoreTokenStore, WaylandAdapter
from dexter_adapter_linux.wayland.capture import CURSOR_ON_DISPLAY, Observation
from dexter_adapter_linux.wayland.desktop import WaylandDesktop
from dexter_adapter_linux.wayland.link import Link
from dexter_adapter_linux.wayland.portal import CURSOR_HIDDEN, PortalDenied
from dexter_adapter_linux.wayland.watch import WaylandWatch
from dexter_adapter_linux.x11 import X11Adapter
from dexter_adapter_linux.x11.desktop import X11Desktop
from dexter_client.adapter import MouseWatch, UserMouseHandler, WatchFailureHandler
from dexter_client.permissions import Permission, PermissionMissing, Permissions
from vla_client.screen import Desktop, FrameSource, ScreenPoint

__all__ = ["KdeWaylandAdapter", "KdeX11Adapter"]


class KdeX11Desktop(WindowControls, X11Desktop):
    def __init__(self, workspace: Workspace) -> None:
        super().__init__()
        self._workspace = workspace
        self.active_atom = self.display.intern_atom("_NET_ACTIVE_WINDOW")

    def active_xid_at(self, point: ScreenPoint) -> int:
        # XTranslateCoordinates follows the input shape of each child. Walk
        # through KWin's reparenting frames down to the actual active client.
        with self.lock:
            prop = self.root.get_full_property(self.active_atom, X.AnyPropertyType)
            if prop is None or not len(prop.value):
                raise ValueError("the X server has no active window")
            xid = int(prop.value[0])
            window = self.root
            while window:
                if window.id == xid:
                    return xid
                window = window.translate_coords(self.root, point.x, point.y).child
        raise ValueError("the active X11 window is covered at the pointer")

    def send(self, kind: int, detail: int = 0, x: int = 0, y: int = 0) -> None:
        if kind == X.MotionNotify:
            self.workspace.check(ScreenPoint(x, y), motion=not self.pressed_buttons, x11_hit=self.active_xid_at)
        elif kind == X.ButtonPress:
            self.workspace.check(self.position(), x11_hit=self.active_xid_at)
        elif kind == X.KeyPress:
            self.workspace.check()
        super().send(kind, detail, x, y)

    def paste_terminal(self, text: str, stopped: Event) -> None:
        if not text.isprintable():
            raise ValueError("terminal typing on X11 only supports printable single-line text")
        self.type_text(text, stopped)


class KdeX11Adapter(WindowControls, X11Adapter):
    @contextmanager
    def permissions(self) -> Iterator[Permissions]:
        with open_kwin() as bridge, ExitStack() as resources, super().permissions() as permissions:
            self._workspace = Workspace(bridge)
            self.workspace.bind(self.workspace.monitors)
            self.resources = resources
            try:
                yield permissions
            finally:
                self._workspace = None

    def desktop(self) -> Desktop:
        desktop = KdeX11Desktop(self.workspace)
        self.resources.callback(desktop.display.close)
        self.resources.callback(desktop.release_all)
        return with_feedback(desktop)

    def capture(self) -> FrameSource:
        if self._workspace is None:
            raise RuntimeError("capture requires an open adapter.permissions() context")
        source = super().capture()
        self.resources.callback(source.stop)
        return source

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        if self._workspace is None:
            raise RuntimeError("mouse watching requires an open adapter.permissions() context")
        watch = super().watch_mouse(callback, on_failure)
        self.resources.callback(watch.stop)
        return watch


class KdeInput:
    """WaylandDesktop transport with KWin checks at each individual press."""

    def __init__(self, workspace: Workspace, link: Link, device: UInput | None) -> None:
        self.workspace = workspace
        self.link = link
        self.device = device
        self.display = bounds(workspace.available)
        self.portal = link.portal
        self.sent = link.sent
        self.pressed: set[int] = set()

    def require_alive(self) -> None:
        self.link.require_alive()

    def fail(self, error: BaseException) -> None:
        self.link.fail(error)

    def observe(self) -> Observation:
        self.require_alive()
        point = self.workspace.cursor()
        return Observation(CURSOR_ON_DISPLAY, point.x, point.y, time.monotonic())

    def notify(self, member: str, signature: str, body: tuple, *, releasing: bool = False) -> None:
        motion = member == "NotifyPointerMotionAbsolute"
        if not releasing:
            self.link.require_alive()
            if motion:
                point = ScreenPoint(self.display.x + round(body[1]), self.display.y + round(body[2]))
                self.workspace.check(point, motion=not self.pressed)
                if self.device:
                    self.device.move(point)
                    return
            elif member in ("NotifyPointerButton", "NotifyPointerAxisDiscrete"):
                if member != "NotifyPointerButton" or body[1]:
                    self.workspace.check(cursor=True)
            else:
                self.workspace.check()
        if self.device:
            self.device.notify(member, body)
        else:
            self.link.notify(member, signature, body, releasing=releasing)
        if member == "NotifyPointerButton":
            if body[1]:
                self.pressed.add(body[0])
            else:
                self.pressed.discard(body[0])


class KdeWaylandDesktop(WindowControls, WaylandDesktop):
    def __init__(self, transport: KdeInput, *, clipboard_typing: bool) -> None:
        super().__init__(transport, clipboard_typing=clipboard_typing)
        self._workspace = transport.workspace

    def type_text(self, text: str, stopped: Event) -> None:
        if text and not stopped.is_set():
            self.check_window()
            if self.link.device is not None:
                # A physical key code would produce different text on another layout.
                if not self.clipboard_typing:
                    raise ClipboardUnavailable("typing with uinput requires Wayland clipboard typing")
                self.link.require_alive()
                paste_text(text, stopped, self.press_keys)
                return
        super().type_text(text, stopped)

    def paste_terminal(self, text: str, stopped: Event) -> None:
        self.check_window()
        super().paste_terminal(text, stopped)


class KdeWaylandAdapter(WindowControls, WaylandAdapter):
    # KWin observes the user cursor independently of the selected PipeWire stream.
    cursor_mode = CURSOR_HIDDEN

    def __init__(
        self,
        token_store: RestoreTokenStore | None = None,
        *,
        input_backend: str = "portal",
        screencast_token_store: RestoreTokenStore | None = None,
        clipboard_typing: bool = True,
        **kwargs,
    ) -> None:
        if input_backend not in ("portal", "uinput"):
            raise ValueError("KDE Wayland input_backend must be 'portal' or 'uinput'")
        self.input_backend = input_backend
        store = screencast_token_store if input_backend == "uinput" else token_store
        super().__init__(store, clipboard_typing=clipboard_typing, **kwargs)
        self.transport: KdeInput | None = None

    @contextmanager
    def permissions(self) -> Iterator[Permissions]:
        with open_kwin() as bridge, ExitStack() as resources:
            self._workspace = Workspace(bridge)
            self.resources = resources
            try:
                with super().permissions() as permissions:
                    try:
                        yield permissions
                    finally:
                        resources.close()
            finally:
                self.transport = None
                self._workspace = None

    def recovery(self) -> str:
        if self.input_backend == "uinput":
            return f"{self.denial or 'Screen sharing is required'}. Open a new session and share the needed monitors."
        return super().recovery()

    def attempt(self) -> None:
        device = None
        if self.input_backend == "portal":
            super().attempt()
            if self.link is None:
                return
            portal = self.link.portal
            try:
                portal.display = self.workspace.monitor(portal.display, position_known=portal.position_known)
                self.workspace.bind((self.link.display,))
            except ValueError:
                # Do not keep restoring an obsolete layout after a monitor change.
                self.tokens.clear()
                raise
        else:
            self.denial = None
            try:
                self.link = open_screens(self.bus_factory(), self.tokens, self.child_command, self.workspace)
            except PortalDenied as denied:
                self.denial = str(denied)
                return
            try:
                pointer = self.resources.enter_context(open_device(pointer=True))
                keyboard = self.resources.enter_context(open_device(pointer=False))
            except OSError as error:
                raise PermissionMissing(
                    [Permission.REMOTE_CONTROL], f"Cannot open /dev/uinput: {error}. Use the portal backend."
                ) from error
            device = UInput(self.workspace, pointer, keyboard)
        self.transport = KdeInput(self.workspace, self.link, device)

    def desktop(self) -> Desktop:
        self.require_link("input")
        desktop = KdeWaylandDesktop(self.transport, clipboard_typing=self.clipboard_typing)
        self.resources.callback(desktop.release_all)
        return with_feedback(desktop)

    def capture(self) -> FrameSource:
        if isinstance(self.link, Screens):
            return self.link.capture()
        return super().capture()

    def watch_mouse(self, callback: UserMouseHandler, on_failure: WatchFailureHandler) -> MouseWatch:
        self.require_link("mouse watching")
        self.watch = WaylandWatch(self.transport, callback, on_failure)
        self.watch.start()
        return self.watch
