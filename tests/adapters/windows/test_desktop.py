import ctypes
import sys
from threading import Event

import numpy as np
import pytest

if sys.platform != "win32":
    pytest.skip("the Windows desktop runs on Windows", allow_module_level=True)

from dexter_adapter_windows import desktop as desktop_module
from dexter_adapter_windows import win32
from dexter_adapter_windows.config import INJECTED_MARKER
from dexter_adapter_windows.desktop import Layout, Monitor, Pointer, WindowsDesktop, absolute_axis, read_layout
from dexter_client.mouse import DRAG_STEPS
from vla_client.screen import InputSurface, MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect

SCALES = (1.0, 1.25, 1.5, 1.75, 2.0, 2.25, 3.0)
PRIMARY = Monitor(1, Rect(0, 0, 3840, 2560), 2.0, True)
LEFT = Monitor(2, Rect(-1920, 0, 1920, 1080), 1.0, False)
LAYOUT = Layout((PRIMARY, LEFT))
MOVE = win32.MOUSEEVENTF_MOVE | win32.MOUSEEVENTF_ABSOLUTE | win32.MOUSEEVENTF_VIRTUALDESK


@pytest.mark.parametrize("scale", SCALES)
def test_every_point_maps_to_a_pixel_inside_it_and_back(scale):
    monitor = Monitor(1, Rect(0, 0, 3840, 2160), scale, True)
    points = monitor.points
    for x in range(points.w):
        physical_x, _ = monitor.to_physical(ScreenPoint(x, 0))
        assert 0 <= physical_x < monitor.physical.w
        assert monitor.to_point(physical_x, 0).x == x


@pytest.mark.parametrize("scale", SCALES)
def test_the_monitor_edges_map_to_the_display_edges_so_a_maximized_window_fits(scale):
    monitor = Monitor(1, Rect(0, 0, 3840, 2160), scale, True)
    assert monitor.rect_to_points(monitor.physical) == monitor.points
    work_area = Rect(0, 0, 3840, 2160 - 96)
    fitted = monitor.rect_to_points(work_area)
    assert (fitted.x, fitted.y, fitted.w) == (0, 0, monitor.points.w)
    assert fitted.h <= monitor.points.h


def test_each_display_keeps_its_own_scale_and_its_physical_origin():
    assert LAYOUT.displays == (Rect(0, 0, 1920, 1280), Rect(-1920, 0, 1920, 1080))
    assert LAYOUT.to_physical(ScreenPoint(100, 50)) == (201, 101)
    assert LAYOUT.to_physical(ScreenPoint(-1000, 50)) == (-1000, 50)
    assert LAYOUT.to_point(-1000, 50) == ScreenPoint(-1000, 50)
    assert LAYOUT.to_point(201, 101) == ScreenPoint(100, 50)


def test_a_window_maps_with_the_display_it_mostly_covers():
    assert LAYOUT.rect_to_points(Rect(200, 100, 1000, 800)) == Rect(100, 50, 500, 400)
    assert LAYOUT.rect_to_points(Rect(-1900, 10, 1000, 800)) == Rect(-1900, 10, 1000, 800)
    assert LAYOUT.rect_to_points(Rect(-9000, 0, 100, 100)) is None


def test_a_point_off_every_display_belongs_to_the_nearest_one():
    assert LAYOUT.at_point(ScreenPoint(5000, 10)) == PRIMARY
    assert LAYOUT.at_point(ScreenPoint(-5000, 10)) == LEFT


@pytest.mark.parametrize("span", [1024, 1920, 3840, 11520, 2560 + 1920, 7680 + 3840 + 1366])
def test_the_absolute_coordinate_lands_on_the_same_pixel_after_windows_scales_it_back(span):
    offsets = np.arange(span)
    encoded = np.array([absolute_axis(int(offset), span) for offset in offsets])
    assert (encoded >= 0).all()
    assert (encoded < win32.ABSOLUTE_SPAN).all()
    assert ((encoded * span) >> 16 == offsets).all()


def test_the_real_layout_lists_the_primary_display_first():
    layout = read_layout()
    assert layout.monitors
    assert layout.monitors[0].primary
    assert all(monitor.scale >= 1.0 for monitor in layout.monitors)


class Recorded:
    def __init__(self) -> None:
        self.batches: list[list[tuple[int, int, int, int, int]]] = []

    def __call__(self, inputs) -> None:
        self.batches.append(
            [(e.type, e.union.mi.dwFlags, e.union.mi.dx, e.union.mi.dy, e.union.mi.mouseData) for e in inputs]
        )
        assert all(e.union.mi.dwExtraInfo == INJECTED_MARKER for e in inputs)

    def flags(self) -> list[int]:
        return [flags for batch in self.batches for _, flags, *_ in batch]


