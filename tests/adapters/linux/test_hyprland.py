import io
import string
import threading
from unittest.mock import Mock, call

import pytest
from PIL import Image

pytest.importorskip("pywayland", reason="the Hyprland backend needs pywayland, which installs on Linux only")

from dexter_adapter_linux.hyprland import capture, config, desktop, ipc
from dexter_adapter_linux.hyprland.adapter import HyprlandAdapter
from dexter_adapter_linux.hyprland.input import VirtualInput
from dexter_adapter_linux.hyprland.link import Link, TargetMissed
from dexter_adapter_linux.hyprland.permissions import HyprlandPermissions
from dexter_adapter_linux.hyprland.virtual_keyboard import (
    ALT,
    CHARACTERS,
    CTRL,
    SHIFT,
    SUPER,
    VirtualKeyboard,
    resolve_keys,
)
from dexter_adapter_linux.hyprland.watch import HyprlandMouseWatch
from dexter_adapter_linux.keysyms import FUNCTION_KEYS, NAMED
from dexter_client.adapter import Adapter
from dexter_client.permissions import Permission, PermissionMissing
from vla_client.screen import MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Platform, Rect

DISPLAY = Rect(0, 0, 1920, 1080)
POINT = ScreenPoint(12, 34)
LEFT, RIGHT = config.BUTTON_CODES["left"], config.BUTTON_CODES["right"]


class FakeCursor:
    """A cursor that follows the virtual pointer, unless a test holds it back."""

    def __init__(self) -> None:
        self.point = POINT
        self.follows = True
        self.input = Mock(spec=VirtualInput)
        self.input.move.side_effect = self.moved

    def moved(self, point: ScreenPoint, _bounds: Rect) -> None:
        if self.follows:
            self.point = point

    def position(self) -> ScreenPoint:
        return self.point


@pytest.fixture
def cursor() -> FakeCursor:
    return FakeCursor()


@pytest.fixture
def link(cursor) -> Link:
    return Link(lambda: cursor.input, cursor.position, lambda: (DISPLAY,))


@pytest.fixture
def hypr(link) -> desktop.HyprlandDesktop:
    return desktop.HyprlandDesktop(link)


def test_the_adapter_is_an_adapter_and_shares_one_link(cursor, link):
    made = []

    def factory():
        made.append(link)
        return link

    adapter = HyprlandAdapter(factory)
    assert isinstance(adapter, Adapter)
    assert adapter.name is Platform.LINUX
    with adapter.permissions():
        assert adapter.desktop().link is link
        watch = adapter.watch_mouse(Mock(), Mock())
        watch.stop()
    assert made == [link]
    assert link.closed
    cursor.input.close.assert_called_once()


def test_permissions_name_what_is_missing():
    assert HyprlandPermissions(lambda: None).missing() == []
    permissions = HyprlandPermissions(lambda: "Install wtype.")
    assert permissions.missing() == [Permission.DISPLAY_ACCESS]
    with pytest.raises(PermissionMissing, match="Install wtype"):
        permissions.request(Permission.DISPLAY_ACCESS)
    with pytest.raises(ValueError, match="not a permission"):
        permissions.request(Permission.SCREEN_SHARING)


def test_the_session_check_needs_hyprland_and_the_tools(monkeypatch):
    environ = dict.fromkeys(config.SESSION_VARIABLES, "value")
    assert "Hyprland" in ipc.session_problem({**environ, "HYPRLAND_INSTANCE_SIGNATURE": ""})
    monkeypatch.setattr(ipc.shutil, "which", lambda tool: None if tool == "wtype" else tool)
    assert "Install wtype" in ipc.session_problem(environ)
    monkeypatch.setattr(ipc.shutil, "which", lambda tool: tool)
    assert ipc.session_problem(environ) is None


def test_logical_monitors_and_visible_windows(monkeypatch):
    monitor = dict(width=2400, height=1800, x=-1200, y=0, transform=1, scale=1.5, disabled=False, mirrorOf="none")
    window = {
        "mapped": True,
        "visible": True,
        "hidden": False,
        "at": [12, 34],
        "size": [400, 300],
        "stableId": "1ab",
        "class": "Editor",
        "title": "Test",
    }
    replies = {
        "monitors": [monitor, dict(monitor, mirrorOf="HDMI-1"), dict(monitor, disabled=True)],
        "clients": [window, dict(window, visible=False), dict(window, hidden=True)],
    }
    monkeypatch.setattr(ipc, "query", replies.__getitem__)
    hypr = desktop.HyprlandDesktop(Mock())
    assert hypr.display_rects() == (Rect(-1200, 0, 1200, 1600),)
    assert ipc.layout((*hypr.display_rects(), DISPLAY)) == Rect(-1200, 0, 3120, 1600)
    assert hypr.list_windows() == (WindowInfo(0x1AB, "Editor", "Test", Rect(12, 34, 400, 300)),)
    with pytest.raises(RuntimeError, match="no active monitor"):
        ipc.layout(())


