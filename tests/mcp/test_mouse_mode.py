"""Exercise the same session and queue paths as a client with a stale tool schema."""

import json
import os
import subprocess
import sys
from concurrent.futures import ThreadPoolExecutor

import anyio
import pytest

from dexter_client import BatchStatus, WheelTurn
from dexter_mcp.mouse_mode import MouseMode
from dexter_mcp.tools import ActArgs, SessionTools
from tests.mcp.support import NOTES, text_of
from tests.mcp.test_tools import home_env, initialize_with
from vla_client.screen import ScreenPoint
from vla_client.session import OutsideView, PointerHow, Refused
from vla_protocol import Rect

VIEW = {"x": 20, "y": 30, "w": 100, "h": 80}
POINTER = {"tool": "pointer", "id": "p", "instruction": "Click Save", "view": VIEW}
CLICK = {"tool": "click", "id": "p", "x": 40, "y": 65}
TYPE = {"tool": "type", "id": "t", "text": "bread"}
RAW = [
    CLICK,
    {**CLICK, "tool": "move"},
    {**CLICK, "tool": "drag", "to_x": 80, "to_y": 80},
    {**CLICK, "tool": "scroll", "notches": -1},
]


def act(tools, *actions, **kwargs):
    args = {"wait_s": 0, "actions": list(actions), "wait_until": "idle", **kwargs}
    return text_of(anyio.run(tools.call, "act", args))


def ready(holder, thin_factory, mode):
    tools = SessionTools(holder, lambda _: None, mouse_mode=mode)
    act(tools)
    thin = thin_factory.made[-1]
    thin.ready()
    return tools, thin


@pytest.mark.parametrize("mode", list(MouseMode))
def test_stdio_advertises_the_configured_mouse_mode(mode, tmp_path):
    init, listing = anyio.run(initialize_with, {"DEXTER_MOUSE_MODE": mode.value}, str(tmp_path))
    assert [t.name for t in listing.tools] == ["act", "close", "setup"]
    schema = listing.tools[0].inputSchema
    offered = set(schema["properties"]["actions"]["items"]["discriminator"]["mapping"])
    expect = {"pointer", "type", "key", "wait"}
    if mode != MouseMode.VLA_ONLY:
        expect.update(a["tool"] for a in RAW)
    assert offered == expect
    assert ("local_only" in schema["properties"]) == (mode == MouseMode.AUTO)
    if mode != MouseMode.AUTO:
        assert mode.value in init.instructions
        assert mode.value in listing.tools[0].description
        assert "scroll by pixel yourself" not in init.instructions
        assert "local_only=true" not in init.instructions

    # The planner may only have tools/list. Both example calls must parse
    # without access to the skill or to the server's longer instructions.
    act_tool, _, setup = listing.tools
    opening, example = [json.loads(line) for line in act_tool.description.splitlines() if line.startswith("{")]
    assert not ActArgs.model_validate(opening).actions
    batch = ActArgs.model_validate(example)
    assert batch.wait_until == "idle"
    assert [step.tool for step in batch.actions] == ["pointer"]
    assert batch.actions[0].tool in offered
    assert batch.actions[0].view.relative_to == "frame"
    pointer = schema["$defs"]["PointerSpec"]["properties"]
    prompts = pointer["instruction"]["description"]
    assert "English" in prompts
    assert 'Click the "Сохранить" button' in prompts
    assert 'Drag "Buy milk" onto "Fix the bike"' in prompts
    for gesture in ("canvas", "slider", "Scroll"):
        assert gesture in prompts
    assert "destination" in pointer["view"]["description"]
    assert "released" in pointer["end"]["description"]
    assert "status" in pointer["end"]["description"]
    assert "timeout_s" in pointer["timeout_s"]["description"]
    assert '{"check":true}' in setup.description


@pytest.mark.parametrize("mode", [MouseMode.VLA_ONLY, MouseMode.VLA_FIRST])
@pytest.mark.parametrize("raw", RAW)
def test_no_direct_input_even_hidden_in_a_batch(holder, thin_factory, desktop, mode, raw):
    tools, thin = ready(holder, thin_factory, mode)
    with pytest.raises(Refused, match=mode.value):
        act(tools, TYPE, raw, mouse_mode="auto")
    assert thin.calls == ["open"]
    assert not desktop.events
    assert tools.run.batch is None
    with pytest.raises(Refused, match=mode.value):
        act(tools, local_only=True)


