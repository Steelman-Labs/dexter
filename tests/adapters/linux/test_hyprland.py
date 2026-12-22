import ctypes
import ctypes.util
import io
import os
import socket
import string
import subprocess
import threading
import time
from unittest.mock import Mock, call

import pytest
from PIL import Image

pytest.importorskip("pywayland", reason="the Hyprland backend needs pywayland, which has x86-64 Linux wheels only")

from dexter_adapter_linux.hyprland import capture, config, desktop, ipc
from dexter_adapter_linux.hyprland.adapter import HyprlandAdapter
from dexter_adapter_linux.hyprland.input import CompositorSilent, VirtualInput
from dexter_adapter_linux.hyprland.keys import (
    ALT,
    CHARACTERS,
    CTRL,
    KEYMAP,
    SHIFT,
    SUPER,
    TEXT_CODES,
    resolve_keys,
    text_keymaps,
)
from dexter_adapter_linux.hyprland.link import Link, TargetMissed
from dexter_adapter_linux.hyprland.permissions import HyprlandPermissions
from dexter_adapter_linux.hyprland.virtual_keyboard import VirtualKeyboard
from dexter_adapter_linux.hyprland.watch import HyprlandMouseWatch, WatchStuck
from dexter_adapter_linux.hyprland.xwayland import focused_x11_keys, typed_by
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
    return desktop.HyprlandDesktop(link, lambda: None)


def hyprland_environ(tmp_path, display="wayland-1", lock_display="wayland-1") -> dict[str, str]:
    instance = tmp_path / "hypr" / "sig"
    instance.mkdir(parents=True, exist_ok=True)
    (instance / "hyprland.lock").write_text(f"4701\n{lock_display}\n")
    return {"XDG_RUNTIME_DIR": str(tmp_path), "HYPRLAND_INSTANCE_SIGNATURE": "sig", "WAYLAND_DISPLAY": display}


def test_the_adapter_shares_one_link_within_its_permissions(cursor, link):
    made = []

    def factory():
        made.append(link)
        return link

    adapter = HyprlandAdapter(factory)
    assert isinstance(adapter, Adapter)
    assert adapter.name is Platform.LINUX
    with pytest.raises(RuntimeError, match="permissions"):
        adapter.desktop()
    with adapter.permissions():
        assert adapter.desktop().link is link
        watch = adapter.watch_mouse(Mock(), Mock())
        with pytest.raises(RuntimeError, match="one session"), adapter.permissions():
            pass
    assert made == [link]
    assert link.closed
    assert watch.stopped.is_set()
    cursor.input.close.assert_called_once()


def test_leaving_the_permissions_on_an_error_stops_the_watch_and_closes_input(cursor, link):
    adapter = HyprlandAdapter(lambda: link)
    watches = []

    def failing_session():
        with adapter.permissions():
            watches.append(adapter.watch_mouse(Mock(), Mock()))
            raise KeyError("boom")

    with pytest.raises(KeyError):
        failing_session()
    [watch] = watches
    assert watch.stopped.is_set()
    assert not watch.thread.is_alive()
    assert link.closed
    assert link.check() == []


def test_permissions_name_what_is_missing():
    assert HyprlandPermissions(lambda: None).missing() == []
    permissions = HyprlandPermissions(lambda: "Install grim.")
    assert permissions.missing() == [Permission.DISPLAY_ACCESS]
    with pytest.raises(PermissionMissing, match="Install grim"):
        permissions.request(Permission.DISPLAY_ACCESS)
    with pytest.raises(ValueError, match="not a permission"):
        permissions.request(Permission.SCREEN_SHARING)


def test_the_session_check_needs_this_hyprland_and_the_tools(tmp_path, monkeypatch):
    environ = hyprland_environ(tmp_path)
    monkeypatch.setattr(ipc.shutil, "which", lambda tool: tool)
    assert ipc.session_problem(environ) is None
    assert "Hyprland" in ipc.session_problem({**environ, "HYPRLAND_INSTANCE_SIGNATURE": ""})
    nested = hyprland_environ(tmp_path, display="wayland-2")
    assert "WAYLAND_DISPLAY is wayland-2" in ipc.session_problem(nested)
    assert "no live display" in ipc.session_problem({**environ, "HYPRLAND_INSTANCE_SIGNATURE": "gone"})
    monkeypatch.setattr(ipc.shutil, "which", lambda tool: None if tool == "grim" else tool)
    assert "Install grim" in ipc.session_problem(environ)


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
        "getoption debug:disable_scale_checks": {"option": "debug:disable_scale_checks", "bool": False},
    }
    monkeypatch.setattr(ipc, "query", replies.__getitem__)
    hypr = desktop.HyprlandDesktop(Mock())
    assert hypr.display_rects() == (Rect(-1200, 0, 1200, 1600),)
    assert ipc.layout((*hypr.display_rects(), DISPLAY)) == Rect(-1200, 0, 3120, 1600)
    assert hypr.list_windows() == (WindowInfo(0x1AB, "Editor", "Test", Rect(12, 34, 400, 300)),)
    with pytest.raises(RuntimeError, match="no active monitor"):
        ipc.layout(())


