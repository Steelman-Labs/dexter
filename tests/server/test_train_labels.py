import pytest
import torch
from dexter_train.labels import (
    gesture_from_rows,
    pointer_target,
    predicted_scroll_to_wire,
    predicted_to_wire,
)

from dexter_model.episode import ActionDim, StepGesture
from dexter_model.policy import decode_step_buttons


def rows_for(gesture, held, n_rows=4):
    buttons = decode_step_buttons(
        torch.tensor([gesture]), torch.tensor([held]), n_rows
    )[0]
    wire = torch.cat(
        [predicted_to_wire(buttons[:, :2]), predicted_scroll_to_wire(buttons[:, 2:3])],
        dim=-1,
    )
    cursor = torch.full((n_rows, 2), 0.5)
    return torch.cat([cursor, wire], dim=-1)


def test_pointer_target_is_the_last_cursor_position():
    rows = torch.zeros(4, 5)
    rows[:, :2] = torch.tensor([[0.1, 0.2], [0.3, 0.4], [0.5, 0.6], [0.7, 0.8]])
    assert pointer_target(rows).allclose(torch.tensor([0.7, 0.8]))


def test_pointer_target_rejects_empty_rows():
    with pytest.raises(ValueError, match="at least 1"):
        pointer_target(torch.zeros(0, 5))


def test_click_gesture_round_trips_through_the_decoder():
    rows = rows_for(StepGesture.CLICK, held=False)
    assert gesture_from_rows(rows, held=False) == StepGesture.CLICK


def test_hold_gesture_round_trips_through_the_decoder():
    rows = rows_for(StepGesture.HOLD, held=False)
    assert gesture_from_rows(rows, held=False) == StepGesture.HOLD


def test_up_gesture_needs_a_held_start():
    rows = rows_for(StepGesture.UP, held=True)
    assert gesture_from_rows(rows, held=True) == StepGesture.UP


def test_right_click_gesture_round_trips():
    rows = rows_for(StepGesture.RIGHT_CLICK, held=False)
    assert gesture_from_rows(rows, held=False) == StepGesture.RIGHT_CLICK


def test_scroll_gestures_round_trip():
    for gesture in (StepGesture.SCROLL_UP, StepGesture.SCROLL_DOWN):
        rows = rows_for(gesture, held=False)
        assert gesture_from_rows(rows, held=False) == gesture


def test_no_matching_gesture_raises():
    rows = torch.zeros(4, 5)
    rows[:, ActionDim.CLICK_LEFT] = 1.0
    rows[:, ActionDim.CLICK_RIGHT] = 1.0
    with pytest.raises(ValueError, match="no gesture"):
        gesture_from_rows(rows, held=False)
