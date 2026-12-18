import threading

import pytest

from dexter_client import mouse
from dexter_client.actions import Click, Controls, Drag, Key, Move, Pointer, Scroll, Type, Wait
from dexter_client.errors import SessionEnded
from dexter_client.events import BatchStatus
from dexter_client.feedback import FeedbackDesktop, action_feedback
from dexter_client.player import Player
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


class Indicator:
    def __init__(self):
        self.events = []

    def notice(self, action, point, detail):
        self.events.append(("notice", getattr(action, "tool", action), point))

    def pause(self):
        self.events.append(("pause",))

    def show(self, tool, point):
        self.events.append((tool, point))

    def hide(self, *, immediately):
        self.events.append(("hide", immediately))

    def close(self):
        self.events.append(("close",))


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
    indicator = Indicator()
    desktop = FeedbackDesktop(raw, smooth=True, indicator=indicator)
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
    assert indicator.events[-1] == ("hide", True)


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


def test_player_announces_each_step_once_even_when_smoothing_scroll():
    raw = FakeDesktop()
    indicator = Indicator()
    desktop = FeedbackDesktop(raw, smooth=True, indicator=indicator)
    thin = FakeThin(desktop, [])
    thin.ready()
    player = Player(Controls(thin, desktop), SessionEnded, lambda error: None, settle_s=0)
    try:
        batch = player.submit([Scroll(TARGET, -2), Type("private"), Key(["a"]), Wait(0), Pointer("private", 1)])
        assert batch.wait().status is BatchStatus.COMPLETE
    finally:
        player.shutdown(5)
        desktop.close_feedback()
    assert raw.events[0][0] == "move"
    assert raw.events[0][1] != TARGET
    assert [ev for ev in raw.events if ev[0] == "apply"] == [("apply", MouseCommand(TARGET, False, False, -2))]
    notices = [ev for ev in indicator.events if ev[0] == "notice"]
    assert [ev[1] for ev in notices] == ["scroll", "type", "key", "wait", "pointer"]
    assert notices[0][2] == TARGET
    assert indicator.events.index(("pause",)) < indicator.events.index(notices[-1])
    assert "private" not in repr(indicator.events)
    assert indicator.events.count(("hide", False)) == 5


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


def test_a_failed_action_hides_feedback_and_restores_passthrough():
    raw = FakeDesktop()
    indicator = Indicator()
    desktop = FeedbackDesktop(raw, smooth=True, indicator=indicator)
    with pytest.raises(OSError, match="lost"), action_feedback(desktop, "scroll", threading.Event()):
        raise OSError("lost")
    command = MouseCommand(TARGET, True, False, 2)
    desktop.apply(command)
    assert raw.events == [("apply", command)]
    assert indicator.events[-1] == ("hide", True)


def test_model_indicator_emits_only_commanded_positions_and_no_extra_mouse_input():
    raw = FakeDesktop()
    indicator = Indicator()
    desktop = FeedbackDesktop(raw, smooth=True, indicator=indicator, indicate_model=True)
    command = MouseCommand(TARGET, True, False, 0)
    with action_feedback(desktop, "pointer", threading.Event()):
        desktop.apply(command)
    assert raw.events == [("apply", command)]
    assert ("pointer", TARGET) in indicator.events

def test_deferred_model_notice_records_the_press_without_overlaying_the_model_input():
    raw, indicator = FakeDesktop(), Indicator()
    desktop = FeedbackDesktop(raw, smooth=True, indicator=indicator)
    with action_feedback(desktop, Pointer('Click "Save"', 1), threading.Event()):
        desktop.apply(MouseCommand(TARGET, True, False, 0))
        desktop.apply(MouseCommand(ScreenPoint(692, 434), True, False, 0))
        assert indicator.events == [("pause",)]
    assert indicator.events == [("pause",), ("notice", "pointer", TARGET), ("hide", False)]