def test_windows_of_a_hyprland_without_visibility_follow_the_shown_workspaces(monkeypatch):
    # Hyprland before 0.54 sends no "visible" and no "stableId".
    window = {
        "mapped": True,
        "hidden": False,
        "at": [0, 0],
        "size": [400, 300],
        "address": "0x5f2a",
        "class": "Shown",
        "title": "On 2",
        "workspace": {"id": 2},
        "pinned": False,
    }
    replies = {
        "monitors": [{"activeWorkspace": {"id": 2}, "specialWorkspace": {"id": 0}}],
        "clients": [
            window,
            dict(window, address="0x1", title="On 3", workspace={"id": 3}),
            dict(window, address="0x2", title="Pinned", workspace={"id": 3}, pinned=True),
        ],
    }
    monkeypatch.setattr(ipc, "query", replies.__getitem__)
    titles = [w.title for w in desktop.HyprlandDesktop(Mock()).list_windows()]
    assert titles == ["On 2", "Pinned"]
    assert desktop.window_info(window).id == 0x5F2A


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
    cursor.input.use_keymap.assert_not_called()
    cursor.input.tap.assert_not_called()
    cursor.input.move.assert_not_called()
    cursor.input.button.assert_not_called()
    cursor.input.press_keys.assert_not_called()


def test_drag_releases_the_button_when_a_move_fails(hypr, cursor, monkeypatch):
    monkeypatch.setattr(config, "DRAG_HOLD_S", 0)
    cursor.input.move.side_effect = [None, RuntimeError("lost")]
    with pytest.raises(RuntimeError, match="lost"):
        hypr.drag(POINT, ScreenPoint(100, 100), threading.Event())
    assert cursor.input.button.call_args_list == [call(LEFT, down=True), call(LEFT, down=False)]


def test_every_held_button_is_released_when_one_release_fails(hypr, cursor):
    hypr.apply(MouseCommand(POINT, True, True, 0))
    cursor.input.button.side_effect = [RuntimeError("left up failed"), None]
    with pytest.raises(RuntimeError, match="left up failed"):
        hypr.release_all()
    assert cursor.input.button.call_args_list[-2:] == [call(LEFT, down=False), call(RIGHT, down=False)]
    assert hypr.held == set()


def test_a_press_that_fails_halfway_is_still_released(hypr, cursor):
    cursor.input.button.side_effect = [RuntimeError("sync failed"), None]
    with pytest.raises(RuntimeError, match="sync failed"):
        hypr.apply(MouseCommand(POINT, True, False, 0))
    hypr.release_all()
    assert cursor.input.button.call_args_list == [call(LEFT, down=True), call(LEFT, down=False)]


def test_an_unreached_target_never_clicks(hypr, cursor):
    cursor.follows = False
    with pytest.raises(TargetMissed, match="stopped at"):
        hypr.click(ScreenPoint(90, 90), "left", 1, threading.Event())
    cursor.input.button.assert_not_called()


def test_moves_only_note_user_motion_and_the_watch_reports_it(link, cursor, hypr):
    user = Mock()
    watch = HyprlandMouseWatch(link, user, Mock())
    link.move(ScreenPoint(120, 45))
    assert link.check() == []
    # The user moves, then Dexter's next command reads the cursor before sending.
    cursor.point = ScreenPoint(5, 5)
    hypr.apply(MouseCommand(ScreenPoint(200, 200), True, False, 1))
    user.assert_not_called()
    cursor.input.button.assert_called_once_with(LEFT, down=True)
    reports = link.check()
    assert len(reports) == 1
    assert link.check() == []
    watch.start()
    cursor.point = POINT
    deadline = time.monotonic() + 1
    while not user.called and time.monotonic() < deadline:
        time.sleep(0.01)
    watch.stop()
    user.assert_called_once()


def drifting(cursor, *drifts):
    """Make the user's hand carry the cursor off by each drift, right after the matching move."""
    left = list(drifts)

    def move(point, _bounds):
        dx = left.pop(0) if left else 0
        cursor.point = ScreenPoint(point.x + dx, point.y)

    cursor.input.move.side_effect = move


@pytest.mark.parametrize("drifts", [(5,), (5, 9, 14)], ids=["a-bump", "a-steady-hand"])
def test_a_user_moving_during_a_move_is_reported_and_fails_nothing(hypr, link, cursor, drifts):
    drifting(cursor, *drifts)
    hypr.apply(MouseCommand(ScreenPoint(200, 200), True, False, 0))
    cursor.input.button.assert_called_once_with(LEFT, down=True)
    assert len(link.check()) == 1
    assert link.check() == []


def test_a_cursor_carried_far_off_never_clicks(hypr, cursor):
    drifting(cursor, 300, 500, 700)
    with pytest.raises(TargetMissed):
        hypr.click(ScreenPoint(200, 200), "left", 1, threading.Event())
    cursor.input.button.assert_not_called()


