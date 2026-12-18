import base64
import io
from unittest.mock import Mock

import anyio
import pytest
from PIL import Image

from tests.mcp.support import images_of, text_of
from vla_client.screen import ScreenPoint
from vla_client.session import Refused
from vla_protocol import Rect


def act(tools, **args):
    return text_of(anyio.run(tools.call, "act", {"wait_s": 0, **args}))


def test_window_targets_and_relative_views_use_the_last_returned_frame(tools, thin_factory, adapter):
    target = dict(
        id=7,
        uuid="{notes}",
        cls="Editor",
        title="Notes",
        active=True,
        minimized=False,
        client=dict(x=10, y=20, w=600, h=400),
        available=True,
    )
    adapter.resolve_window = Mock(return_value=target)
    adapter.focus_window = Mock(return_value=target)
    adapter.window_details = Mock(return_value=[target])
    adapter.output_details = Mock(return_value=[])
    adapter.check_window = Mock()
    first = act(tools, window="class:Editor", inspect=True)
    assert "1280x853 pixels showing 600x400 at (10, 20)" in first
    assert "{notes}" in first
    adapter.focus_window.assert_called_once()
    thin = thin_factory.made[0]
    thin.ready()
    act(
        tools,
        wait_s=3,
        actions=[
            {
                "tool": "pointer",
                "id": "p",
                "instruction": "Click Save",
                "view": {"relative_to": "frame", "x": 0, "y": 0, "w": 640, "h": 853},
            },
            {"tool": "type", "id": "q", "text": "bread"},
        ],
    )
    tools.run.batch.wait()
    assert any("Rect(x=10, y=20, w=300, h=400)" in call for call in thin.calls)
    assert thin.calls[-1] == "type:bread"


def test_invalid_or_unavailable_target_never_sends_input(tools, thin_factory):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    with pytest.raises((Refused, ValueError)):
        act(tools, window="other", actions=[{"id": "send", "tool": "key", "keys": ["enter"]}])
    with pytest.raises((Refused, ValueError)):
        act(
            tools,
            actions=[
                {
                    "tool": "pointer",
                    "id": "p",
                    "instruction": "Click it",
                    "view": {"relative_to": "frame", "x": 0, "y": 0, "w": 20000, "h": 100},
                }
            ],
        )
    assert thin.calls == ["open"]


def test_window_commands_invalidate_old_frame_and_require_idle(tools, thin_factory, adapter):
    target = {"id": 7, "uuid": "{notes}"}
    adapter.focus_window = Mock(return_value=target)
    adapter.move_window = Mock(return_value=target)
    adapter.resolve_window = Mock(return_value=target)
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    req = {"op": "move", "target": 7, "rect": {"x": 1, "y": 2, "w": 600, "h": 400}}
    act(tools, window=req)
    adapter.move_window.assert_called_once_with(7, Rect(1, 2, 600, 400))
    thin.block_play = True
    act(tools, actions=[{"tool": "pointer", "id": "p", "instruction": "Click it"}])
    assert thin.play_started.wait(2)
    with pytest.raises(Refused, match="batch"):
        act(tools, window=req)
    act(tools, stop=True)


def test_reply_size_and_pixel_mapping_agree_after_a_width_limit(tools, thin_factory, desktop):
    reply = anyio.run(tools.call, "act", {"watch": 7, "wait_s": 0, "max_width": 300})
    assert "300x200 pixels showing 600x400 at (10, 20)" in text_of(reply)
    with Image.open(io.BytesIO(base64.b64decode(images_of(reply)[0].data))) as image:
        assert image.size == (300, 200)
    thin_factory.made[0].ready()
    act(tools, wait_s=2, actions=[{"id": "p", "tool": "click", "x": 150, "y": 100}])
    tools.run.batch.wait()
    assert ("move", ScreenPoint(310, 220)) in desktop.events


def test_window_geometry_change_rejects_coordinates_before_the_first_action(tools, thin_factory, desktop, monkeypatch):
    act(tools, watch=7)
    thin_factory.made[0].ready()
    monkeypatch.setattr(tools.run.session, "view_rect", lambda view: Rect(90, 20, 600, 400))
    with pytest.raises(Refused, match="moved"):
        act(tools, actions=[{"id": "c", "tool": "click", "x": 0, "y": 0}])
    assert not desktop.events


def test_private_text_is_typed_but_omitted_from_reports_and_action_repr(tools, thin_factory, caplog):
    act(tools)
    thin = thin_factory.made[0]
    thin.ready()
    caplog.set_level("INFO", logger="dexter_client.player")
    result = act(tools, actions=[{"id": "p", "tool": "type", "text": "private", "sensitive": True}],
                 wait_s=3)
    tools.run.batch.wait()
    result += act(tools)
    assert "type:private" in thin.calls
    assert "typed (hidden)" in result
    assert "private" not in result + caplog.text + repr(tools.run.steps["p"])
