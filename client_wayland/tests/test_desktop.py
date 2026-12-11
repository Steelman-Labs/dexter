from __future__ import annotations

import os
import subprocess
import sys
from types import ModuleType, SimpleNamespace

import pytest

from dexter_wayland import desktop as desktop_mod
from dexter_wayland.desktop import (
    LinuxDesktop,
    LinuxMouse,
    PynputInput,
    UInputAbsoluteInput,
    display_rects,
    input_kind,
)
from vla_client.screen import MouseCommand, ScreenPoint
from vla_protocol import Rect


@pytest.fixture
def fake_evdev(monkeypatch: pytest.MonkeyPatch):
    created: list[FakeUInput] = []
    ecodes_map = {"EV_ABS": 3, "EV_REL": 2, "EV_KEY": 1, "ABS_X": 0, "ABS_Y": 1, "REL_WHEEL": 8}

    class FakeEcodes:
        def __getattr__(self, name: str) -> int:
            return ecodes_map.setdefault(name, 100 + len(ecodes_map))

    class FakeUInput:
        def __init__(self, caps, name: str, phys: str) -> None:
            self.caps, self.name, self.phys = caps, name, phys
            self.events: list[tuple[int, int, int]] = []
            self.closed = False
            created.append(self)

        def write(self, event_type: int, code: int, value: int) -> None:
            self.events.append((event_type, code, value))

        def syn(self) -> None:
            self.events.append((-1, -1, -1))

        def close(self) -> None:
            self.closed = True

    fake = ModuleType("evdev")
    fake.AbsInfo = lambda value, min_val, max_val, fuzz, flat, res: (value, min_val, max_val)
    fake.UInput = FakeUInput
    fake.ecodes = FakeEcodes()
    monkeypatch.setitem(sys.modules, "evdev", fake)
    monkeypatch.setattr(desktop_mod.time, "sleep", lambda _s: None)
    return fake, created


def test_uinput_move_scroll_type_and_chords(fake_evdev) -> None:
    fake, created = fake_evdev
    e = fake.ecodes
    backend = UInputAbsoluteInput(1920, 1080, origin_x=100, origin_y=50)
    dev = created[0]
    assert dev.caps[e.EV_ABS] == [(e.ABS_X, (0, 0, 1919)), (e.ABS_Y, (0, 0, 1079))]

    backend.move(ScreenPoint(-10, 5000))
    assert dev.events[:3] == [(e.EV_ABS, e.ABS_X, 0), (e.EV_ABS, e.ABS_Y, 1079), (-1, -1, -1)]

    dev.events.clear()
    backend.scroll(2)
    backend.scroll(-1)
    assert [ev for ev in dev.events if ev[0] == e.EV_REL] == [
        (e.EV_REL, e.REL_WHEEL, 1),
        (e.EV_REL, e.REL_WHEEL, 1),
        (e.EV_REL, e.REL_WHEEL, -1),
    ]

    dev.events.clear()
    backend.type_text("A!")
    key_events = [ev for ev in dev.events if ev[0] == e.EV_KEY]
    assert key_events == [
        (e.EV_KEY, e.KEY_LEFTSHIFT, 1),
        (e.EV_KEY, e.KEY_A, 1),
        (e.EV_KEY, e.KEY_A, 0),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 0),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 1),
        (e.EV_KEY, e.KEY_1, 1),
        (e.EV_KEY, e.KEY_1, 0),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 0),
    ]
    with pytest.raises(ValueError, match="ASCII"):
        backend.type_text("café")

    dev.events.clear()
    backend.press_keys(["ctrl_l", "page_up", "minus", "!"])
    assert [ev for ev in dev.events if ev[0] == e.EV_KEY] == [
        (e.EV_KEY, e.KEY_LEFTCTRL, 1),
        (e.EV_KEY, e.KEY_PAGEUP, 1),
        (e.EV_KEY, e.KEY_MINUS, 1),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 1),
        (e.EV_KEY, e.KEY_1, 1),
        (e.EV_KEY, e.KEY_1, 0),
        (e.EV_KEY, e.KEY_LEFTSHIFT, 0),
        (e.EV_KEY, e.KEY_MINUS, 0),
        (e.EV_KEY, e.KEY_PAGEUP, 0),
        (e.EV_KEY, e.KEY_LEFTCTRL, 0),
    ]
    with pytest.raises(ValueError, match="no keycode mapping"):
        backend.press_keys(["unknown_key"])
    backend.close()
    assert dev.closed