def test_a_monitor_added_during_the_session_is_taken_into_account(cursor):
    monitors = [DISPLAY]

    def compositor(point, bounds):
        now = ipc.layout(tuple(monitors))
        cursor.point = ScreenPoint(round(point.x / bounds.w * now.w), round(point.y / bounds.h * now.h))

    cursor.input.move.side_effect = compositor
    link = Link(lambda: cursor.input, cursor.position, lambda: tuple(monitors))
    monitors.append(Rect(1920, 0, 1920, 1080))
    link.move(ScreenPoint(960, 500))
    assert cursor.point == ScreenPoint(960, 500)
    # That was the layout, not the user.
    assert link.check() == []
    monitors.append(Rect(3840, 0, 1920, 1080))
    link.move(ScreenPoint(4000, 500))
    assert cursor.point == ScreenPoint(4000, 500)


def test_a_failing_poll_ends_the_watch(link, monkeypatch):
    monkeypatch.setattr(config, "CURSOR_POLL_S", 0.001)
    failed = threading.Event()
    on_failure = Mock(side_effect=lambda _error: failed.set())
    link.position = Mock(side_effect=OSError("socket gone"))
    watch = HyprlandMouseWatch(link, Mock(), on_failure)
    watch.start()
    assert failed.wait(1)
    watch.stop()
    assert isinstance(on_failure.call_args.args[0], OSError)


def test_a_watch_that_cannot_stop_says_so(link, cursor, monkeypatch):
    monkeypatch.setattr(config, "CURSOR_POLL_S", 0.001)
    monkeypatch.setattr(config, "STOP_JOIN_S", 0.05)
    entered, release = threading.Event(), threading.Event()

    def stuck(_at):
        entered.set()
        release.wait(5)

    watch = HyprlandMouseWatch(link, stuck, Mock())
    watch.start()
    cursor.point = ScreenPoint(1, 1)
    assert entered.wait(1)
    try:
        with pytest.raises(WatchStuck, match="did not stop"):
            watch.stop()
    finally:
        release.set()
        watch.thread.join(1)


def test_release_and_input_after_close(hypr, link, cursor):
    hypr.set_button("left", down=True)
    link.close()
    link.close()
    hypr.release_all()
    cursor.input.close.assert_called_once()
    with pytest.raises(RuntimeError, match="closed"):
        hypr.press_keys(["ctrl", "a"], threading.Event())


def test_keys_go_through_the_virtual_keyboard(hypr, cursor):
    hypr.press_keys(["cmd", "2"], threading.Event())
    with pytest.raises(ValueError, match="no keys"):
        hypr.press_keys([], threading.Event())
    with pytest.raises(ValueError, match="unknown key"):
        hypr.press_keys(["ctrl", "é"], threading.Event())
    assert cursor.input.press_keys.call_args.args[0] == ["cmd", "2"]
    cursor.input.press_keys.assert_called_once()


def test_require_keys_matches_press_keys_and_sends_nothing(hypr, cursor):
    hypr.require_keys(["cmd", "2"])
    with pytest.raises(ValueError, match="no keys"):
        hypr.require_keys([])
    with pytest.raises(ValueError, match="unknown key"):
        hypr.require_keys(["ctrl", "é"])
    cursor.input.press_keys.assert_not_called()


def test_keys_resolve_to_us_evdev_codes():
    # Super+2 must reach Hyprland's binds as KEY_2, never as KEY_ESC (1).
    assert resolve_keys(["cmd", "2"]) == (SUPER, [3])
    assert resolve_keys(["ctrl", "shift", "t"]) == (CTRL | SHIFT, [20])
    assert resolve_keys(["ctrl", "T"]) == (CTRL | SHIFT, [20])
    assert resolve_keys(["alt_r", "tab"]) == (ALT, [15])
    assert resolve_keys(["esc"]) == (0, [1])
    assert resolve_keys(["?"]) == (SHIFT, [53])
    assert resolve_keys(["ctrl", " "]) == (CTRL, [57])
    assert resolve_keys(["f12"]) == (0, [88])
    # A modifier alone is a tap of its own key.
    assert resolve_keys(["cmd"]) == (SUPER, [125])
    assert resolve_keys(["ctrl_r", "shift"]) == (CTRL | SHIFT, [97, 42])
    assert set(string.ascii_letters + string.digits + string.punctuation) <= set(CHARACTERS)
    with pytest.raises(ValueError, match="unknown key"):
        resolve_keys(["alt", "-k"])
    with pytest.raises(ValueError, match="no AltGr"):
        resolve_keys(["alt_gr", "e"])


@pytest.mark.parametrize("name", sorted({*NAMED, *FUNCTION_KEYS} - {"alt_gr", "caps_lock", "num_lock"}))
def test_every_linux_key_name_resolves_to_a_key(name):
    _, codes = resolve_keys([name])
    assert codes


@pytest.mark.parametrize("name", ["caps_lock", "num_lock"])
def test_a_lock_key_is_refused_because_its_lock_would_not_hold(name):
    with pytest.raises(ValueError, match="keeps no lock"):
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
    with pytest.raises(ValueError, match="no keys"):
        keyboard.press([], 7)


