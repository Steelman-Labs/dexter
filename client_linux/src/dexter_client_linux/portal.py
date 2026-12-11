"""xdg-desktop-portal client for KDE: app identity, ScreenCast and RemoteDesktop sessions.

Everything runs on Gio's D-Bus connection: the portal ties a session's lifetime to the
D-Bus connection that created it, so the daemon must own exactly one connection and keep
it open for the whole session.
"""
from __future__ import annotations

import secrets
import time
import os
import urllib.parse
from dataclasses import dataclass, field

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

PORTAL_BUS_NAME = "org.freedesktop.portal.Desktop"
PORTAL_OBJECT = "/org/freedesktop/portal/desktop"

REGISTRY_IFACE = "org.freedesktop.host.portal.Registry"
SCREENCAST_IFACE = "org.freedesktop.portal.ScreenCast"
REMOTE_DESKTOP_IFACE = "org.freedesktop.portal.RemoteDesktop"
REQUEST_IFACE = "org.freedesktop.portal.Request"
SESSION_IFACE = "org.freedesktop.portal.Session"
SCREENSHOT_IFACE = "org.freedesktop.portal.Screenshot"

SOURCE_MONITOR = 1
SOURCE_WINDOW = 2
SOURCE_VIRTUAL = 4
DEVICE_KEYBOARD = 1
DEVICE_POINTER = 2
DEVICE_TOUCHSCREEN = 4
CURSOR_HIDDEN = 1
CURSOR_EMBEDDED = 2
CURSOR_METADATA = 4


class PortalError(RuntimeError):
    pass


_INFLIGHT = 0


def in_flight() -> int:
    """How many portal requests are waiting for a Response right now."""
    return _INFLIGHT


def _token() -> str:
    return "dshcu_" + secrets.token_hex(8)


def _private_connection() -> "Gio.DBusConnection":
    """A second connection to the session bus, not tied to our registered app id."""
    address = os.environ.get("DBUS_SESSION_BUS_ADDRESS")
    if not address:
        return Gio.bus_get_sync(Gio.BusType.SESSION, None)
    flags = (Gio.DBusConnectionFlags.AUTHENTICATION_CLIENT
             | Gio.DBusConnectionFlags.MESSAGE_BUS_CONNECTION)
    return Gio.DBusConnection.new_for_address_sync(address, flags, None, None)


@dataclass
class Stream:
    node_id: int
    size: tuple[int, int] | None
    source_type: int
    mapping_id: int | None = None
    position: tuple[int, int] | None = None
    properties: dict = field(default_factory=dict)


@dataclass
class CaptureResult:
    streams: list[Stream]
    restore_token: str | None
    pw_fd: int | None = None
    session: str | None = None


