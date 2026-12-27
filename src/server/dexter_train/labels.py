import logging

import torch
from torch import Tensor

from dexter_model.episode import ActionDim, StepGesture
from dexter_model.policy import decode_step_buttons

log = logging.getLogger(__name__)

SCROLL_THRESHOLD = 0.5
ROWS_NDIM = 2
SCROLL_WIRE_UP = 1.0
SCROLL_WIRE_DOWN = -1.0
SCROLL_MODEL_UP = 0.5
SCROLL_MODEL_DOWN = -2.5


def pointer_target(rows: Tensor) -> Tensor:
    if (
        rows.ndim != ROWS_NDIM
        or rows.shape[0] < 1
        or rows.shape[1] <= ActionDim.Y
    ):
        raise ValueError(
            f"action rows need at least 1 row of (n, {len(ActionDim)}), got {tuple(rows.shape)}"
        )
    return rows[-1, : int(ActionDim.Y) + 1].float()


def predicted_to_wire(buttons: Tensor) -> Tensor:
    return (buttons + 1.0) * 0.5


def predicted_scroll_to_wire(model_values: Tensor) -> Tensor:
    wire = torch.zeros_like(model_values)
    wire = torch.where(model_values > SCROLL_MODEL_UP, torch.ones_like(wire), wire)
    wire = torch.where(model_values < SCROLL_MODEL_DOWN, -torch.ones_like(wire), wire)
    return wire


def gesture_from_rows(rows: Tensor, *, held: bool) -> StepGesture:
    if (
        rows.ndim != ROWS_NDIM
        or rows.shape[0] < 1
        or rows.shape[1] <= ActionDim.SCROLL_V
    ):
        raise ValueError(
            f"action rows need at least 1 row of (n, {len(ActionDim)}), got {tuple(rows.shape)}"
        )
    held_tensor = torch.tensor([held])
    for gesture in StepGesture:
        predicted = decode_step_buttons(
            torch.tensor([int(gesture)]), held_tensor, rows.shape[0]
        )[0]
        left = (rows[:, ActionDim.CLICK_LEFT] > SCROLL_THRESHOLD) == (
            predicted[:, 0] > 0
        )
        right = (rows[:, ActionDim.CLICK_RIGHT] > SCROLL_THRESHOLD) == (
            predicted[:, 1] > 0
        )
        scroll = (
            rows[:, ActionDim.SCROLL_V] - predicted_scroll_to_wire(predicted[:, 2])
        ).abs() <= SCROLL_THRESHOLD
        if bool(left.all() and right.all() and scroll.all()):
            log.debug("rows match gesture %s", gesture.name)
            return gesture
    raise ValueError("no gesture matches the action rows")
