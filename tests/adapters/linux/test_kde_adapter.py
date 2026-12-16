import importlib
import sys
import threading
from contextlib import nullcontext
from copy import deepcopy
from unittest.mock import Mock

import pytest

from dexter_client.adapter import Adapter
from dexter_client.permissions import ensure_permissions
from tests.adapters.linux.wayland_fakes import FakeBus, child_command
from vla_client.screen import ScreenPoint
from vla_protocol import Rect

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the KWin adapter runs on Linux")
LEFT = Rect(-800, 0, 800, 600)
RIGHT = Rect(0, 0, 1280, 800)
SCREEN_CAST = "org.freedesktop.portal.ScreenCast"


def stream(node, display):
    return node, {"position": (display.x, display.y), "size": (display.w, display.h)}


class KWin:
    def __init__(self):
        self.cursor = ScreenPoint(100, 100)
        self.outputs = [dict(name="DP", scale=1, **LEFT.to_map()), dict(name="HDMI", scale=1.5, **RIGHT.to_map())]
        self.windows = [
            dict(
                uuid="{first}",
                cls="Editor",
                title="Left",
                active=False,
                visible=True,
                minimized=False,
                client=Rect(-750, 30, 600, 400).to_map(),
                frame=Rect(-750, 0, 600, 430).to_map(),
            ),
            dict(
                uuid="{top}",
                cls="Editor",
                title="Заметки",
                active=True,
                visible=True,
                minimized=False,
                client=Rect(50, 30, 600, 400).to_map(),
                frame=Rect(50, 0, 600, 430).to_map(),
            ),
        ]
        self.calls = []

    def call(self, operation, **args):
        self.calls.append((operation, args))
        if operation == "outputs":
            return {"outputs": self.outputs}
        if operation == "windows":
            return {"windows": deepcopy(self.windows)}
        if operation == "cursor":
            return {"x": self.cursor.x, "y": self.cursor.y}
        window = next(w for w in self.windows if w["uuid"] == args["uuid"])
        return self.window_op(operation, window, args)

    def window_op(self, operation, window, args):
        if operation == "check":
            if not window["active"]:
                raise ValueError("lost focus")
            if args["rect"] != window["client"]:
                raise ValueError("geometry changed")
        if operation == "focus":
            for w in self.windows:
                w["active"] = w is window
            window["client"]["y"] += 5
        if operation == "minimize":
            window["minimized"] = args["value"]
        if operation == "move":
            window["frame"] = args["rect"]
        return {}


@pytest.fixture
def kde(monkeypatch):
    module = importlib.import_module("dexter_adapter_linux.kde")
    bridge = KWin()
    monkeypatch.setattr(module, "open_kwin", lambda: nullcontext(bridge))
    return module, bridge


def wayland(module, bus, **kwargs):
    return module.KdeWaylandAdapter(bus_factory=lambda: bus, child_command=child_command(), **kwargs)


def test_portal_limits_the_session_to_one_shared_display_and_uses_client_geometry(kde):
    module, bridge = kde
    bus = FakeBus(streams=[stream(7, LEFT)], properties={(SCREEN_CAST, "AvailableCursorModes"): 1})
    adapter = wayland(module, bus)
    assert isinstance(adapter, Adapter)
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        desktop = adapter.desktop()
        assert bus.requests("SelectSources")[0][-1]["cursor_mode"] == ("u", 1)
        assert desktop.display_rects() == (LEFT,)
        assert [o["available"] for o in adapter.output_details()] == [True, False]
        assert [w.title for w in desktop.list_windows()] == ["Left"]
        assert adapter.resolve_window("class:edit")["uuid"] == "{top}"
        assert adapter.resolve_window("зАмЕТ")["uuid"] == "{top}"
        with pytest.raises(ValueError, match="outside"):
            adapter.focus_window("{top}")
        assert not any(name == "focus" for name, _ in bridge.calls)
        selected = adapter.focus_window("Left")
        assert selected["client"]["y"] == 35
        assert desktop.resolve_window(selected["id"]) == selected
        assert desktop.list_windows()[0].rect == Rect(-750, 35, 600, 400)
        desktop.move(ScreenPoint(-700, 100), threading.Event())
        assert bus.notifications()[0][-1][-3:] == (7, 100.0, 100.0)
        with pytest.raises(ValueError, match="outside"):
            desktop.move(ScreenPoint(50, 100), threading.Event())
        assert len(bus.notifications()) == 1
        bridge.windows[0]["client"]["y"] += 1
        with pytest.raises(ValueError, match="geometry"):
            desktop.check_window()
        adapter.select_window(None)
        desktop.check_window()
    assert bus.bus_closed
    with pytest.raises(RuntimeError, match="permissions"):
        adapter.window_details()