@pytest.mark.parametrize("mode", [MouseMode.VLA_FIRST, MouseMode.VLA_ONLY])
def test_keyboard_typing_wait_and_pointer_still_run(holder, thin_factory, mode):
    tools, thin = ready(holder, thin_factory, mode)
    act(
        tools,
        POINTER,
        {"id": "w", "tool": "wait", "seconds": 0},
        TYPE,
        {"id": "k", "tool": "key", "keys": ["enter"]},
        wait_s=4,
    )
    assert thin.calls[1].startswith("pointer:")
    assert thin.calls[-2:] == ["type:bread", "keys:enter"]
    assert tools.run.batch.progress().status is BatchStatus.COMPLETE


@pytest.mark.parametrize("mode", [MouseMode.VLA_FIRST, MouseMode.VLA_ONLY])
def test_an_edit_cannot_pre_authorize_a_fallback_or_stop_the_current_pointer(holder, thin_factory, mode):
    tools, thin = ready(holder, thin_factory, mode)
    thin.block_play = True
    act(tools, POINTER, TYPE)
    assert thin.play_started.wait(2)
    with pytest.raises(Refused, match=mode.value):
        act(tools, {**CLICK, "id": "t"}, stop=True)
    assert tools.run.batch.progress().status is BatchStatus.RUNNING
    act(tools, stop=True, wait_s=2)
    assert "type:bread" not in thin.calls


@pytest.mark.parametrize("how", [PointerHow.IMPOSSIBLE, PointerHow.TIMED_OUT])
@pytest.mark.parametrize("raw", RAW)
def test_vla_first_allows_only_a_single_replacement_of_the_held_pointer(holder, thin_factory, how, raw):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.ends_with = how
    assert "held: p" in act(tools, POINTER, TYPE, wait_s=2)
    assert "held: p" in act(tools)
    for proposal in [
        [{**raw, "id": "other"}],
        [raw, {**CLICK, "id": "extra"}],
        [{**raw, "x": 120}],
        [{**RAW[2], "to_y": 110}],
    ]:
        with pytest.raises(Refused, match="vla-first"):
            act(tools, *proposal)
    assert "type:bread" not in thin.calls
    assert tools.run.batch.progress().status is BatchStatus.HELD
    act(tools, raw, wait_s=3)
    assert tools.run.batch.progress().status is BatchStatus.COMPLETE
    assert thin.calls[-1] == "type:bread"
    with pytest.raises(Refused, match="vla-first"):
        act(tools, {**raw, "id": "again"})


@pytest.mark.parametrize("how", [PointerHow.RELEASED, PointerHow.COMPLETE])
def test_model_success_never_unlocks_direct_input(holder, thin_factory, how):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.ends_with = how
    act(tools, POINTER, wait_s=2)
    with pytest.raises(Refused, match="vla-first"):
        act(tools, CLICK)


def test_other_failures_and_removed_steps_never_unlock_direct_input(holder, thin_factory):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.pointer_error = RuntimeError("transport failed")
    act(tools, POINTER, wait_s=2)
    with pytest.raises(Refused, match="vla-first"):
        act(tools, CLICK)
    thin.pointer_error = None
    thin.ends_with = PointerHow.IMPOSSIBLE
    act(tools, POINTER, wait_s=2)
    act(tools, remove=["p"])
    with pytest.raises(Refused, match="vla-first"):
        act(tools, CLICK)


def test_vla_only_cannot_replace_even_a_timed_out_pointer(holder, thin_factory):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_ONLY)
    thin.ends_with = PointerHow.TIMED_OUT
    act(tools, POINTER, TYPE, wait_s=2)
    with pytest.raises(Refused, match="vla-only"):
        act(tools, CLICK)
    assert tools.run.batch.progress().status is BatchStatus.HELD
    assert "type:bread" not in thin.calls