def test_a_failed_key_release_still_releases_the_rest():
    keyboard = VirtualKeyboard.__new__(VirtualKeyboard)
    keyboard.keyboard = Mock()
    keyboard.keyboard.key.side_effect = [None, None, RuntimeError("up failed"), None]
    with pytest.raises(RuntimeError, match="up failed"):
        keyboard.press(["ctrl", "a", "b"], 7)
    assert keyboard.keyboard.method_calls == [
        call.modifiers(CTRL, 0, 0, 0),
        call.key(7, 30, 1),
        call.key(7, 48, 1),
        call.key(7, 48, 0),
        call.key(7, 30, 0),
        call.modifiers(0, 0, 0, 0),
    ]


def make_input(display) -> VirtualInput:
    pointer = VirtualInput.__new__(VirtualInput)
    pointer.pointer = Mock()
    pointer.display = display
    pointer.broken = None
    return pointer


class FakeDisplay:
    """A display whose compositor answers each sync at once, or never."""

    def __init__(self, *, answers: bool) -> None:
        self.answers = answers
        self.read_end, self.write_end = os.pipe()
        self.callbacks: list[Mock] = []

    def sync(self):
        callback = Mock()
        callback.dispatcher = {}
        self.callbacks.append(callback)
        return callback

    def flush(self):
        return 0

    def dispatch(self, *, block=False):
        if self.answers:
            for callback in self.callbacks:
                callback.dispatcher["done"](0)
            self.callbacks.clear()
        return 0

    def get_fd(self):
        return self.read_end

    def read(self):
        pass

    def close(self):
        os.close(self.read_end)
        os.close(self.write_end)


def test_the_virtual_pointer_maps_the_desktop_and_scrolls(monkeypatch):
    display = FakeDisplay(answers=True)
    pointer = make_input(display)
    monkeypatch.setattr("dexter_adapter_linux.hyprland.input.millis", lambda: 7)
    bounds = Rect(-100, -200, 300, 400)
    try:
        pointer.move(ScreenPoint(-78, -166), bounds)
        pointer.scroll(2)
        pointer.scroll(-1)
        pointer.pointer.motion_absolute.assert_called_once_with(7, 22, 34, 300, 400)
        assert pointer.pointer.axis_discrete.call_args_list == [call(7, 0, -30, -2), call(7, 0, 15, 1)]
        with pytest.raises(ValueError, match="outside"):
            pointer.move(ScreenPoint(200, 0), bounds)
    finally:
        display.close()


def test_a_silent_compositor_fails_the_input_in_time_and_for_good():
    display = FakeDisplay(answers=False)
    pointer = make_input(display)
    try:
        start = time.monotonic()
        with pytest.raises(CompositorSilent, match="did not answer"):
            pointer.sync(timeout_s=0.1)
        assert time.monotonic() - start < 2
        with pytest.raises(RuntimeError, match="unusable"):
            pointer.button(LEFT, down=True)
        pointer.pointer.button.assert_not_called()
        # A press may have reached the compositor before the sync timed out, so its release still goes out.
        with pytest.raises(RuntimeError, match="unusable"):
            pointer.button(LEFT, down=False)
        assert pointer.pointer.button.call_args.args[1:] == (LEFT, False)
        pointer.pointer.frame.assert_called_once()
    finally:
        display.close()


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


def ppm(width=8, height=6) -> bytes:
    output = io.BytesIO()
    Image.new("RGB", (width, height)).save(output, "PPM")
    return output.getvalue()


def wait_for(condition) -> bool:
    deadline = time.monotonic() + 2
    while not condition() and time.monotonic() < deadline:
        time.sleep(0.01)
    return condition()


def test_a_few_failed_captures_do_not_end_the_stream(monkeypatch):
    monkeypatch.setattr(config, "CAPTURE_RETRY_GAP_S", 0.001)
    failures = [RuntimeError("output is off"), subprocess.TimeoutExpired("grim", 3)]
    calls = []

    def grim(_args):
        calls.append(1)
        if len(calls) > 1 and failures:
            raise failures.pop(0)
        return ppm()

    monkeypatch.setattr(capture, "run_tool", grim)
    stream = capture.GrimStream()
    try:
        stream.start(Rect(0, 0, 8, 6))
        assert wait_for(lambda: not failures and stream.latest().number >= 3)
    finally:
        stream.stop()


@pytest.mark.parametrize("why", ["keeps-failing", "geometry"])
def test_a_lasting_capture_failure_ends_the_stream(monkeypatch, why):
    monkeypatch.setattr(config, "CAPTURE_RETRY_GAP_S", 0.001)
    monkeypatch.setattr(config, "CAPTURE_RETRY_FOR_S", 0.05 if why == "keeps-failing" else 60)
    calls = []

    def grim(_args):
        calls.append(1)
        if len(calls) == 1:
            return ppm()
        if why == "geometry":
            return ppm(10, 10)
        raise RuntimeError("output is off")

    monkeypatch.setattr(capture, "run_tool", grim)
    stream = capture.GrimStream()
    try:
        stream.start(Rect(0, 0, 8, 6))
        assert wait_for(lambda: stream.slot.error is not None)
        assert (len(calls) == 2) == (why == "geometry")
        with pytest.raises(RuntimeError, match="off|geometry changed"):
            stream.latest()
    finally:
        stream.stop()


