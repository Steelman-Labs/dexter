"""KWin bridge client: talks to kwin_script/dshcu_bridge.js over D-Bus.

The compositor runs a JS script that long-polls NextCommand(); we answer with one command,
the script executes it inside KWin and pushes the result back through Report().  That keeps
every window operation inside the compositor, which is the only unprivileged API for moving
and activating windows on Wayland.
"""
from __future__ import annotations

import json
import threading
import time
import uuid as uuidlib
from pathlib import Path

import gi

gi.require_version("Gio", "2.0")
gi.require_version("GLib", "2.0")
from gi.repository import Gio, GLib

SERVICE = "org.dshcu.Bridge"
PATH = "/org/dshcu/Bridge"
IFACE = "org.dshcu.Bridge"

INTROSPECTION = """
<node>
  <interface name="org.dshcu.Bridge">
    <method name="NextCommand">
      <!-- The KWin script always passes one string argument, so accept and ignore it. -->
      <arg type="s" name="client" direction="in"/>
      <arg type="s" name="reply" direction="out"/>
    </method>
    <method name="Report">
      <arg type="s" name="payload" direction="in"/>
    </method>
  </interface>
</node>
"""

SCRIPT = Path(__file__).resolve().parent / "kwin_script" / "dshcu_bridge.js"


class BridgeError(RuntimeError):
    pass


