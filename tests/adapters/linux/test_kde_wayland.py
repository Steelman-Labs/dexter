import importlib
import sys
import threading
from contextlib import nullcontext
from unittest.mock import Mock

import pytest

from dexter_client.permissions import ensure_permissions
from tests.adapters.linux.wayland_fakes import FakeBus, MemoryStore, child_command
from vla_client.screen import MouseCommand, ScreenPoint
from vla_protocol import Rect

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux adapters")
PRIMARY = Rect(1920, 0, 3440, 1440)
SECONDARY = Rect(0, 682, 1920, 1080)
DESKTOP = Rect(0, 0, 5360, 1762)


@pytest.fixture
def shared(monkeypatch):
    kde = importlib.import_module("dexter_adapter_linux.kde")
    data = {
        "outputs": {"outputs": [PRIMARY.to_map(), SECONDARY.to_map()]},
        "cursor": {"x": 2000, "y": 120},
        "windows": {"windows": []},
        "focus": {"rect": PRIMARY.to_map()},
    }
    bridge = Mock()
    bridge.us_shortcuts.return_value = True
    bridge.call.side_effect = data.__getitem__
    monkeypatch.setattr(kde, "open_kwin", lambda: nullcontext(bridge))

    def open_stream(props):
        bus = FakeBus(streams=[(7, props)])
        adapter = kde.KdeWaylandAdapter(MemoryStore(), bus_factory=lambda: bus, child_command=child_command())
        return adapter, bus, data

    return open_stream


def test_a_native_menu_can_receive_input_over_the_parent_window(shared):
    adapter, bus, data = shared({"size": (3440, 1440)})
    menu = dict(id=2, owner="app", title="Sort by", rect=Rect(2000, 100, 160, 200).to_map())
    parent = dict(id=1, owner="app", title="Playground", rect=PRIMARY.to_map())
    other = dict(id=3, owner="other", title="Elsewhere", rect=SECONDARY.to_map())
    data["windows"]["windows"] = [menu, parent, other]
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        desktop = adapter.desktop()
        assert bus.requests("SelectSources")[0][-1]["cursor_mode"] == ("u", 1)
        assert [w.id for w in desktop.list_windows()] == [2, 1]
        assert desktop.display_rects() == (PRIMARY,)
        assert desktop.position() == ScreenPoint(2000, 120)
        desktop.click(ScreenPoint(2010, 120), "left", 1, threading.Event())
        assert bus.notifications("NotifyPointerMotionAbsolute")[0][-1][-3:] == (7, 90.0, 120.0)
        assert [event[-1][-1] for event in bus.notifications("NotifyPointerButton")] == [1, 0]
        data["focus"]["rect"] = SECONDARY.to_map()
        with pytest.raises(ValueError, match="focused window"):
            desktop.press_keys(["enter"], threading.Event())
        assert not bus.notifications("NotifyKeyboardKeysym")
    assert bus.bus_closed


@pytest.mark.parametrize("props", [{"size": (5360, 1762)}, {"size": (5360, 1762), "position": (0, 0)}])
def test_one_stream_can_cover_offset_monitors_but_not_the_gaps(shared, props):
    adapter, bus, _ = shared(props)
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        desktop = adapter.desktop()
        assert desktop.display_rects() == (DESKTOP,)
        capture = adapter.capture()
        capture.start(DESKTOP)
        capture.stop()
        for point in (ScreenPoint(2010, 120), ScreenPoint(105, 784)):
            desktop.click(point, "left", 1, threading.Event())
        for point in (ScreenPoint(100, 100), ScreenPoint(2500, 1600)):
            with pytest.raises(ValueError, match="outside"):
                desktop.click(point, "left", 1, threading.Event())
        assert len(bus.notifications("NotifyPointerButton")) == 4


def test_equal_outputs_need_an_explicit_origin(shared):
    adapter, bus, data = shared({"size": (1280, 800)})
    data["outputs"]["outputs"] = [Rect(x, 0, 1280, 800).to_map() for x in (-1280, 0)]
    with pytest.raises(ValueError, match="No unique"), adapter.permissions() as permissions:
        ensure_permissions(permissions)
    assert bus.bus_closed
    assert not bus.notifications()
    assert adapter.tokens.load() is None

    adapter, bus, _ = shared({"size": (1280, 800), "position": (-1280, 0)})
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        adapter.desktop().move(ScreenPoint(-1200, 40), threading.Event())
        assert bus.notifications("NotifyPointerMotionAbsolute")[0][-1][-3:] == (7, 80.0, 40.0)


@pytest.mark.parametrize("ticks", [-2, -1, 1, 2])
def test_plasma_scroll_matches_the_protocol_notch(shared, ticks):
    adapter, bus, _ = shared({"size": (5360, 1762)})
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        adapter.desktop().apply(MouseCommand(ScreenPoint(2010, 120), False, False, ticks))
        assert bus.notifications("NotifyPointerAxisDiscrete")[0][-1][-2:] == (0, -10 * ticks)


@pytest.mark.parametrize("letter, code", [("a", 30), ("v", 47)])
def test_shortcuts_use_the_physical_letter_but_text_keeps_its_keysym(shared, letter, code):
    adapter, bus, _ = shared({"size": (5360, 1762)})
    with adapter.permissions() as permissions:
        ensure_permissions(permissions)
        desktop = adapter.desktop()
        desktop.press_keys(["ctrl", letter], threading.Event())
        desktop.type_text(letter, threading.Event())
        assert [(call[1], call[-1][-2:]) for call in bus.notifications()] == [
            ("NotifyKeyboardKeysym", (0xFFE3, 1)),
            ("NotifyKeyboardKeycode", (code, 1)),
            ("NotifyKeyboardKeycode", (code, 0)),
            ("NotifyKeyboardKeysym", (0xFFE3, 0)),
            ("NotifyKeyboardKeysym", (ord(letter), 1)),
            ("NotifyKeyboardKeysym", (ord(letter), 0)),
        ]


def test_non_us_primary_layout_keeps_shortcut_keysyms(shared):
    adapter, bus, _ = shared({"size": (5360, 1762)})
    with adapter.permissions() as permissions:
        adapter.kwin.us_shortcuts.return_value = False
        ensure_permissions(permissions)
        adapter.desktop().press_keys(["ctrl", "a"], threading.Event())
        assert not bus.notifications("NotifyKeyboardKeycode")
        assert [c[-1][-2] for c in bus.notifications()] == [0xFFE3, ord("a"), ord("a"), 0xFFE3]