def pointer(sent: Recorded, lines: int = 3) -> Pointer:
    return Pointer(lambda: LAYOUT, sent, lambda: lines)


def test_a_move_is_one_absolute_event_on_the_virtual_desktop():
    sent = Recorded()
    pointer(sent).move(ScreenPoint(100, 50))
    [[(kind, flags, dx, dy, _)]] = sent.batches
    virtual = LAYOUT.virtual
    assert (kind, flags) == (win32.INPUT_MOUSE, MOVE)
    assert ((dx * virtual.w) >> 16, (dy * virtual.h) >> 16) == (201 - virtual.x, 101 - virtual.y)


def test_a_double_click_is_one_batch_so_windows_times_it_as_a_double_click():
    sent = Recorded()
    pointer(sent).clicks(ScreenPoint(10, 10), "left", 2)
    down, up = MOVE | win32.MOUSEEVENTF_LEFTDOWN, MOVE | win32.MOUSEEVENTF_LEFTUP
    assert len(sent.batches) == 1
    assert sent.flags() == [MOVE, down, up, down, up]


@pytest.mark.parametrize(("ticks", "lines", "data"), [(1, 3, 144), (-2, 3, -288), (3, 1, 1296), (1, 6, 72)])
def test_a_notch_moves_a_chrome_page_120_pixels_at_any_lines_per_click_setting(ticks, lines, data):
    sent = Recorded()
    pointer(sent, lines).scroll(ScreenPoint(10, 10), ticks)
    [[move, (_, flags, _, _, raw)]] = sent.batches
    assert move[1] == MOVE
    assert flags == win32.MOUSEEVENTF_WHEEL
    assert ctypes.c_int32(raw).value == data


def test_a_failed_wheel_setting_read_is_an_error_not_a_guess(monkeypatch):
    monkeypatch.setattr(win32.user32, "SystemParametersInfoW", lambda *_arguments: 0)
    with pytest.raises(OSError, match="SystemParametersInfoW failed"):
        desktop_module.wheel_lines()


@pytest.mark.parametrize("setting", [0, win32.WHEEL_PAGESCROLL], ids=["no lines", "one screen"])
def test_a_wheel_setting_that_counts_no_lines_is_refused(monkeypatch, setting):
    def read_setting(_action, _parameter, lines, _flags) -> int:
        lines._obj.value = setting
        return 1

    monkeypatch.setattr(win32.user32, "SystemParametersInfoW", read_setting)
    with pytest.raises(desktop_module.WheelSettingUnsupported, match="scroll multiple lines at a time"):
        desktop_module.wheel_lines()


class FakeKeyboard:
    def __init__(self) -> None:
        self.released = 0

    def release_held(self) -> None:
        self.released += 1


def test_the_desktop_sends_button_edges_and_releases_what_it_holds():
    sent = Recorded()
    keys = FakeKeyboard()
    desktop = WindowsDesktop(pointer(sent), keys, lambda: LAYOUT)
    desktop.apply(MouseCommand(ScreenPoint(10, 10), True, False, 0))
    desktop.apply(MouseCommand(ScreenPoint(20, 10), True, False, 0))
    desktop.release_all()
    left_down, left_up = MOVE | win32.MOUSEEVENTF_LEFTDOWN, MOVE | win32.MOUSEEVENTF_LEFTUP
    assert sent.flags() == [MOVE, left_down, MOVE, left_up]
    assert sent.batches[-1][0][2:4] == sent.batches[-2][0][2:4]
    assert keys.released == 1
    assert desktop.display_rects() == LAYOUT.displays


class FakePointer:
    def __init__(self, fail_on_move: int | None = None, on_move=None) -> None:
        self.calls: list[tuple] = []
        self.fail_on_move = fail_on_move
        self.on_move = on_move

    def move(self, point: ScreenPoint) -> None:
        self.calls.append(("move", point))
        moves = sum(call[0] == "move" for call in self.calls)
        if self.on_move is not None:
            self.on_move(moves)
        if self.fail_on_move == moves:
            raise OSError("SendInput failed")

    def press(self, point: ScreenPoint, button: str, down: bool) -> None:
        self.calls.append(("press", point, button, down))

    def clicks(self, point: ScreenPoint, button: str, count: int) -> None:
        self.calls.append(("clicks", point, button, count))


def desktop_with(pointer: FakePointer) -> WindowsDesktop:
    return WindowsDesktop(pointer, FakeKeyboard(), lambda: LAYOUT)