class KwinBridge:
    """Queue of one-shot commands answered by the KWin script."""

    def __init__(self, script: Path = SCRIPT, bus: Gio.DBusConnection | None = None) -> None:
        self.script = script
        self.bus = bus or Gio.bus_get_sync(Gio.BusType.SESSION, None)
        self._lock = threading.Lock()
        self._pending: list[dict] = []
        self._waiter: Gio.DBusMethodInvocation | None = None
        self._waiter_timer: int | None = None
        self._results: dict[str, dict] = {}
        self._events: dict[str, threading.Event] = {}
        self._loop = GLib.MainLoop()
        self._thread = threading.Thread(target=self._loop.run, name="dshcu-bridge", daemon=True)
        self._thread.start()
        self._register()
        self._watch_kwin()
        self._script_id: int | None = None

    # -- lifecycle ----------------------------------------------------------
    def _register(self) -> None:
        node = Gio.DBusNodeInfo.new_for_xml(INTROSPECTION)
        self.bus.register_object(PATH, node.interfaces[0], self._on_method, None, None)
        # The KWin script addresses us by well-known name, so take it (or replace a stale owner).
        # A crashed or SIGKILLed predecessor can hold the name for a moment, so retry.
        deadline = time.monotonic() + 15.0
        while True:
            reply = self.bus.call_sync(
                "org.freedesktop.DBus", "/org/freedesktop/DBus", "org.freedesktop.DBus",
                "RequestName", GLib.Variant("(su)", (SERVICE, 0x4)),  # REPLACE_EXISTING
                None, Gio.DBusCallFlags.NONE, 5_000, None,
            ).unpack()[0]
            if reply in (1, 4):  # PRIMARY_OWNER, ALREADY_OWNER
                return
            if time.monotonic() > deadline:
                raise BridgeError(f"cannot own {SERVICE}: D-Bus reply {reply}")
            time.sleep(0.5)

    def _watch_kwin(self) -> None:
        self.bus.signal_subscribe(
            "org.freedesktop.DBus", "org.freedesktop.DBus", "NameOwnerChanged",
            "/org/freedesktop/DBus", None, Gio.DBusSignalFlags.NONE, self._on_name_owner, None,
        )

    def _on_name_owner(self, _conn, _sender, _path, _iface, _signal, params, _data) -> None:
        name, _old, new = params.unpack()
        if name == "org.kde.KWin" and new:
            # The compositor restarted: our script instance is gone, load a fresh one.
            self._script_id = None
            try:
                self.load()
            except Exception:
                pass

    @property
    def alive(self) -> bool:
        return self._loop is not None and self._loop.is_running() and self._script_id is not None

    def close(self) -> None:
        try:
            self.bus.unregister_object(PATH)
        except Exception:
            pass
        self._loop.quit()

    # -- script management --------------------------------------------------
    def load(self) -> int:
        kwin = Gio.DBusProxy.new_sync(
            self.bus, Gio.DBusProxyFlags.NONE, None,
            "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", None,
        )
        reply = kwin.call_sync("loadScript", GLib.Variant("(s)", (str(self.script),)),
                               Gio.DBusCallFlags.NONE, 5_000, None).unpack()[0]
        kwin.call_sync("start", None, Gio.DBusCallFlags.NONE, 5_000, None)
        self._script_id = int(reply)
        return self._script_id

    def unload(self) -> None:
        if self._script_id is None:
            return
        kwin = Gio.DBusProxy.new_sync(
            self.bus, Gio.DBusProxyFlags.NONE, None,
            "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", None,
        )
        try:
            kwin.call_sync("unloadScript", GLib.Variant("(s)", (str(self.script),)),
                           Gio.DBusCallFlags.NONE, 5_000, None)
        except GLib.Error:
            pass
        self._script_id = None

    # -- D-Bus side ---------------------------------------------------------
    def _on_method(self, _conn, _sender, _path, _iface, method, params, invocation) -> None:
        if method == "NextCommand":
            self._on_next_command(invocation)
        elif method == "Report":
            self._on_report(params.unpack()[0], invocation)
            invocation.return_value(None)

    def _on_report(self, payload: str, _invocation) -> None:
        try:
            data = json.loads(payload)
        except ValueError:
            return
        cid = data.get("id")
        with self._lock:
            event = self._events.pop(cid, None)
            if event is not None:
                self._results[cid] = data
                event.set()

    def _on_next_command(self, invocation) -> None:
        with self._lock:
            command = self._pending.pop(0) if self._pending else None
            if command is None:
                if self._waiter is not None:
                    # A previous long-poll timed out; answer the newest caller.
                    try:
                        self._waiter.return_value(GLib.Variant("(s)", ("",)))
                    except Exception:
                        pass
                self._waiter = invocation
                self._waiter_timer = GLib.timeout_add_seconds(20, self._waiter_expired)
                return
        invocation.return_value(GLib.Variant("(s)", (json.dumps(command),)))

    def _waiter_expired(self) -> bool:
        with self._lock:
            waiter = self._waiter
            self._waiter = None
            self._waiter_timer = None
        if waiter is not None:
            try:
                waiter.return_value(GLib.Variant("(s)", ("",)))
            except Exception:
                pass
        return False

    # -- public API ---------------------------------------------------------
    def call(self, op: str, timeout_s: float = 5.0, **args) -> dict:
        cid = uuidlib.uuid4().hex
        command = {"id": cid, "op": op, "args": args}
        event = threading.Event()
        with self._lock:
            self._events[cid] = event
            waiter = self._waiter
            if waiter is not None:
                self._waiter = None
                if self._waiter_timer is not None:
                    GLib.source_remove(self._waiter_timer)
                    self._waiter_timer = None
            else:
                self._pending.append(command)
        if waiter is not None:
            waiter.return_value(GLib.Variant("(s)", (json.dumps(command),)))
        if not event.wait(timeout_s):
            with self._lock:
                self._events.pop(cid, None)
                self._pending = [c for c in self._pending if c["id"] != cid]
            raise BridgeError(f"no answer from the KWin bridge for {op!r} in {timeout_s}s")
        with self._lock:
            return self._results.pop(cid)

    def ping(self, timeout_s: float = 5.0) -> bool:
        try:
            return bool(self.call("ping", timeout_s).get("pong"))
        except BridgeError:
            return False

    def windows(self, timeout_s: float = 5.0) -> dict:
        return self.call("list", timeout_s)

    def outputs(self, timeout_s: float = 5.0) -> dict:
        return self.call("outputs", timeout_s)

    def activate(self, uuid: str) -> dict:
        return self.call("activate", uuid=uuid)

    def deactivate(self) -> dict:
        return self.call("deactivate")

    def keep_above(self, uuid: str, value: bool = True) -> dict:
        return self.call("keepAbove", uuid=uuid, value=value)

    def minimize(self, uuid: str) -> dict:
        return self.call("minimize", uuid=uuid)

    def unminimize(self, uuid: str) -> dict:
        return self.call("unminimize", uuid=uuid)

    def move(self, uuid: str, x: int, y: int) -> dict:
        return self.call("move", uuid=uuid, x=x, y=y)

    def resize(self, uuid: str, w: int, h: int) -> dict:
        return self.call("resize", uuid=uuid, w=w, h=h)

    def geometry(self, uuid: str, x: int, y: int, w: int, h: int) -> dict:
        return self.call("geometry", uuid=uuid, x=x, y=y, w=w, h=h)

    def wait_ready(self, timeout_s: float = 10.0) -> bool:
        deadline = time.monotonic() + timeout_s
        while time.monotonic() < deadline:
            if self.ping(1.0):
                return True
            time.sleep(0.2)
        return False

_SHARED: KwinBridge | None = None


def shared() -> KwinBridge:
    """One bridge per process.

    A second export of org.dshcu.Bridge on the same connection is refused by GLib even
    after unregister_object, because the unregistration is asynchronous; a process-wide
    instance sidesteps that and also saves reloading the KWin script per call.
    """
    global _SHARED
    if _SHARED is None or not getattr(_SHARED, "alive", False):
        _SHARED = KwinBridge()
        _SHARED.load()
        _SHARED.wait_ready(8)
    return _SHARED