def test_model_input_and_raw_clicks_share_one_pointer(hypr, cursor):
    stopped = threading.Event()
    hypr.apply(MouseCommand(POINT, True, False, -2))
    hypr.apply(MouseCommand(POINT, True, False, 0))
    hypr.release_all()
    hypr.click(POINT, "right", 2, stopped)
    assert cursor.input.button.call_args_list == [
        call(LEFT, down=True),
        call(LEFT, down=False),
        *[call(RIGHT, down=True), call(RIGHT, down=False)] * 2,
    ]
    cursor.input.scroll.assert_called_once_with(-2)
    with pytest.raises(ValueError, match="count"):
        hypr.click(POINT, "left", 4, stopped)


def test_a_stopped_action_sends_nothing(hypr, cursor):
    stopped = threading.Event()
    stopped.set()
    hypr.click(ScreenPoint(50, 50), "left", 1, stopped)
    hypr.drag(POINT, ScreenPoint(90, 90), stopped)
    hypr.type_text("text", stopped)
    hypr.press_keys(["ctrl", "a"], stopped)
    cursor.input.move.assert_not_called()
    cursor.input.button.assert_not_called()
    cursor.input.press_keys.assert_not_called()


def test_drag_releases_the_button_when_a_move_fails(hypr, cursor, monkeypatch):
    monkeypatch.setattr(config, "DRAG_HOLD_S", 0)
    cursor.input.move.side_effect = [None, RuntimeError("lost")]
    with pytest.raises(RuntimeError, match="lost"):
        hypr.drag(POINT, ScreenPoint(100, 100), threading.Event())
    assert cursor.input.button.call_args_list == [call(LEFT, down=True), call(LEFT, down=False)]


def test_an_unreached_target_never_clicks(hypr, cursor):
    cursor.follows = False
    with pytest.raises(TargetMissed, match="stopped at"):
        hypr.click(ScreenPoint(90, 90), "left", 1, threading.Event())
    cursor.input.button.assert_not_called()


def test_the_watch_ignores_dexter_and_reports_the_user(link, cursor):
    moved = threading.Event()
    user = Mock(side_effect=lambda _at: moved.set())
    link.user_moved = user
    link.move(ScreenPoint(120, 45))
    link.check()
    user.assert_not_called()
    cursor.point = POINT
    link.check()
    assert moved.is_set()
    user.reset_mock()
    cursor.point = ScreenPoint(5, 5)
    link.move(ScreenPoint(200, 200))
    user.assert_called_once()


def test_a_failing_poll_ends_the_watch(link, cursor, monkeypatch):
    monkeypatch.setattr(config, "CURSOR_POLL_S", 0.001)
    failed = threading.Event()
    on_failure = Mock(side_effect=lambda _error: failed.set())
    link.position = Mock(side_effect=OSError("socket gone"))
    watch = HyprlandMouseWatch(link, Mock(), on_failure)
    watch.start()
    assert failed.wait(1)
    watch.stop()
    assert isinstance(on_failure.call_args.args[0], OSError)
    assert link.user_moved is None


def test_release_and_input_after_close(hypr, link, cursor):
    hypr.set_button("left", down=True)
    link.close()
    link.close()
    hypr.release_all()
    cursor.input.close.assert_called_once()
    with pytest.raises(RuntimeError, match="closed"):
        hypr.press_keys(["ctrl", "a"], threading.Event())


def test_text_goes_through_wtype_and_keys_through_the_virtual_keyboard(hypr, cursor, monkeypatch):
    run = Mock()
    monkeypatch.setattr(ipc, "run_tool", run)
    hypr.type_text("-héllo\n", threading.Event())
    hypr.press_keys(["cmd", "2"], threading.Event())
    with pytest.raises(ValueError, match="no keys"):
        hypr.press_keys([], threading.Event())
    with pytest.raises(ValueError, match="unknown key"):
        hypr.press_keys(["ctrl", "é"], threading.Event())
    run.assert_called_once_with(["wtype", "-s", "30", "-"], "-héllo\n".encode())
    cursor.input.press_keys.assert_called_once_with(["cmd", "2"])


