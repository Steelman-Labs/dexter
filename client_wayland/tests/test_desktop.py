import string
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from dexter_wayland import desktop
from vla_client.screen import ScreenPoint


class FakeDevice:
    def __init__(self, caps, **kwargs):
        self.caps = caps
        self.kwargs = kwargs
        self.events = []
        self.closed = False

    def write(self, event_type, code, value):
        self.events.append((event_type, code, value))

    def syn(self):
        self.events.append("syn")

    def close(self):
        self.closed = True


def fake_evdev(monkeypatch):
    values = {
        "EV_ABS": 3,
        "EV_REL": 2,
        "EV_KEY": 1,
        "ABS_X": 0,
        "ABS_Y": 1,
        "REL_WHEEL": 8,
        "BTN_LEFT": 272,
        "BTN_RIGHT": 273,
        "BTN_MIDDLE": 274,
    }
    key_names = {f"KEY_{char.upper()}" for char in string.ascii_lowercase}
    key_names.update(f"KEY_{digit}" for digit in string.digits)
    key_names.update(
        {
            "KEY_LEFTSHIFT",
            "KEY_LEFTCTRL",
            "KEY_LEFTALT",
            "KEY_LEFTMETA",
            "KEY_ENTER",
            "KEY_ESC",
            "KEY_TAB",
            "KEY_SPACE",
            "KEY_BACKSPACE",
            "KEY_DELETE",
            "KEY_INSERT",
            "KEY_UP",
            "KEY_DOWN",
            "KEY_LEFT",
            "KEY_RIGHT",
            "KEY_HOME",
            "KEY_END",
            "KEY_PAGEUP",
            "KEY_PAGEDOWN",
            "KEY_CAPSLOCK",
            "KEY_NUMLOCK",
            "KEY_APOSTROPHE",
            "KEY_COMMA",
            "KEY_MINUS",
            "KEY_DOT",
            "KEY_SLASH",
            "KEY_SEMICOLON",
            "KEY_EQUAL",
            "KEY_LEFTBRACE",
            "KEY_RIGHTBRACE",
            "KEY_BACKSLASH",
            "KEY_GRAVE",
        }
    )
    key_names.update(f"KEY_F{number}" for number in range(1, 13))
    values.update({name: index + 300 for index, name in enumerate(sorted(key_names))})
    ecodes = SimpleNamespace(**values)
    device = FakeDevice
    module = ModuleType("evdev")
    module.AbsInfo = lambda *args: args
    module.UInput = lambda caps, **kwargs: device(caps, **kwargs)
    module.ecodes = ecodes
    monkeypatch.setitem(sys.modules, "evdev", module)
    monkeypatch.setattr(desktop.time, "sleep", lambda _seconds: None)
    instance = desktop.UInputAbsoluteInput(width=100, height=80, origin_x=10, origin_y=20)
    return instance, instance._dev, ecodes


def test_uinput_clamps_absolute_moves_to_the_display(monkeypatch):
    backend, device, e = fake_evdev(monkeypatch)

    backend.move(ScreenPoint(-50, 500))

    assert device.events == [(e.EV_ABS, e.ABS_X, 0), (e.EV_ABS, e.ABS_Y, 79), "syn"]
    assert device.caps[e.EV_ABS][0][1] == (0, 0, 99, 0, 0, 0)
    assert device.caps[e.EV_ABS][1][1] == (0, 0, 79, 0, 0, 0)


def test_uinput_scroll_uses_positive_wheel_ticks_for_up(monkeypatch):
    backend, device, e = fake_evdev(monkeypatch)

    backend.scroll(2)
    backend.scroll(-1)

    assert [event for event in device.events if isinstance(event, tuple)] == [
        (e.EV_REL, e.REL_WHEEL, 1),
        (e.EV_REL, e.REL_WHEEL, 1),
        (e.EV_REL, e.REL_WHEEL, -1),
    ]


def test_uinput_types_shifted_characters_and_releases_chords_in_reverse(monkeypatch):
    backend, device, e = fake_evdev(monkeypatch)

    backend.type_text("A!")
    typed = [event for event in device.events if isinstance(event, tuple) and event[0] == e.EV_KEY]
    assert typed == [
        (e.EV_KEY, e.KEY_LEFTSHIFT, 1),
        (e.EV_KEY, e.KEY_A, 1),
        (e.EV_KEY, e.KEY_A, 0),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 0),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 1),
        (e.EV_KEY, e.KEY_1, 1),
        (e.EV_KEY, e.KEY_1, 0),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 0),
    ]

    device.events.clear()
    backend.press_keys(["ctrl", "a"])
    assert device.events == [
        (e.EV_KEY, e.KEY_LEFTCTRL, 1),
        (e.EV_KEY, e.KEY_A, 1),
        (e.EV_KEY, e.KEY_A, 0),
        (e.EV_KEY, e.KEY_LEFTCTRL, 0),
        "syn",
    ]
    with pytest.raises(ValueError, match="unknown-key"):
        backend.press_keys(["unknown-key"])


def test_ydotool_uses_supported_move_button_scroll_and_key_commands():
    backend = desktop.YdotoolInput(socket="/tmp/test-ydotool.sock")
    calls = []
    backend.run = lambda *args: calls.append(args)

    backend.move(ScreenPoint(11, 22))
    backend.down("left")
    backend.up("left")
    backend.scroll(2)
    backend.press_keys(["ctrl", "a"])

    assert calls == [
        ("mousemove", "--absolute", "-x", "11", "-y", "22"),
        ("click", "0x40"),
        ("click", "0x80"),
        ("mousemove", "--wheel", "-y", "2"),
        ("key", "29:1", "30:1", "30:0", "29:0"),
    ]


def test_evdev_is_not_imported_when_the_wayland_package_loads():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import dexter_wayland.desktop; assert 'evdev' not in sys.modules",
        ],
        check=True,
    )


def test_shared_player_import_does_not_load_quartz_or_evdev():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import sys; import dexter_base.player; assert 'Quartz' not in sys.modules and 'evdev' not in sys.modules",
        ],
        check=True,
    )