def test_vla_first_checks_screen_points_after_frame_scaling(holder, thin_factory, desktop):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.ends_with = PointerHow.TIMED_OUT
    act(tools, POINTER, watch=7, max_width=300, wait_s=2)
    with pytest.raises(Refused, match="vla-first"):
        act(tools, CLICK)
    act(tools, {**CLICK, "x": 20, "y": 20}, wait_s=2)
    assert ("move", ScreenPoint(50, 60)) in desktop.events


def test_an_unknown_mode_never_silently_enables_auto(tmp_path):
    result = subprocess.run(
        [sys.executable, "-m", "dexter_mcp"],
        env={**os.environ, **home_env(tmp_path), "DEXTER_MOUSE_MODE": "wrong"},
        stdin=subprocess.DEVNULL,
        capture_output=True,
        text=True,
        timeout=10,
    )
    assert result.returncode != 0
    assert "DEXTER_MOUSE_MODE must be auto, vla-first or vla-only" in result.stderr


def test_vla_first_allows_correction_after_the_view_guard_blocks_a_press(holder, thin_factory, desktop):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.pointer_error = OutsideView(ScreenPoint(120, 35), Rect(**VIEW))
    act(tools, POINTER, wait_s=2)
    assert not desktop.events
    act(tools, CLICK, wait_s=2)
    assert ("down", "left", 1) in desktop.events


def test_a_moved_window_invalidates_the_failed_pointer_target(holder, thin_factory, desktop):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.pointer_error = OutsideView(ScreenPoint(0, 0), NOTES.rect)
    act(tools, {**POINTER, "view": NOTES.id}, wait_s=2)
    desktop.windows = ()
    with pytest.raises(Refused, match="not visible"):
        act(tools, CLICK)
    assert not desktop.events


def test_a_correction_cannot_be_combined_with_queue_edits_or_carried_across_a_close(holder, thin_factory):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.ends_with = PointerHow.IMPOSSIBLE
    act(tools, POINTER, TYPE, wait_s=2)
    for edit in ({"stop": True}, {"remove": ["t"]}):
        with pytest.raises(Refused, match="vla-first"):
            act(tools, CLICK, **edit)
    assert tools.run.batch.progress().status is BatchStatus.HELD
    anyio.run(tools.call, "close", {})
    act(tools)
    with pytest.raises(Refused, match="vla-first"):
        act(tools, CLICK)


def test_two_simultaneous_corrections_cannot_reuse_one_failure(holder, thin_factory, desktop):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.ends_with = PointerHow.TIMED_OUT
    act(tools, POINTER, wait_s=2)

    def try_correction():
        try:
            act(tools, CLICK, wait_s=2)
        except Refused:
            return False
        return True

    with ThreadPoolExecutor(max_workers=2) as pool:
        attempts = [pool.submit(try_correction) for _ in range(2)]
        assert sorted(future.result(timeout=5) for future in attempts) == [False, True]
    assert desktop.events.count(("down", "left", 1)) == 1


def test_scroll_that_ends_at_its_timeout_keeps_playing_without_a_direct_retry(holder, thin_factory):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.ends_with = PointerHow.TIMED_OUT
    thin.end_presses = ()
    thin.end_scrolls = (WheelTurn(ScreenPoint(30, 40), -1),)
    act(tools, {**POINTER, "instruction": "Scroll down"}, TYPE, wait_s=3)
    assert tools.run.batch.progress().status is BatchStatus.COMPLETE
    assert "type:bread" in thin.calls
    with pytest.raises(Refused, match="vla-first"):
        act(tools, CLICK)


def test_no_input_is_a_failure_but_does_not_authorize_a_direct_retry(holder, thin_factory):
    tools, thin = ready(holder, thin_factory, MouseMode.VLA_FIRST)
    thin.ends_with = PointerHow.COMPLETE
    thin.end_presses = ()
    act(tools, POINTER, TYPE, wait_s=3)
    assert tools.run.batch.progress().status is BatchStatus.HELD
    assert "type:bread" not in thin.calls
    with pytest.raises(Refused, match="vla-first"):
        act(tools, CLICK)
