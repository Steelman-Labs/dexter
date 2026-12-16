from unittest.mock import Mock

import pytest

from dexter_mcp.pointer import ViewGuard
from vla_client.screen import MouseCommand, ScreenPoint
from vla_client.session import Refused
from vla_protocol import Rect


@pytest.mark.parametrize("left,right,ticks", [(True, False, 0), (False, True, 0), (False, False, -1)])
def test_guard_checks_input_before_dispatch_even_when_model_crop_is_bigger(left, right, ticks):
    events = []
    mouse = Mock()
    guard = ViewGuard(Rect(-10, 5, 20, 10), mouse, events)
    guard.apply(MouseCommand(ScreenPoint(10, 5), False, False, 0))
    with pytest.raises(Refused, match="outside view"):
        guard.apply(MouseCommand(ScreenPoint(10, 5), left, right, ticks))
    assert mouse.apply.call_count == 1
    assert not events
    guard.apply(MouseCommand(ScreenPoint(-10, 5), left, right, ticks))
    guard.apply(MouseCommand(ScreenPoint(-9, 6), left, right, 0))
    assert len(events) == 1
    assert "screen point (-10, 5)" in events[0]
