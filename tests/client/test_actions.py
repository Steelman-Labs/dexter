import io
import time
from threading import Event

import pytest
from PIL import Image

from dexter_client.actions import (
    DEFAULT_POINTER_TIMEOUT_S,
    MAX_CLICK_COUNT,
    MAX_POINTER_TIMEOUT_S,
    MAX_WAIT_S,
    Change,
    Click,
    Controls,
    Drag,
    Key,
    Move,
    Pointer,
    Scroll,
    Type,
    Wait,
    screen_changed,
)
from tests.client.fake_desktop import FakeDesktop
from tests.client.fake_thin import FakeThin
from vla_client.screen import ScreenPoint
from vla_client.session import EndRule, Phase, PointerHow, SessionState
from vla_protocol import Rect


@pytest.fixture
def controls():
    desktop = FakeDesktop()
    thin = FakeThin(desktop, [])
    thin.set_state(SessionState(Phase.READY))
    return Controls(thin, desktop)


def test_the_pointer_defaults_match_the_tool_contract():
    pointer = Pointer("Click Save", 7)
    assert pointer.timeout_s == DEFAULT_POINTER_TIMEOUT_S == 15.0
    assert pointer.end is None
    assert pointer.id is None
    assert Pointer("Click Save", Rect(0, 0, 10, 10), id="save").id == "save"


@pytest.mark.parametrize("timeout_s", [0, -1, MAX_POINTER_TIMEOUT_S + 1])
def test_a_pointer_timeout_outside_the_range_is_refused(timeout_s):
    with pytest.raises(ValueError, match="timeout_s"):
        Pointer("Click", 1, timeout_s)


def test_the_pointer_timeout_range_includes_its_upper_end():
    assert Pointer("Click", 1, MAX_POINTER_TIMEOUT_S).timeout_s == MAX_POINTER_TIMEOUT_S


@pytest.mark.parametrize("instruction", ["", "   "])
def test_an_empty_instruction_is_refused(instruction):
    with pytest.raises(ValueError, match="instruction"):
        Pointer(instruction, 1)


@pytest.mark.parametrize("view", [None, "7", 1.5, True])
def test_a_view_is_a_window_number_or_a_rectangle(view):
    with pytest.raises(TypeError, match="view"):
        Pointer("Click", view)


@pytest.mark.parametrize("count", [0, MAX_CLICK_COUNT + 1])
def test_a_click_count_outside_the_range_is_refused(count):
    with pytest.raises(ValueError, match="count"):
        Click(ScreenPoint(1, 1), "left", count)


def test_a_click_button_must_be_left_or_right():
    with pytest.raises(ValueError, match="button"):
        Click(ScreenPoint(1, 1), "middle")


@pytest.mark.parametrize("seconds", [-0.1, MAX_WAIT_S + 0.1])
def test_a_wait_outside_the_range_is_refused(seconds):
    with pytest.raises(ValueError, match="seconds"):
        Wait(seconds)


@pytest.mark.parametrize("keys", [[], [""], "enter"])
def test_keys_are_a_nonempty_list_of_names(keys):
    with pytest.raises((ValueError, TypeError), match="keys"):
        Key(keys)


def test_keys_become_a_tuple_so_the_action_stays_hashable():
    assert Key(["cmd", "a"]).keys == ("cmd", "a")
    hash(Key(["cmd", "a"]))


@pytest.mark.parametrize("id_", ["", 5])
def test_an_id_is_a_nonempty_string(id_):
    with pytest.raises((ValueError, TypeError), match="id"):
        Type("a", id=id_)


def test_a_change_needs_an_id_on_every_action_it_sets():
    with pytest.raises(ValueError, match="id"):
        Change(set=(Type("a"),))
    assert Change(set=(Type("a", id="s1"),)).set[0].id == "s1"
    assert not Change()
    assert Change(remove=("s1",))


def test_a_change_refuses_two_actions_with_one_id():
    with pytest.raises(ValueError, match="same id"):
        Change(set=(Type("a", id="s1"), Type("b", id="s1")))


def test_a_pointer_plays_through_the_session_with_its_timeout_and_end_rule(controls):
    end = Pointer("Click Save", 7, 9, EndRule.STATUS).run(controls, Event())
    assert end.how is PointerHow.RELEASED
    assert controls.session.calls == ["pointer:Click Save:7:9"]
    assert controls.session.end_rules == [EndRule.STATUS]