def test_the_windows_desktop_satisfies_the_desktop_contract():
    assert isinstance(desktop_with(FakePointer()), InputSurface)


def test_a_click_count_out_of_range_sends_nothing():
    pointer = FakePointer()
    for count in (0, 4):
        with pytest.raises(ValueError, match="between 1 and 3"):
            desktop_with(pointer).click(ScreenPoint(1, 2), "left", count, Event())
    assert pointer.calls == []


def test_a_multi_click_is_one_atomic_send():
    pointer = FakePointer()
    desktop = desktop_with(pointer)
    desktop.click(ScreenPoint(1, 2), "right", 3, Event())
    assert desktop.commanded_point() == ScreenPoint(1, 2)
    assert pointer.calls == [("clicks", ScreenPoint(1, 2), "right", 3)]


def test_a_stopped_click_or_move_sends_nothing():
    pointer = FakePointer()
    desktop = desktop_with(pointer)
    stopped = Event()
    stopped.set()
    desktop.click(ScreenPoint(1, 2), "left", 1, stopped)
    desktop.move(ScreenPoint(3, 4), stopped)
    desktop.drag(ScreenPoint(0, 0), ScreenPoint(10, 10), stopped)
    assert pointer.calls == []


def test_a_move_goes_to_the_point():
    pointer = FakePointer()
    desktop_with(pointer).move(ScreenPoint(3, 4), Event())
    assert pointer.calls == [("move", ScreenPoint(3, 4))]


def test_a_drag_holds_the_left_button_along_the_path_and_lets_go_at_the_end():
    pointer = FakePointer()
    desktop_with(pointer).drag(ScreenPoint(0, 0), ScreenPoint(100, 40), Event())
    assert pointer.calls[:2] == [("move", ScreenPoint(0, 0)), ("press", ScreenPoint(0, 0), "left", True)]
    assert [call[0] for call in pointer.calls[2:-1]] == ["move"] * DRAG_STEPS
    assert pointer.calls[-1] == ("press", ScreenPoint(100, 40), "left", False)


def test_a_drag_lets_go_of_the_button_where_the_last_move_landed_when_a_move_fails():
    pointer = FakePointer(fail_on_move=3)
    with pytest.raises(OSError, match="SendInput failed"):
        desktop_with(pointer).drag(ScreenPoint(0, 0), ScreenPoint(100, 40), Event())
    landed = pointer.calls[-3][1]
    assert pointer.calls[-1] == ("press", landed, "left", False)


def test_a_drag_stopped_midway_lets_go_at_its_last_position():
    stopped = Event()
    pointer = FakePointer(on_move=lambda moves: stopped.set() if moves == 6 else None)
    desktop_with(pointer).drag(ScreenPoint(0, 0), ScreenPoint(100, 40), stopped)
    moves = [call for call in pointer.calls if call[0] == "move"]
    assert 2 <= len(moves) < DRAG_STEPS
    assert pointer.calls[-1] == ("press", moves[-1][1], "left", False)
    assert sum(call[0] == "press" for call in pointer.calls) == 2


def test_a_drag_that_fails_before_the_button_goes_down_releases_nothing():
    pointer = FakePointer(fail_on_move=1)
    with pytest.raises(OSError, match="SendInput failed"):
        desktop_with(pointer).drag(ScreenPoint(0, 0), ScreenPoint(100, 40), Event())
    assert pointer.calls == [("move", ScreenPoint(0, 0))]


def test_windows_are_mapped_through_the_display_layout_and_sorted_by_size(monkeypatch):
    frames = {
        1: Rect(200, 100, 1000, 800),
        2: Rect(-1900, 10, 600, 500),
        3: Rect(0, 0, 50, 50),
        4: Rect(-9000, 0, 400, 400),
        5: Rect(0, 0, 800, 800),
    }
    monkeypatch.setattr(desktop_module, "top_level_windows", lambda: list(frames))
    monkeypatch.setattr(desktop_module, "app_window", lambda handle: handle != 5)
    monkeypatch.setattr(desktop_module, "frame_bounds", lambda handle: frames[handle])
    monkeypatch.setattr(desktop_module, "process_name", lambda handle: f"app{handle}")
    monkeypatch.setattr(desktop_module, "window_text", lambda handle: f"title{handle}")
    windows = desktop_with(FakePointer()).list_windows()
    assert windows == (
        WindowInfo(2, "app2", "title2", Rect(-1900, 10, 600, 500)),
        WindowInfo(1, "app1", "title1", Rect(100, 50, 500, 400)),
    )
