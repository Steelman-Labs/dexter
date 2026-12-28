from threading import Event

import pytest

from dexter_client.mouse import DRAG_STEPS, ButtonChange, ClickRun, PointerInput, drag_path
from vla_client.config import DOUBLE_CLICK_PX, DOUBLE_CLICK_S
from vla_client.screen import MouseCommand, ScreenPoint


def test_drag_path_ends_at_the_target_in_equal_steps():
    path = drag_path(ScreenPoint(0, 0), ScreenPoint(200, 100))
    assert len(path) == DRAG_STEPS
    assert path[0] == ScreenPoint(10, 5)
    assert path[-1] == ScreenPoint(200, 100)


def test_drag_path_to_the_same_point_stays_there():
    assert set(drag_path(ScreenPoint(5, 5), ScreenPoint(5, 5))) == {ScreenPoint(5, 5)}


class RecordingPointer(PointerInput):
    def __init__(self):
        super().__init__(drag_hold_s=0, drag_step_s=0)
        self.events = []

    def send_motion(self, point):
        self.events.append(point)

    def send_button(self, change):
        self.events.append(change)

    def scroll(self, ticks):
        self.events.append(ticks)

    def send_clicks(self, at, button, count, stopped):
        raise AssertionError("unexpected native click")


def test_model_moves_before_edges_and_scroll_without_repeating_held_buttons():
    pointer = RecordingPointer()
    point = ScreenPoint(10, 10)
    pointer.apply(MouseCommand(point, True, True, -1))
    pointer.apply(MouseCommand(point, True, False, 0))
    pointer.release_buttons()
    assert pointer.events == [
        point,
        ButtonChange("left", True, 1, False),
        ButtonChange("right", True, 1, False),
        -1,
        point,
        ButtonChange("right", False, 1, False),
        ButtonChange("left", False, 1, True),
    ]


def test_double_click_includes_the_time_and_distance_boundaries():
    run = ClickRun("left", ScreenPoint(0, 0), 0, 1)
    edge = ScreenPoint(DOUBLE_CLICK_PX, 0)
    assert run.continues("left", edge, DOUBLE_CLICK_S)
    assert not run.continues("right", edge, DOUBLE_CLICK_S)
    assert not run.continues("left", ScreenPoint(DOUBLE_CLICK_PX + 1, 0), DOUBLE_CLICK_S)
    assert not run.continues("left", edge, DOUBLE_CLICK_S + 1)


def test_drag_breaks_a_run_of_model_clicks():
    pointer = RecordingPointer()
    point = ScreenPoint(10, 10)
    pointer.apply(MouseCommand(point, True, False, 0))
    pointer.apply(MouseCommand(point, False, False, 0))
    pointer.drag(point, point, Event())
    pointer.apply(MouseCommand(point, True, False, 0))
    assert pointer.events[-1] == ButtonChange("left", True, 1, False)


def test_cleanup_releases_the_most_recent_press_first():
    pointer = RecordingPointer()
    pointer.apply(MouseCommand(ScreenPoint(10, 10), True, True, 0))
    pointer.release_buttons()
    assert pointer.events[-2:] == [ButtonChange("right", False, 1, True), ButtonChange("left", False, 1, True)]


def test_drag_cannot_press_left_again_while_held():
    pointer = RecordingPointer()
    point = ScreenPoint(10, 10)
    pointer.apply(MouseCommand(point, True, False, 0))
    with pytest.raises(ValueError, match="held"):
        pointer.drag(point, point, Event())
    assert pointer.events == [point, ButtonChange("left", True, 1, False)]


def test_drag_cleanup_and_session_close_release_each_press_only_once():
    pointer = RecordingPointer()

    class CloseDuringHold(Event):
        def wait(self, timeout=None):
            pointer.release_buttons()
            self.set()
            return True

    start = ScreenPoint(10, 10)
    pointer.drag(start, ScreenPoint(200, 100), CloseDuringHold())
    assert pointer.events == [start, ButtonChange("left", True, 1, False), ButtonChange("left", False, 1, True)]


def test_cancel_during_click_hold_always_lifts_and_prevents_second_click():
    pointer = RecordingPointer()
    pointer.click_hold_s = 0.05
    stopped = Event()
    waits = []

    def cancel(delay):
        waits.append(delay)
        stopped.set()
        return True

    stopped.wait = cancel
    PointerInput.send_clicks(pointer, ScreenPoint(1, 2), 'left', 2, stopped)
    assert waits == [pointer.click_hold_s]
    assert pointer.events[1:] == [ButtonChange('left', True, 1, False), ButtonChange('left', False, 1, True)]


def test_uncertain_button_down_attempts_release_before_returning():
    class LostReply(RecordingPointer):
        def send_button(self, change):
            super().send_button(change)
            if change.down:
                raise OSError('button acknowledgement lost')

    pointer = LostReply()
    with pytest.raises(OSError, match='acknowledgement'):
        pointer.apply(MouseCommand(ScreenPoint(10, 10), True, False, 0))
    assert pointer.events[1:] == [ButtonChange('left', True, 1, False), ButtonChange('left', False, 1, True)]
    pointer.release_buttons()
    assert not pointer.held_buttons
    assert len(pointer.events) == 3