def test_raw_actions_play_through_the_desktop_with_the_stop_signal(controls):
    stopped = Event()
    Click(ScreenPoint(10, 20), "right", 2).run(controls, stopped)
    Move(ScreenPoint(5, 6)).run(controls, stopped)
    Drag(ScreenPoint(0, 0), ScreenPoint(10, 0)).run(controls, stopped)
    events = controls.desktop.events
    assert ("down", "right", 2) in events
    assert ("move", ScreenPoint(5, 6)) in events
    assert events[-1] == ("up", "left", ScreenPoint(10, 0))
    assert controls.desktop.held_buttons == []


def test_keys_text_and_scroll_play_through_the_session(controls):
    stopped = Event()
    Key(["cmd", "a"]).run(controls, stopped)
    Type("hi").run(controls, stopped)
    Scroll(ScreenPoint(3, 4), -2).run(controls, stopped)
    assert controls.session.calls == ["keys:cmd+a", "type:hi", "scroll:-2 at (3, 4)"]


def test_a_wait_ends_early_when_stopped(controls):
    stopped = Event()
    stopped.set()
    assert Wait(10).run(controls, stopped) is None


def jpeg(color, patch=None):
    image = Image.new("RGB", (200, 200), color)
    if patch is not None:
        image.paste(patch[1], (0, 0, patch[0], patch[0]))
    buffer = io.BytesIO()
    image.save(buffer, format="JPEG", quality=100)
    return buffer.getvalue()


class ScriptedFrames:
    def __init__(self, frames):
        self.frames = list(frames)
        self.calls = 0

    def frame(self, view):
        self.calls += 1
        return self.frames.pop(0) if len(self.frames) > 1 else self.frames[0]


def scripted(frames):
    return Controls(ScriptedFrames(frames), FakeDesktop())


@pytest.mark.parametrize("still_s", [0, -1, 5.1])
def test_still_s_must_be_above_zero_and_at_most_seconds(still_s):
    with pytest.raises(ValueError, match="still_s"):
        Wait(5, still_s=still_s)


@pytest.mark.parametrize("still_s", [True, "1"])
def test_still_s_must_be_a_number(still_s):
    with pytest.raises(TypeError, match="still_s"):
        Wait(5, still_s=still_s)


def test_still_s_may_equal_seconds():
    assert Wait(5, still_s=5).still_s == 5


class RecordedWaits(Event):
    def __init__(self) -> None:
        super().__init__()
        self.waits: list[float | None] = []

    def wait(self, timeout: float | None = None) -> bool:
        self.waits.append(timeout)
        return super().wait(timeout)


def test_a_wait_without_still_s_never_reads_a_frame():
    controls = scripted([jpeg("white")])
    stopped = RecordedWaits()
    Wait(0.2).run(controls, stopped)
    assert controls.session.calls == 0
    assert stopped.waits == [0.2]


def test_a_wait_ends_early_once_the_screen_changed_and_stayed_still():
    controls = scripted([jpeg("white"), jpeg("white"), jpeg("black")])
    started = time.monotonic()
    Wait(10, still_s=0.3).run(controls, Event())
    assert 0.3 <= time.monotonic() - started < 5


def test_a_wait_on_a_screen_that_never_changes_runs_to_seconds():
    controls = scripted([jpeg("white")])
    started = time.monotonic()
    Wait(0.5, still_s=0.1).run(controls, Event())
    assert 0.5 <= time.monotonic() - started < 3


def test_a_screen_that_keeps_changing_runs_to_seconds():
    controls = scripted([jpeg("white"), jpeg("black")] * 100)
    started = time.monotonic()
    Wait(0.5, still_s=0.3).run(controls, Event())
    assert 0.5 <= time.monotonic() - started < 3


def test_a_wait_with_still_s_ends_at_once_when_stopped():
    controls = scripted([jpeg("white")])
    stopped = Event()
    stopped.set()
    started = time.monotonic()
    Wait(10, still_s=5).run(controls, stopped)
    assert time.monotonic() - started < 5


def test_noise_below_the_thresholds_is_not_a_change():
    assert not screen_changed(jpeg((100, 100, 100)), jpeg((120, 120, 120)))
    assert not screen_changed(jpeg("white"), jpeg("white", (10, "black")))


def test_a_visible_change_is_a_change():
    assert screen_changed(jpeg("white"), jpeg("black"))
    assert screen_changed(jpeg("white"), jpeg("white", (30, "black")))


def test_a_key_preserves_a_one_shot_sequence_after_validation():
    assert Key(iter(['ctrl','a'])).keys == ('ctrl','a')
