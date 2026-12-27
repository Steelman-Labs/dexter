from threading import Event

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