def test_a_window_title_that_is_not_utf8_does_not_hide_the_windows(tmp_path, monkeypatch):
    for name, value in hyprland_environ(tmp_path).items():
        monkeypatch.setenv(name, value)
    with socket.socket(socket.AF_UNIX) as server:
        server.bind(str(ipc.socket_path()))
        server.listen()

        def answer():
            connection, _ = server.accept()
            with connection:
                connection.recv(100)
                connection.sendall(b'[{"title": "caf\xe9"}]')

        thread = threading.Thread(target=answer)
        thread.start()
        assert ipc.query("clients") == [{"title": "caf\ufffd"}]
        thread.join(1)


def test_a_capture_that_cannot_stop_says_so_and_publishes_nothing_late(monkeypatch):
    monkeypatch.setattr(config, "STOP_JOIN_S", 0.05)
    output = io.BytesIO()
    Image.new("RGB", (8, 6)).save(output, "PPM")
    first, release = threading.Event(), threading.Event()

    def grim(_args):
        if first.is_set():
            release.wait(5)
        first.set()
        return output.getvalue()

    monkeypatch.setattr(capture, "run_tool", grim)
    stream = capture.GrimStream()
    stream.start(Rect(0, 0, 8, 6))
    number = stream.latest().number
    time.sleep(0.1)
    with pytest.raises(RuntimeError, match="did not stop"):
        stream.stop()
    release.set()
    stream.thread.join(1)
    assert stream.latest().number == number


def test_a_changed_display_size_fails_the_frame():
    output = io.BytesIO()
    Image.new("RGB", (10, 10)).save(output, "PPM")
    with pytest.raises(RuntimeError, match="geometry changed"):
        capture.decode(output.getvalue(), Rect(0, 0, 20, 10))


def held_lock_then_stopped(link, action) -> threading.Event:
    """Run action while a cursor poll holds the link's lock, and stop it before the lock is free."""
    stopped = threading.Event()
    with link.lock:
        worker = threading.Thread(target=action, args=(stopped,))
        worker.start()
        time.sleep(0.05)
        stopped.set()
    worker.join(1)
    assert not worker.is_alive()
    return stopped


def test_an_action_stopped_while_waiting_for_the_lock_sends_nothing(hypr, link, cursor):
    held_lock_then_stopped(link, lambda stopped: hypr.press_keys(["ctrl", "a"], stopped))
    held_lock_then_stopped(link, lambda stopped: hypr.move(ScreenPoint(90, 90), stopped))
    held_lock_then_stopped(link, lambda stopped: hypr.set_button("left", down=True, stopped=stopped))
    cursor.input.press_keys.assert_not_called()
    cursor.input.move.assert_not_called()
    cursor.input.button.assert_not_called()
    assert hypr.held == set()


def test_a_cursor_poll_waits_for_the_whole_pointer_command(hypr, link, cursor):
    polled_at: list[int] = []

    def poll_during_move(point, bounds):
        cursor.moved(point, bounds)
        poller = threading.Thread(target=lambda: (link.check(), polled_at.append(cursor.input.button.call_count)))
        poller.start()
        poller.join(0.1)

    press = hypr.set_button

    def slow_press(*args, **kwargs):
        # Room for the poll, if the lock lets it in between the move and the press.
        time.sleep(0.1)
        press(*args, **kwargs)

    cursor.input.move.side_effect = poll_during_move
    hypr.set_button = slow_press
    hypr.apply(MouseCommand(ScreenPoint(200, 200), True, False, 0))
    deadline = time.monotonic() + 1
    while not polled_at and time.monotonic() < deadline:
        time.sleep(0.01)
    # The poll that could report a takeover ran only once the press was sent.
    assert polled_at == [1]


@pytest.mark.parametrize(
    ("mode", "scale", "logical"),
    [
        ((1920, 1080), 1, (1920, 1080)),
        ((1920, 1080), 1.25, (1536, 864)),
        ((2560, 1440), 1.33, (1920, 1080)),
        ((3840, 2160), 1.33, (2880, 1620)),
        ((2880, 1800), 1.67, (1728, 1080)),
        ((1440, 2560), 1.33, (1080, 1920)),
        # 1928x1205 also keeps the ratio, but 1.3278 is no step of 1/120.
        ((2560, 1600), 1.33, (1920, 1200)),
        ((2256, 1504), 1.57, (1440, 960)),
        ((2560, 1440), 1.07, (2400, 1350)),
    ],
)
def test_a_rounded_scale_gives_the_exact_logical_size(mode, scale, logical):
    assert ipc.logical_size(*mode, scale) == logical


def libxkbcommon() -> ctypes.CDLL:
    library = ctypes.util.find_library("xkbcommon")
    if library is None:
        pytest.skip("libxkbcommon is not installed")
    xkb = ctypes.CDLL(library)
    xkb.xkb_keysym_to_utf32.restype = ctypes.c_uint32
    return xkb


