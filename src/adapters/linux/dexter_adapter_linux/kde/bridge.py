"""One private, session-scoped KWin script. KWin initiates each D-Bus call."""

import json
import os
import queue
import tempfile
import threading
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

from jeepney import DBusAddress, MatchRule, new_method_call, new_method_return
from jeepney.bus_messages import message_bus
from jeepney.io.threading import DBusRouter, open_dbus_router
from jeepney.wrappers import DBusErrorResponse, unwrap_msg

WAIT_S = 2.0
HEARTBEAT_S = 15.0  # Below Qt's default asynchronous D-Bus timeout.
SCRIPT = Path(__file__).with_name("bridge.js")


class KWin:
    def __init__(self, router: DBusRouter, requests: queue.Queue) -> None:
        self.router = router
        self.requests = requests
        self.lock = threading.Lock()
        self.stopped = threading.Event()
        self.pending = self.receive()

    def us_shortcuts(self) -> bool:
        # A physical shortcut must match the user's primary keyboard.
        keyboard = DBusAddress("/Layouts", bus_name="org.kde.keyboard", interface="org.kde.KeyboardLayouts")
        try:
            request = new_method_call(keyboard, "getLayoutsList")
            (layouts,) = unwrap_msg(self.router.send_and_get_reply(request, timeout=WAIT_S))
        except (DBusErrorResponse, TimeoutError):
            return False
        return bool(layouts and layouts[0][:2] == ("us", ""))

    def receive(self):
        try:
            return self.requests.get(timeout=WAIT_S)
        except queue.Empty:
            self.stopped.set()
            raise RuntimeError("KWin script stopped responding. Open a new KDE session.") from None

    def call(self, operation: str) -> dict:
        # A reply to the pending poll carries a command. Its result arrives in the
        # next poll, which we keep pending until the next command or heartbeat.
        with self.lock:
            if self.stopped.is_set():
                raise RuntimeError("the KWin bridge is closed")
            self.router.send(new_method_return(self.pending, "s", (operation,)))
            self.pending = self.receive()
            result = json.loads(self.pending.body[0])
        if "error" in result:
            raise ValueError(f"KWin {operation}: {result['error']}")
        return result

    def heartbeat(self) -> None:
        while not self.stopped.wait(HEARTBEAT_S):
            try:
                self.call("ping")
            except (OSError, RuntimeError, ValueError):
                self.stopped.set()


@contextmanager
def open_kwin() -> Iterator[KWin]:
    with open_dbus_router() as router:
        try:
            (owner,) = unwrap_msg(router.send_and_get_reply(message_bus.GetNameOwner("org.kde.KWin"), timeout=WAIT_S))
        except DBusErrorResponse as error:
            raise RuntimeError("the KDE adapter requires KWin on this session bus") from error
        name = f"dexter_{uuid.uuid4().hex}"
        scripting = DBusAddress("/Scripting", bus_name=owner, interface="org.kde.kwin.Scripting")
        rule = MatchRule(type="method_call", sender=owner, path="/Dexter", interface="org.dexter.KWin", member="Poll")
        source = SCRIPT.read_text(encoding="utf-8").replace("__SERVICE__", json.dumps(router.unique_name))
        with (
            router.filter(rule) as requests,
            tempfile.NamedTemporaryFile(
                mode="w", encoding="utf-8", dir=os.environ.get("XDG_RUNTIME_DIR"), prefix=name, suffix=".js"
            ) as script,
        ):
            script.write(source)
            script.flush()
            load = new_method_call(scripting, "loadScript", "ss", (script.name, name))
            (number,) = unwrap_msg(router.send_and_get_reply(load, timeout=WAIT_S))
            if number < 0:
                raise RuntimeError("KWin refused to load the Dexter script")
            try:
                path = DBusAddress(f"/Scripting/Script{number}", bus_name=owner, interface="org.kde.kwin.Script")
                unwrap_msg(router.send_and_get_reply(new_method_call(path, "run"), timeout=WAIT_S))
                bridge = KWin(router, requests)
                thread = threading.Thread(target=bridge.heartbeat, name="kwin-heartbeat", daemon=True)
                thread.start()
                try:
                    yield bridge
                finally:
                    bridge.stopped.set()
                    thread.join()
            finally:
                unload = new_method_call(scripting, "unloadScript", "s", (name,))
                unwrap_msg(router.send_and_get_reply(unload, timeout=WAIT_S))