def test_a_chord_releases_held_keys_but_never_presses_the_next_key_after_focus_loss(kde, monkeypatch):
    module, bridge = kde
    bus = FakeBus()
    adapter = wayland(module, bus)
    real_call = bus.call

    def send(path, interface, member, signature, body):
        if member == "NotifyKeyboardKeysym":
            bridge.windows[1]["active"] = False
        return real_call(path, interface, member, signature, body)

    monkeypatch.setattr(bus, "call", send)
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        adapter.select_window("{top}")
        with pytest.raises(ValueError, match="lost focus"):
            adapter.desktop().press_keys(["ctrl", "v"], threading.Event())
    assert [entry[-1][-2:] for entry in bus.notifications()] == [(0xFFE3, 1), (0xFFE3, 0)]


def test_kde_x11_keeps_ids_stable_and_uses_a_virtual_desktop(kde):
    module, bridge = kde
    adapter = module.KdeX11Adapter()
    assert isinstance(adapter, Adapter)
    with adapter.permissions():
        assert adapter.display_rects() == (Rect(-800, 0, 2080, 800), LEFT, RIGHT)
        selected = adapter.focus_window("class:Editor")
        bridge.windows.reverse()
        assert adapter.resolve_window(selected["id"]) == selected
        rect = Rect(-600, 10, 530, 320)
        assert adapter.move_window("{first}", rect)["frame"] == rect.to_map()
        assert adapter.minimize_window("{first}")["minimized"]
        assert not adapter.minimize_window("{first}", restore=True)["minimized"]


def test_x11_terminal_rejects_control_characters_before_typing(kde):
    module, _ = kde
    desktop = Mock()
    with pytest.raises(ValueError, match="single-line"):
        module.KdeX11Desktop.paste_terminal(desktop, "abc\ndef", threading.Event())
    desktop.type_text.assert_not_called()


def test_ambiguous_or_mismatched_monitors_never_open_input(kde):
    module, _ = kde
    bus = FakeBus(streams=[stream(7, Rect(20, 0, 1280, 800))])
    adapter = wayland(module, bus)
    with pytest.raises(ValueError, match="do not match"), adapter.permissions() as permissions:
        ensure_permissions(permissions)
    assert bus.bus_closed
    assert bus.names().count("Close") == 1


def test_kde_resolves_missing_position_only_with_a_unique_monitor_size(kde):
    module, bridge = kde
    bus = FakeBus(streams=[(7, {"size": (LEFT.w, LEFT.h)})])
    adapter = wayland(module, bus)
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        desktop = adapter.desktop()
        assert desktop.display_rects() == (LEFT,)
        with pytest.raises(ValueError, match="active window is outside"):
            desktop.press_keys(["a"], threading.Event())
        assert not bus.notifications()
    bridge.outputs[1].update(w=LEFT.w, h=LEFT.h)
    ambiguous = FakeBus(streams=[(7, {"size": (LEFT.w, LEFT.h)})])
    with pytest.raises(ValueError, match="no unique match"), wayland(module, ambiguous).permissions() as permissions:
        ensure_permissions(permissions)
    assert ambiguous.bus_closed


def test_x11_checks_the_client_input_shape_and_cross_checks_its_xid_with_kwin(kde, monkeypatch):
    module, bridge = kde
    root, frame, client = Mock(id=100), Mock(id=200), Mock(id=300)
    root.get_full_property.return_value.value = [client.id]
    root.translate_coords.return_value.child = frame
    frame.translate_coords.return_value.child = client
    desktop = module.KdeX11Desktop.__new__(module.KdeX11Desktop)
    desktop.lock = threading.RLock()
    desktop.root = root
    desktop.active_atom = 99
    desktop.pressed_buttons = set()
    desktop.position = lambda: ScreenPoint(100, 100)
    real_send = Mock()
    monkeypatch.setattr(module.X11Desktop, "send", real_send)
    adapter = module.KdeX11Adapter()
    with adapter.permissions():
        desktop._workspace = adapter.workspace
        adapter.select_window("{top}")
        desktop.send(module.X.ButtonPress, 1)
        assert bridge.calls[-1][1]["xid"] == client.id
        assert real_send.call_count == 1
        # A non-transparent occluder is a different branch of the X11 tree.
        frame.translate_coords.return_value.child = 0
        with pytest.raises(ValueError, match="covered"):
            desktop.send(module.X.ButtonPress, 1)
        assert real_send.call_count == 1
        desktop.send(module.X.ButtonRelease, 1)
        assert real_send.call_count == 2