def xkb_keysyms(keymap_text: str = KEYMAP) -> dict[int, list[int]]:
    """Compile a keymap with libxkbcommon and return the keysyms of each evdev code, by level."""
    xkb = libxkbcommon()
    xkb.xkb_context_new.restype = ctypes.c_void_p
    xkb.xkb_keymap_new_from_string.restype = ctypes.c_void_p
    xkb.xkb_keymap_new_from_string.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_int, ctypes.c_int]
    xkb.xkb_keymap_key_get_syms_by_level.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.POINTER(ctypes.c_uint32)),
    ]
    keymap = xkb.xkb_keymap_new_from_string(xkb.xkb_context_new(0), keymap_text.encode(), 1, 0)
    assert keymap, "libxkbcommon refused the keymap"
    result = {}
    for code in range(1, 248):
        levels = []
        for level in (0, 1):
            syms = ctypes.POINTER(ctypes.c_uint32)()
            count = xkb.xkb_keymap_key_get_syms_by_level(ctypes.c_void_p(keymap), code + 8, 0, level, ctypes.byref(syms))
            levels.append(syms[0] if count else 0)
        result[code] = levels
    return result


def test_the_keymap_gives_every_key_name_its_own_keysym():
    keysyms = xkb_keysyms()
    for i in range(1, 25):
        # F1 is 0xffbe and the function keysyms are consecutive up to F35.
        assert keysyms[resolve_keys([f"f{i}"])[1][0]][0] == 0xFFBD + i, f"f{i}"
    for character, (code, shift) in CHARACTERS.items():
        if character in " \n\t":
            continue
        assert keysyms[code][1 if shift else 0] == ord(character), repr(character)


def test_text_keymaps_give_each_character_its_keysym_on_a_character_key():
    text = "Héllo, мир! 😀\tb\n" + "".join(chr(0x4E00 + i) for i in range(60))
    runs = text_keymaps(text)
    assert "".join(run for run, _ in runs) == text
    assert [len(set(run)) for run, _ in runs] == [len(TEXT_CODES), len(set(text)) - len(TEXT_CODES)]
    for run, text_keymap in runs:
        keysyms = xkb_keysyms(text_keymap.keymap)
        assert set(text_keymap.codes) == set(run)
        for character, code in text_keymap.codes.items():
            keysym = keysyms[code][0]
            if character in "\n\t":
                assert keysym == {"\n": 0xFF0D, "\t": 0xFF09}[character]  # Return and Tab
            else:
                assert chr(libxkbcommon().xkb_keysym_to_utf32(keysym)) == character
    # Keys a person types freely: never Escape (1), Backspace (14), Tab (15), Enter (28) or a modifier.
    assert set(TEXT_CODES) == {code for code, _ in CHARACTERS.values()} - {15, 28, 57}


@pytest.mark.parametrize("text", ["before\0after", "carriage\rreturn", "lone \ud800 surrogate"])
def test_text_with_a_character_that_cannot_be_typed_is_refused_before_any_is_sent(hypr, cursor, text):
    with pytest.raises(ValueError, match="cannot type"):
        hypr.type_text(text, threading.Event())
    cursor.input.use_keymap.assert_not_called()
    cursor.input.tap.assert_not_called()