def test_keys_resolve_to_us_evdev_codes():
    # Super+2 must reach Hyprland's binds as KEY_2, never as KEY_ESC (1).
    assert resolve_keys(["cmd", "2"]) == (SUPER, [3])
    assert resolve_keys(["ctrl", "shift", "t"]) == (CTRL | SHIFT, [20])
    assert resolve_keys(["ctrl", "T"]) == (CTRL | SHIFT, [20])
    assert resolve_keys(["alt_r", "tab"]) == (ALT, [15])
    assert resolve_keys(["esc"]) == (0, [1])
    assert resolve_keys(["?"]) == (SHIFT, [53])
    assert resolve_keys(["f12"]) == (0, [88])
    assert set(string.ascii_letters + string.digits + string.punctuation) <= set(CHARACTERS)
    with pytest.raises(ValueError, match="unknown key"):
        resolve_keys(["alt", "-k"])


@pytest.mark.parametrize("name", sorted({*NAMED, *FUNCTION_KEYS}))
def test_every_linux_key_name_resolves(name):
    resolve_keys([name])


def test_the_virtual_keyboard_releases_keys_and_modifiers_in_reverse():
    keyboard = VirtualKeyboard.__new__(VirtualKeyboard)
    keyboard.keyboard = Mock()
    keyboard.press(["cmd", "shift", "2"], 7)
    assert keyboard.keyboard.method_calls == [
        call.modifiers(SUPER | SHIFT, 0, 0, 0),
        call.key(7, 3, 1),
        call.key(7, 3, 0),
        call.modifiers(0, 0, 0, 0),
    ]
    with pytest.raises(ValueError, match="not a modifier"):
        keyboard.press(["ctrl"], 7)


def test_the_virtual_pointer_maps_the_desktop_and_scrolls(monkeypatch):
    pointer = VirtualInput.__new__(VirtualInput)
    pointer.pointer = Mock()
    pointer.display = Mock()
    pointer.display.roundtrip.return_value = 1
    monkeypatch.setattr("dexter_adapter_linux.hyprland.input.millis", lambda: 7)
    bounds = Rect(-100, -200, 300, 400)
    pointer.move(ScreenPoint(-78, -166), bounds)
    pointer.scroll(2)
    pointer.scroll(-1)
    pointer.pointer.motion_absolute.assert_called_once_with(7, 22, 34, 300, 400)
    assert pointer.pointer.axis_discrete.call_args_list == [call(7, 0, -30, -2), call(7, 0, 15, 1)]
    with pytest.raises(ValueError, match="outside"):
        pointer.move(ScreenPoint(200, 0), bounds)
    pointer.display.roundtrip.return_value = -1
    with pytest.raises(RuntimeError, match="lost the connection"):
        pointer.scroll(1)


def test_grim_captures_at_logical_scale_and_keeps_colors(monkeypatch):
    output = io.BytesIO()
    Image.new("RGB", (80, 60), (200, 20, 50)).save(output, "PPM")
    run = Mock(return_value=output.getvalue())
    monkeypatch.setattr(capture, "run_tool", run)
    stream = capture.GrimStream()
    try:
        stream.start(Rect(-80, 10, 80, 60))
        frame = stream.latest()
        assert frame.pixels.shape == (60, 80, 4)
        assert tuple(frame.pixels[1, 1, :3]) == (50, 20, 200)
        run.assert_called_with(["grim", "-s", "1", "-t", "ppm", "-g", "-80,10 80x60", "-"])
    finally:
        stream.stop()


def test_a_capture_failure_reaches_the_reader(monkeypatch):
    monkeypatch.setattr(capture, "run_tool", Mock(side_effect=RuntimeError("capture denied")))
    stream = capture.GrimStream()
    try:
        with pytest.raises(RuntimeError, match="capture denied"):
            stream.start(DISPLAY)
    finally:
        stream.stop()


def test_a_changed_display_size_fails_the_frame():
    output = io.BytesIO()
    Image.new("RGB", (10, 10)).save(output, "PPM")
    with pytest.raises(RuntimeError, match="geometry changed"):
        capture.decode(output.getvalue(), Rect(0, 0, 20, 10))