def test_pynput_key_parity_and_errors(monkeypatch: pytest.MonkeyPatch) -> None:
    pressed: list[object] = []
    released: list[object] = []
    fake_keys = SimpleNamespace(
        ctrl="K_CTRL",
        page_up="K_PGUP",
        caps_lock="K_CAPS",
        cmd="K_CMD",
    )
    fake_keyboard = SimpleNamespace(
        Controller=lambda: SimpleNamespace(
            press=pressed.append, release=released.append, write=lambda _t: None
        ),
        Key=fake_keys,
    )
    fake_mouse = SimpleNamespace(
        Controller=lambda: SimpleNamespace(position=(0, 0), press=lambda _b: None, release=lambda _b: None, scroll=lambda _x, _y: None),
        Button=SimpleNamespace(left="L", right="R"),
    )
    fake_pynput = ModuleType("pynput")
    fake_pynput.keyboard = fake_keyboard
    fake_pynput.mouse = fake_mouse
    monkeypatch.setitem(sys.modules, "pynput", fake_pynput)
    monkeypatch.setitem(sys.modules, "pynput.mouse", fake_mouse)

    backend = PynputInput()
    backend.press_keys(["ctrl_l", "pageup", "capslock", "super", "minus"])
    assert pressed == ["K_CTRL", "K_PGUP", "K_CAPS", "K_CMD", "-"]
    assert released == ["-", "K_CMD", "K_CAPS", "K_PGUP", "K_CTRL"]
    with pytest.raises(ValueError, match="no key mapping"):
        backend.press_keys(["unknown_key"])


def test_display_rects_and_input_kind(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEXTER_DISPLAY", "10, 20, 1280, 720")
    assert display_rects() == (Rect(10, 20, 1280, 720),)
    monkeypatch.setenv("DEXTER_DISPLAY", "0,0,0,720")
    with pytest.raises(ValueError, match="positive"):
        display_rects()

    monkeypatch.delenv("DEXTER_DISPLAY")
    xrandr_neg = (
        "HDMI-1 connected 1920x1080+0+0\n"
        "DP-1 connected primary 1920x1080-1920+0\n"
    )
    monkeypatch.setattr(desktop_mod.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout=xrandr_neg))
    assert display_rects() == (Rect(-1920, 0, 1920, 1080),)

    monkeypatch.setattr(desktop_mod.subprocess, "run", lambda *a, **k: SimpleNamespace(stdout="DP-1 connected 1920x1080+0-1080\n"))
    assert display_rects() == (Rect(0, -1080, 1920, 1080),)

    monkeypatch.setenv("XDG_SESSION_TYPE", "wayland")
    monkeypatch.setenv("DEXTER_LINUX_INPUT", "")
    assert input_kind() == "uinput"
    monkeypatch.setenv("DEXTER_LINUX_INPUT", "bogus")
    with pytest.raises(ValueError, match="unknown Linux input backend"):
        input_kind()


def test_linux_desktop_and_mouse_drag_release() -> None:
    calls: list[tuple[str, object]] = []
    fake_input = SimpleNamespace(
        move=lambda to: calls.append(("move", (to.x, to.y))),
        down=lambda btn: calls.append(("down", btn)),
        up=lambda btn: calls.append(("up", btn)),
        scroll=lambda ticks: calls.append(("scroll", ticks)),
        type_text=lambda text: calls.append(("type", text)),
        press_keys=lambda keys: calls.append(("keys", list(keys))),
    )
    desk = LinuxDesktop(input_backend=fake_input, displays=(Rect(0, 0, 1920, 1080),))
    desk.apply(MouseCommand(ScreenPoint(0, 0), True, False, 0))
    desk.apply(MouseCommand(ScreenPoint(10, 20), False, False, 0))
    assert calls == [("move", (0, 0)), ("down", "left"), ("move", (10, 20)), ("up", "left")]

    calls.clear()
    mouse = LinuxMouse(desk, sleep=lambda _s: None)
    mouse.click(ScreenPoint(5, 6), "right", 1)
    assert calls == [("move", (5, 6)), ("move", (5, 6)), ("down", "right"), ("move", (5, 6)), ("up", "right")]

    def boom(_s: float) -> None:
        raise RuntimeError("interrupted")

    calls.clear()
    with pytest.raises(RuntimeError, match="interrupted"):
        LinuxMouse(desk, sleep=boom).drag(ScreenPoint(1, 2), ScreenPoint(9, 9))
    assert calls[-2:] == [("move", (1, 2)), ("up", "left")]


def test_desktop_and_base_player_import_without_evdev_or_quartz() -> None:
    code = (
        "import sys; sys.modules['evdev'] = None; sys.modules['Quartz'] = None; "
        "import dexter_wayland.desktop, dexter_base.player"
    )
    env = {k: v for k, v in os.environ.items() if k != "PYTHONPATH"}
    proc = subprocess.run([sys.executable, "-c", code], env=env, capture_output=True, text=True, check=False)
    assert proc.returncode == 0, proc.stderr