def test_text_is_typed_on_its_own_keymap_and_the_us_keymap_comes_back(hypr, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    hypr.type_text("ёлка ёж", threading.Event())
    (run, text_keymap), = text_keymaps("ёлка ёж")
    assert cursor.input.use_keymap.call_args_list == [call(text_keymap.keymap), call(KEYMAP)]
    assert [c.args[0] for c in cursor.input.tap.call_args_list] == [text_keymap.codes[ch] for ch in run]
    # Repeated characters share a key.
    assert cursor.input.tap.call_args_list[0] == cursor.input.tap.call_args_list[5]


def test_text_with_many_distinct_characters_takes_a_keymap_per_run(hypr, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    text = "".join(chr(0x4E00 + i) for i in range(len(TEXT_CODES) + 3))
    hypr.type_text(text, threading.Event())
    keymaps = [c.args[0] for c in cursor.input.use_keymap.call_args_list]
    assert keymaps == [text_keymap.keymap for _, text_keymap in text_keymaps(text)] + [KEYMAP]
    assert cursor.input.tap.call_count == len(text)


def test_stopped_typing_ends_between_characters_and_restores_the_us_keymap(hypr, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    stopped = threading.Event()
    cursor.input.tap.side_effect = lambda _code: cursor.input.tap.call_count == 3 and stopped.set()
    hypr.type_text("abcdef", stopped)
    assert cursor.input.tap.call_count == 3
    assert cursor.input.use_keymap.call_args_list[-1] == call(KEYMAP)


def test_failed_typing_says_how_much_was_typed_and_still_restores_the_keymap(hypr, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    cursor.input.tap.side_effect = [None, None, CompositorSilent("no answer")]
    with pytest.raises(RuntimeError, match="no answer. Typed 2 or one more of 5 characters"):
        hypr.type_text("hello", threading.Event())
    assert cursor.input.use_keymap.call_args_list[-1] == call(KEYMAP)
    # A restore that fails too never hides why typing failed.
    cursor.input.tap.side_effect = CompositorSilent("no answer")
    cursor.input.use_keymap.side_effect = [None, RuntimeError("restore failed")]
    with pytest.raises(RuntimeError, match="Typed 0 or one more of 5"):
        hypr.type_text("hello", threading.Event())


def test_the_mouse_watch_polls_between_typed_characters(hypr, link, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    monkeypatch.setattr(config, "TYPE_KEY_GAP_S", 0.05)
    polls: list[int] = []
    poller = threading.Thread(target=lambda: (link.check(), polls.append(cursor.input.tap.call_count)))
    cursor.input.tap.side_effect = lambda _code: cursor.input.tap.call_count == 1 and poller.start()
    hypr.type_text("abc", threading.Event())
    poller.join(1)
    # The poll got the lock after the first character, not after the whole text.
    assert polls == [1]


# Keycodes 10 to 13 of a German-like keymap: 1/!, z/Z, ü/Ü as Unicode keysyms, Return.
X_KEYMAP = [[0, 0], [0, 0], [0x31, 0x21], [0x7A, 0x5A], [0x010000FC, 0xDC], [0xFF0D, 0]]


def test_text_in_an_x11_app_goes_through_the_keys_of_its_own_keymap(link, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    keys = typed_by(X_KEYMAP)
    hypr = desktop.HyprlandDesktop(link, lambda: keys)
    hypr.type_text("zZ1!Ü\n", threading.Event())
    assert cursor.input.tap.call_args_list == [
        call(3, 0), call(3, SHIFT), call(2, 0), call(2, SHIFT), call(4, SHIFT), call(5, 0)
    ]
    assert {c.args[0] for c in cursor.input.use_keymap.call_args_list} == {KEYMAP}


def test_text_an_x11_app_has_no_key_for_is_refused_whole(link, cursor):
    hypr = desktop.HyprlandDesktop(link, lambda: typed_by(X_KEYMAP))
    with pytest.raises(ValueError, match="'М' at index 2.*X11 app"):
        hypr.type_text("z1Мир", threading.Event())
    cursor.input.use_keymap.assert_not_called()
    cursor.input.tap.assert_not_called()


@pytest.mark.parametrize("window", [{}, {"xwayland": False}])
def test_a_native_window_or_none_keeps_the_text_keymap(monkeypatch, window):
    monkeypatch.setattr(ipc, "query", lambda _command: window)
    assert focused_x11_keys() is None


def test_a_shifted_tap_lets_go_of_shift():
    keyboard = VirtualKeyboard.__new__(VirtualKeyboard)
    keyboard.keyboard = Mock()
    keyboard.tap(30, 7, SHIFT)
    assert keyboard.keyboard.method_calls == [
        call.modifiers(SHIFT, 0, 0, 0), call.key(7, 30, 1), call.key(7, 30, 0), call.modifiers(0, 0, 0, 0)
    ]


def test_a_tap_presses_one_key_with_no_modifier():
    keyboard = VirtualKeyboard.__new__(VirtualKeyboard)
    keyboard.keyboard = Mock()
    keyboard.tap(30, 7)
    assert keyboard.keyboard.method_calls == [call.modifiers(0, 0, 0, 0), call.key(7, 30, 1), call.key(7, 30, 0)]


@pytest.mark.parametrize("action", ["click", "drag"])
def test_a_press_whose_sync_fails_is_still_released_and_its_error_kept(hypr, cursor, monkeypatch, action):
    monkeypatch.setattr(config, "DRAG_HOLD_S", 0)
    # The press reached the compositor but its sync timed out; the release fails on the broken connection too.
    cursor.input.button.side_effect = [CompositorSilent("press unanswered"), RuntimeError("unusable")]
    actions = {
        "click": lambda: hypr.click(POINT, "left", 1, threading.Event()),
        "drag": lambda: hypr.drag(POINT, ScreenPoint(100, 100), threading.Event()),
    }
    with pytest.raises(CompositorSilent, match="press unanswered"):
        actions[action]()
    assert cursor.input.button.call_args_list == [call(LEFT, down=True), call(LEFT, down=False)]
    assert hypr.held == set()


def test_the_watch_reports_user_motion_before_it_lets_go_of_the_lock(link, cursor):
    free_during_report: list[bool] = []

    def user(_at):
        grabber = threading.Thread(target=lambda: free_during_report.append(link.lock.acquire(timeout=0.05)))
        grabber.start()
        grabber.join(1)

    cursor.point = ScreenPoint(5, 5)
    link.report(user, threading.Event())
    # No input command could take the lock between the poll and the takeover it reports.
    assert free_during_report == [False]
    stopped = threading.Event()
    stopped.set()
    cursor.point = ScreenPoint(6, 6)
    reported = Mock()
    link.report(reported, stopped)
    reported.assert_not_called()


def test_a_move_stopped_during_its_cursor_query_is_not_sent(hypr, link, cursor):
    stopped = threading.Event()

    def slow_query():
        stopped.set()
        return cursor.point

    link.position = slow_query
    hypr.move(ScreenPoint(90, 90), stopped)
    cursor.input.move.assert_not_called()


def test_a_stopped_pointer_command_sends_only_its_releases(hypr, cursor):
    hypr.apply(MouseCommand(POINT, True, False, 0))
    stopped = threading.Event()
    stopped.set()
    moves = cursor.input.move.call_count
    hypr.apply(MouseCommand(ScreenPoint(80, 80), False, True, 2, stopped))
    assert cursor.input.move.call_count == moves
    assert cursor.input.button.call_args_list == [call(LEFT, down=True), call(LEFT, down=False)]
    cursor.input.scroll.assert_not_called()


def test_a_repeated_character_after_a_full_keymap_shares_its_key():
    text = string.ascii_letters[: len(TEXT_CODES)] + "a" + string.ascii_letters
    runs = text_keymaps(text)
    assert [run for run, _ in runs] == [text[: -5], text[-5:]]
    assert runs[0][1].codes["a"] == TEXT_CODES[0]


def test_a_failed_keymap_restore_is_redone_before_the_next_key_press():
    display = FakeDisplay(answers=True)
    keyboard_input = make_input(display)
    keyboard_input.keymap = KEYMAP
    keyboard_input.keyboard = Mock()
    keyboard_input.keyboard.upload.side_effect = [None, OSError("no space for the keymap"), None]
    try:
        keyboard_input.use_keymap("text keymap")
        with pytest.raises(OSError, match="no space"):
            keyboard_input.use_keymap(KEYMAP)
        keyboard_input.press_keys(["1"])
        assert keyboard_input.keyboard.upload.call_args_list[-1] == call(KEYMAP)
        keyboard_input.keyboard.press.assert_called_once()
        # With the US keymap in place, a press uploads nothing more.
        keyboard_input.press_keys(["2"])
        assert keyboard_input.keyboard.upload.call_count == 3
    finally:
        display.close()


def test_typing_refused_by_a_closed_session_counts_no_maybe(hypr, link, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    cursor.input.tap.side_effect = lambda _code: link.close()
    with pytest.raises(RuntimeError, match="Typed 1 of 3 characters"):
        hypr.type_text("abc", threading.Event())


def test_a_key_press_stopped_while_the_us_keymap_comes_back_sends_no_keys():
    display = FakeDisplay(answers=True)
    keyboard_input = make_input(display)
    keyboard_input.keymap = "text keymap"
    keyboard_input.keyboard = Mock()
    stopped = threading.Event()
    keyboard_input.keyboard.upload.side_effect = lambda _keymap: stopped.set()
    try:
        keyboard_input.press_keys(["enter"], stopped)
        keyboard_input.keyboard.upload.assert_called_once_with(KEYMAP)
        keyboard_input.keyboard.press.assert_not_called()
    finally:
        display.close()


def test_closing_does_not_wait_forever_for_a_stuck_takeover_handler(link, cursor, monkeypatch):
    monkeypatch.setattr(config, "STOP_JOIN_S", 0.1)
    entered, release = threading.Event(), threading.Event()

    def stuck(_at):
        entered.set()
        release.wait(5)

    cursor.point = ScreenPoint(3, 3)
    handler = threading.Thread(target=link.report, args=(stuck, threading.Event()))
    handler.start()
    assert entered.wait(1)
    try:
        start = time.monotonic()
        link.close()
        assert time.monotonic() - start < 2
        assert link.closed
        cursor.input.close.assert_called_once()
    finally:
        release.set()
        handler.join(1)


def test_a_stopped_command_releases_its_button_without_asking_for_the_cursor(hypr, link, cursor):
    hypr.apply(MouseCommand(POINT, True, False, 0))
    stopped = threading.Event()
    stopped.set()
    link.position = Mock(side_effect=TimeoutError("cursor query timed out"))
    hypr.apply(MouseCommand(POINT, False, False, 0, stopped))
    assert cursor.input.button.call_args_list == [call(LEFT, down=True), call(LEFT, down=False)]
    assert hypr.held == set()
    link.position.assert_not_called()


def test_a_failed_restore_after_typing_still_says_how_much_was_typed(hypr, cursor, monkeypatch):
    monkeypatch.setattr(config, "TEXT_KEYMAP_SETTLE_S", 0)
    cursor.input.use_keymap.side_effect = [None, OSError("restore failed")]
    with pytest.raises(RuntimeError, match="cannot put the US keymap back after typing: restore failed. Typed 2 of 2"):
        hypr.type_text("ab", threading.Event())


def test_unchecked_scales_take_the_size_hyprland_rounds(monkeypatch):
    # debug:disable_scale_checks lets 1.23 stand as it is; Hyprland rounds 1920/1.23 to 1561.
    assert ipc.logical_size(1920, 1080, 1.23, checked=False) == (1561, 878)
    assert ipc.logical_size(2560, 1440, 1.33) == (1920, 1080)
    for reply, disabled in [
        ({"option": "debug:disable_scale_checks", "bool": True}, True),
        ({"option": "debug:disable_scale_checks", "int": 1}, True),
        ({"option": "debug:disable_scale_checks", "bool": False}, False),
    ]:
        monkeypatch.setattr(ipc, "query", lambda _command, reply=reply: reply)
        assert ipc.scale_checks_disabled() is disabled
    # An unknown option answers in plain text, which is no JSON.
    monkeypatch.setattr(ipc, "query", Mock(side_effect=ValueError("no such option")))
    assert ipc.scale_checks_disabled() is False