class Portal:
    def __init__(self, app_id: str | None = None,
                 connection: "Gio.DBusConnection | None" = None) -> None:
        # Registry.Register binds a *connection* to an application id, and KDE refuses
        # screenshots from an app id it has no permission row for.  Screenshots therefore
        # run on a private connection that is never registered.
        self.bus = connection or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self.unique = self.bus.get_unique_name()[1:].replace(".", "_")
        self.app_id = app_id
        self._proxies: dict[str, Gio.DBusProxy] = {}
        self._shots: Portal | None = None

    # -- plumbing -----------------------------------------------------------
    def proxy(self, interface: str) -> Gio.DBusProxy:
        proxy = self._proxies.get(interface)
        if proxy is None:
            proxy = Gio.DBusProxy.new_sync(
                self.bus,
                Gio.DBusProxyFlags.DO_NOT_AUTO_START,
                None,
                PORTAL_BUS_NAME,
                PORTAL_OBJECT,
                interface,
                None,
            )
            self._proxies[interface] = proxy
        return proxy

    def version(self, interface: str) -> int:
        return int(self.proxy(interface).get_cached_property("version").unpack())

    def _call(self, interface: str, method: str, params: GLib.Variant | None,
              want_fd: bool = False, timeout_ms: int = 120_000):
        flags = Gio.DBusCallFlags.NONE
        if want_fd:
            reply, fd_list = self.proxy(interface).call_with_unix_fd_list_sync(
                method, params, flags, timeout_ms, None, None
            )
            return reply, fd_list
        reply = self.proxy(interface).call_sync(method, params, flags, timeout_ms, None)
        return reply, None

    # -- identity -----------------------------------------------------------
    def register_identity(self, app_id: str) -> str:
        """Bind subsequent portal calls to app_id.

        Without this the portal sees our unique bus name as the app id, so window restore
        tokens are useless: they are keyed by app id and would not survive a restart.
        """
        if self.app_id == app_id:
            return app_id
        iface = self.proxy(REGISTRY_IFACE)
        try:
            iface.call_sync(
                "Register",
                GLib.Variant("(sa{sv})", (app_id, {})),
                Gio.DBusCallFlags.NONE,
                10_000,
                None,
            )
        except GLib.Error as error:
            # the shared session bus connection can only be registered once
            if "already associated" not in error.message:
                raise PortalError(f"Register({app_id}) failed: {error.message}") from error
        self.app_id = app_id
        return app_id

    # -- requests -----------------------------------------------------------
    @staticmethod
    def _tick(loop: GLib.MainLoop, deadline: float) -> bool:
        if time.monotonic() > deadline:
            loop.quit()
            return False
        return True

    def _request(self, interface: str, method: str, params: GLib.Variant,
                 handle_token: str, timeout_s: float = 60.0,
                 cancel_hint: str | None = None) -> dict:
        """Call a portal method that answers through a Request object and wait for Response.

        The subscription is installed before the call: the portal may emit Response faster
        than we get around to subscribing and a missed signal would hang until timeout.
        """
        expected = f"{PORTAL_OBJECT}/request/{self.unique}/{handle_token}"
        global _INFLIGHT
        _INFLIGHT += 1
        loop = GLib.MainLoop()
        outcome: dict = {}
        armed = {"path": expected}

        def on_signal(_conn, _sender, path, _iface, _signal, params_, _data):
            if path != armed["path"]:
                return
            code, results = params_.unpack()
            outcome["code"] = code
            outcome["results"] = results
            loop.quit()

        sub = self.bus.signal_subscribe(
            PORTAL_BUS_NAME, REQUEST_IFACE, "Response", expected, None,
            Gio.DBusSignalFlags.NONE, on_signal, None,
        )
        try:
            reply, _ = self._call(interface, method, params)
            actual = reply.unpack()[0]
            if actual != expected:
                self.bus.signal_unsubscribe(sub)
                armed["path"] = actual
                sub = self.bus.signal_subscribe(
                    PORTAL_BUS_NAME, REQUEST_IFACE, "Response", actual, None,
                    Gio.DBusSignalFlags.NONE, on_signal, None,
                )
            deadline = time.monotonic() + timeout_s
            GLib.timeout_add(50, self._tick, loop, deadline)
            loop.run()
        finally:
            self.bus.signal_unsubscribe(sub)
            _INFLIGHT -= 1
        if not outcome:
            hint = f" ({cancel_hint})" if cancel_hint else ""
            raise PortalError(f"no response for {armed['path']} within {timeout_s}s{hint}")
        if outcome["code"] != 0:
            raise PortalError(f"{method} failed: response code {outcome['code']}")
        return outcome["results"]

    def _session_request(self, interface: str, method: str, session: str,
                         options: dict, timeout_s: float = 60.0,
                         parent_window: str | None = None) -> dict:
        handle_token = options["handle_token"]
        if isinstance(handle_token, GLib.Variant):
            handle_token = handle_token.unpack()
        if parent_window is None:
            params = GLib.Variant("(oa{sv})", (session, options))
        else:
            params = GLib.Variant("(osa{sv})", (session, parent_window, options))
        return self._request(interface, method, params, handle_token, timeout_s)

    def create_session(self, interface: str) -> str:
        """CreateSession answers with a Request; the session handle is in its Response."""
        handle_token = _token()
        options = {
            "session_handle_token": GLib.Variant("s", _token()),
            "handle_token": GLib.Variant("s", handle_token),
        }
        results = self._request(interface, "CreateSession",
                                GLib.Variant("(a{sv})", (options,)), handle_token, 30.0)
        handle = results.get("session_handle")
        if not handle:
            raise PortalError("CreateSession returned no session_handle")
        return handle

    # -- ScreenCast ---------------------------------------------------------
    def open_screencast(self, sources: int, *, multiple: bool = False,
                        cursor_mode: int = CURSOR_EMBEDDED, restore_token: str | None = None,
                        persist: bool = True, timeout_s: float = 120.0) -> CaptureResult:
        iface = SCREENCAST_IFACE
        session = self.create_session(iface)
        options: dict = {
            "handle_token": GLib.Variant("s", _token()),
            "types": GLib.Variant("u", sources),
            "multiple": GLib.Variant("b", multiple),
            "cursor_mode": GLib.Variant("u", cursor_mode),
        }
        if persist:
            options["persist_mode"] = GLib.Variant("u", 2)
        if restore_token:
            options["restore_token"] = GLib.Variant("s", restore_token)
        self._session_request(iface, "SelectSources", session, options, timeout_s)
        start = self._session_request(iface, "Start", session,
                                      {"handle_token": GLib.Variant("s", _token())},
                                      timeout_s, parent_window="")
        streams = []
        for raw in start.get("streams", []):
            node_id, props = raw
            size = None
            if "size" in props:
                size = tuple(props["size"])
            streams.append(Stream(
                node_id=int(node_id),
                size=size,
                source_type=int(props.get("source_type", 0)),
                mapping_id=props.get("mapping_id"),
                position=tuple(props["position"]) if "position" in props else None,
                properties=props,
            ))
        fd = self.open_pipewire_remote(session)
        return CaptureResult(streams=streams,
                             restore_token=start.get("restore_token"), pw_fd=fd,
                             session=session)

    def close_session(self, session: str) -> None:
        try:
            self.bus.call_sync(
                PORTAL_BUS_NAME, session, SESSION_IFACE, "Close",
                GLib.Variant("()", ()), None, Gio.DBusCallFlags.NONE, 2000, None,
            )
        except GLib.Error:
            pass

    def open_pipewire_remote(self, session: str) -> int:
        reply, fd_list = self._call(SCREENCAST_IFACE, "OpenPipeWireRemote",
                                    GLib.Variant("(oa{sv})", (session, {})), want_fd=True)
        index = reply.unpack()[0]
        return fd_list.get(index)

    # -- Screenshot ---------------------------------------------------------
    def screenshot(self, *, interactive: bool = False, timeout_s: float = 30.0) -> bytes:
        """One still of the whole desktop, as PNG bytes.  No session, no consent dialog."""
        shots = self._shots
        if shots is None:
            shots = Portal(connection=_private_connection())
            self._shots = shots
        return shots._screenshot(interactive=interactive, timeout_s=timeout_s)

    def _screenshot(self, *, interactive: bool, timeout_s: float) -> bytes:
        handle_token = _token()
        options = {
            "handle_token": GLib.Variant("s", handle_token),
            "interactive": GLib.Variant("b", interactive),
            "modal": GLib.Variant("b", True),
        }
        results = self._request(SCREENSHOT_IFACE, "Screenshot",
                                GLib.Variant("(sa{sv})", ("", options)),
                                handle_token, timeout_s,
                                cancel_hint="a screenshot dialog may be waiting")
        uri = results.get("uri")
        if not uri:
            raise PortalError("Screenshot returned no uri")
        path = urllib.parse.urlparse(uri).path
        try:
            with open(path, "rb") as handle:
                return handle.read()
        finally:
            try:
                os.unlink(path)
            except OSError:
                pass

    # -- RemoteDesktop ------------------------------------------------------
    def open_remote_desktop(self, devices: int = DEVICE_KEYBOARD | DEVICE_POINTER, *,
                            clipboard: bool = True, persist: bool = True,
                            restore_token: str | None = None,
                            timeout_s: float = 120.0) -> str:
        iface = REMOTE_DESKTOP_IFACE
        session = self.create_session(iface)
        options: dict = {
            "handle_token": GLib.Variant("s", _token()),
            "types": GLib.Variant("u", devices),
            "clipboard_enabled": GLib.Variant("b", clipboard),
        }
        if persist:
            options["persist_mode"] = GLib.Variant("u", 2)
        if restore_token:
            options["restore_token"] = GLib.Variant("s", restore_token)
        self._session_request(iface, "SelectDevices", session, options, timeout_s)
        self._session_request(iface, "Start", session,
                              {"handle_token": GLib.Variant("s", _token())},
                              timeout_s, parent_window="")
        return session

    def connect_to_eis(self, session: str) -> int:
        reply, fd_list = self._call(REMOTE_DESKTOP_IFACE, "ConnectToEIS",
                                    GLib.Variant("(oa{sv})", (session, {})), want_fd=True)
        index = reply.unpack()[0]
        return fd_list.get(index)
