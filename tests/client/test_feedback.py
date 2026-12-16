import threading

import pytest

from dexter_client import mouse
from dexter_client.actions import Click, Controls, Drag, Move, Scroll
from dexter_client.feedback import FeedbackDesktop, action_feedback
from tests.client.fake_desktop import FakeDesktop
from tests.client.fake_thin import FakeThin
from vla_client.screen import Desktop, MouseCommand, ScreenPoint
from vla_protocol import Rect

TARGET = ScreenPoint(680, 420)


class Clock(threading.Event):
    elapsed = 0.0

    def wait(self, timeout=None):
        self.elapsed += timeout
        return self.is_set()

    def monotonic(self):
        return self.elapsed


@pytest.mark.parametrize("dragging", [False, True])
def test_motion_eases_in_and_out_and_stops_exactly_on_target(monkeypatch, dragging):
    clock = Clock()
    monkeypatch.setattr(mouse, "time", clock)
    start = ScreenPoint(2500, -1000)
    path = list(mouse.motion_path(start, TARGET, clock, dragging=dragging))
    assert clock.elapsed == pytest.approx(mouse.MAX_DRAG_S if dragging else mouse.MAX_MOVE_S)
    assert len(set(path)) == len(path)
    assert path[-1] == TARGET
    dx = [a.x - b.x for a, b in zip([start, *path[:-1]], path, strict=True)]
    assert min(dx) > 0
    assert max(dx[0], dx[-1]) < dx[len(dx) // 2]
    assert not list(mouse.motion_path(start, start, clock))


def test_motion_skips_missed_deadlines_instead_of_sending_a_burst(monkeypatch):
    clock = Clock()
    monkeypatch.setattr(mouse, "time", clock)
    path = mouse.motion_path(ScreenPoint(0, 0), TARGET, clock)
    assert next(path) != TARGET
    clock.elapsed += 0.5
    assert list(path) == [TARGET]


def test_the_decorator_preserves_the_protocol_and_extra_methods():
    raw = FakeDesktop()
    raw.paste_terminal = object()
    desktop = FeedbackDesktop(raw, smooth=True)
    assert isinstance(desktop, Desktop)
    assert desktop.paste_terminal is raw.paste_terminal


@pytest.mark.parametrize("action", [Move(TARGET), Click(TARGET), Drag(TARGET, ScreenPoint(10, 10)), Scroll(TARGET, 3)])
def test_stopping_during_the_approach_never_clicks_scrolls_or_jumps_to_the_end(action):
    raw = FakeDesktop()
    desktop = FeedbackDesktop(raw, smooth=True)
    stopped = threading.Event()
    move = raw.move

    def cancel_after_one(point, event):
        move(point, event)
        event.set()

    raw.move = cancel_after_one
    with action_feedback(desktop, action.tool, stopped):
        action.run(Controls(FakeThin(desktop, []), desktop), stopped)
    assert raw.events == [("move", raw.where)]
    assert raw.where != TARGET


def test_approach_skips_unshared_space_and_monitor_gaps():
    raw = FakeDesktop()
    raw.where = ScreenPoint(-200, 200)
    displays = (Rect(0, 0, 250, 500), Rect(500, 0, 250, 500))
    desktop = FeedbackDesktop(raw, smooth=True, displays=displays)
    desktop.move(TARGET, threading.Event())
    assert len(raw.events) > 1
    assert all(0 <= p.x < 250 or 500 <= p.x < 750 for _, p in raw.events)
    assert raw.where == TARGET


def test_missing_cursor_is_optional_but_transport_failures_are_fatal(monkeypatch):
    raw = FakeDesktop()
    desktop = FeedbackDesktop(raw, smooth=True)

    def unavailable():
        raise mouse.CursorUnavailable

    def failed():
        raise RuntimeError("link failed")

    monkeypatch.setattr(raw, "position", unavailable)
    desktop.move(TARGET, threading.Event())
    assert raw.events == [("move", TARGET)]
    monkeypatch.setattr(raw, "position", failed)
    with pytest.raises(RuntimeError, match="link failed"):
        desktop.click(TARGET, "left", 1, threading.Event())
    assert raw.events == [("move", TARGET)]


def test_a_timed_vla_command_passes_through_even_while_another_thread_has_a_raw_scroll():
    raw = FakeDesktop()
    desktop = FeedbackDesktop(raw, smooth=True)
    command = MouseCommand(TARGET, True, False, 2)
    with action_feedback(desktop, "scroll", threading.Event()):
        thread = threading.Thread(target=desktop.apply, args=(command,))
        thread.start()
        thread.join(2)
    with action_feedback(desktop, "pointer", threading.Event()):
        desktop.apply(command)
    assert raw.events == [("apply", command)] * 2
