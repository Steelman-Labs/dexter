import os
import threading
from collections.abc import Callable
from typing import Protocol

from dexter_adapter_linux.wayland.tokens import RestoreTokenStore
from vla_protocol import Rect

PORTAL_PATH = "/org/freedesktop/portal/desktop"
REMOTE_DESKTOP = "org.freedesktop.portal.RemoteDesktop"
SCREEN_CAST = "org.freedesktop.portal.ScreenCast"
SESSION_INTERFACE = "org.freedesktop.portal.Session"

DEVICE_KEYBOARD = 1
DEVICE_POINTER = 2
DEVICES = DEVICE_KEYBOARD | DEVICE_POINTER
SOURCE_MONITOR = 1
CURSOR_HIDDEN = 1
CURSOR_METADATA = 4
PERSIST_UNTIL_REVOKED = 2
PERSIST_VERSION = 2
RESPONSE_GRANTED = 0
RESPONSE_CANCELLED = 1

Options = dict[str, tuple[str, object]]
Leading = tuple[tuple[str, object], ...]


class Bus(Protocol):
    def property(self, interface: str, name: str) -> object: ...

    def request(self, interface: str, member: str, leading: Leading, options: Options) -> tuple[int, dict]: ...

    def call(self, path: str, interface: str, member: str, signature: str, body: tuple) -> tuple: ...

    def on_session_closed(self, handle: str, callback: Callable[[], None]) -> None: ...

    def close(self) -> None: ...


class PortalDenied(Exception):
    pass


class PortalUnsupported(RuntimeError):
    pass


class SessionClosed(RuntimeError):
    pass


class PortalSession:
    def __init__(self, bus: Bus, handle: str, node: int, display: Rect, pipewire_fd: int) -> None:
        self.bus = bus
        self.handle = handle
        self.node = node
        self.display = display
        self.position_known = True
        self.pipewire_fd = pipewire_fd
        self.guard = threading.Lock()
        self.closed = False
        self.revoked = threading.Event()

    def notify(self, member: str, signature: str, body: tuple) -> None:
        if self.closed:
            raise SessionClosed("the portal session is closed")
        self.bus.call(PORTAL_PATH, REMOTE_DESKTOP, member, "oa{sv}" + signature, (self.handle, {}, *body))

    def close(self) -> None:
        with self.guard:
            if self.closed:
                return
            self.closed = True
        try:
            self.bus.call(self.handle, SESSION_INTERFACE, "Close", "", ())
        finally:
            os.close(self.pipewire_fd)


def require_response(code: int, step: str) -> None:
    if code == RESPONSE_GRANTED:
        return
    if code == RESPONSE_CANCELLED:
        raise PortalDenied(f"the user cancelled the {step} request")
    raise PortalDenied(f"the portal ended the {step} request with code {code}")


def check_support(bus: Bus, *, cursor_mode: int = CURSOR_METADATA) -> int:
    cursor_modes = bus.property(SCREEN_CAST, "AvailableCursorModes")
    if not cursor_modes & cursor_mode:
        if cursor_mode == CURSOR_HIDDEN:
            raise PortalUnsupported("the desktop cannot share a monitor with the cursor hidden")
        raise PortalUnsupported("the desktop cannot report the cursor separately, so user movement cannot be detected")
    if not bus.property(SCREEN_CAST, "AvailableSourceTypes") & SOURCE_MONITOR:
        raise PortalUnsupported("the desktop cannot share a monitor")
    if bus.property(REMOTE_DESKTOP, "AvailableDeviceTypes") & DEVICES != DEVICES:
        raise PortalUnsupported("the desktop cannot grant both keyboard and pointer control")
    return bus.property(REMOTE_DESKTOP, "version")


def stream_of(results: dict) -> tuple[int, Rect]:
    streams = results.get("streams", [])
    if len(streams) != 1:
        raise PortalUnsupported(f"the portal shared {len(streams)} streams, but exactly one is required")
    node, properties = streams[0]
    if "size" not in properties:
        raise PortalUnsupported("the portal did not report the size of the shared display")
    width, height = properties["size"]
    x, y = properties.get("position", (0, 0))
    return node, Rect(x, y, width, height)


def negotiate(bus: Bus, handle: str, token: str | None, *, persists: bool, cursor_mode: int = CURSOR_METADATA) -> dict:
    device_options: Options = {"types": ("u", DEVICES)}
    if persists:
        device_options["persist_mode"] = ("u", PERSIST_UNTIL_REVOKED)
        if token is not None:
            device_options["restore_token"] = ("s", token)
    code, _ = bus.request(REMOTE_DESKTOP, "SelectDevices", (("o", handle),), device_options)
    require_response(code, "device")
    source_options: Options = {
        "types": ("u", SOURCE_MONITOR),
        "multiple": ("b", False),
        "cursor_mode": ("u", cursor_mode),
    }
    code, _ = bus.request(SCREEN_CAST, "SelectSources", (("o", handle),), source_options)
    require_response(code, "source")
    code, results = bus.request(REMOTE_DESKTOP, "Start", (("o", handle), ("s", "")), {})
    require_response(code, "start")
    if results.get("devices", 0) & DEVICES != DEVICES:
        raise PortalDenied("the user did not grant both keyboard and pointer control")
    return results


def open_portal(bus: Bus, tokens: RestoreTokenStore, *, cursor_mode: int = CURSOR_METADATA) -> PortalSession:
    version = check_support(bus, cursor_mode=cursor_mode)
    token = tokens.load()
    persists = version >= PERSIST_VERSION
    handle: str | None = None
    session: PortalSession | None = None
    revoked = threading.Event()

    def revoke() -> None:
        if session is not None and session.closed:
            return
        revoked.set()
        tokens.clear()

    try:
        code, results = bus.request(REMOTE_DESKTOP, "CreateSession", (), {"session_handle_token": ("s", "dexter")})
        require_response(code, "session")
        handle = results["session_handle"]
        bus.on_session_closed(handle, revoke)
        results = negotiate(bus, handle, token if persists else None, persists=persists, cursor_mode=cursor_mode)
        node, display = stream_of(results)
        (fd,) = bus.call(PORTAL_PATH, SCREEN_CAST, "OpenPipeWireRemote", "oa{sv}", (handle, {}))
        session = PortalSession(bus, handle, node, display, fd)
        session.position_known = "position" in results["streams"][0][1]
        session.revoked = revoked
        new_token = results.get("restore_token")
        if persists and new_token:
            tokens.replace(new_token)
        return session
    except BaseException as error:
        if token is not None and isinstance(error, PortalDenied):
            tokens.clear()
        if session is not None:
            session.close()
        elif handle is not None:
            bus.call(handle, SESSION_INTERFACE, "Close", "", ())
        raise
