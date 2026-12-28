import threading
import time

import pytest
import Quartz
from pynput.keyboard import Key, KeyCode

from dexter_adapter_mac import desktop as desktop_module
from dexter_adapter_mac.config import TYPE_KEY_GAP_S
from dexter_client import mouse
from dexter_client.config import DRAG_HOLD_S, DRAG_STEP_S
from tests.adapters.mac.mac_events import Recorder, click_state_of, kind_of, point_of
from vla_client.screen import ButtonName, InputSurface, MouseCommand, ScreenPoint

LEFT_DOWN, LEFT_UP = Quartz.kCGEventLeftMouseDown, Quartz.kCGEventLeftMouseUp
RIGHT_DOWN, RIGHT_UP = Quartz.kCGEventRightMouseDown, Quartz.kCGEventRightMouseUp


@pytest.fixture
def posted(monkeypatch) -> Recorder:
    recorder = Recorder()
    monkeypatch.setattr(desktop_module.Quartz, "CGEventPost", recorder.post)
    return recorder


@pytest.fixture
def desktop(monkeypatch, posted):
    class IdleKeyboard:
        def press(self, key) -> None:
            return None

        def release(self, key) -> None:
            return None

    monkeypatch.setattr(desktop_module, "KeyboardController", IdleKeyboard)
    return desktop_module.MacDesktop()


def test_the_mac_desktop_satisfies_the_desktop_contract(desktop):
    assert isinstance(desktop, InputSurface)


def test_move_posts_one_moved_event_at_the_point(desktop, posted):
    desktop.move(ScreenPoint(30, 40), threading.Event())
    assert [kind_of(event) for event in posted.events] == [Quartz.kCGEventMouseMoved]
    assert point_of(posted.events[0]) == (30, 40)


def test_move_after_cancellation_posts_nothing(desktop, posted):
    stopped = threading.Event()
    stopped.set()
    desktop.move(ScreenPoint(30, 40), stopped)
    assert posted.events == []


@pytest.mark.parametrize("count", [1, 2, 3])
@pytest.mark.parametrize(("button", "down", "up"), [("left", LEFT_DOWN, LEFT_UP), ("right", RIGHT_DOWN, RIGHT_UP)])
def test_click_posts_a_press_and_release_pair_for_each_count_with_its_click_state(
    desktop, posted, count, button: ButtonName, down, up
):
    desktop.click(ScreenPoint(10, 20), button, count, threading.Event())
    kinds = [kind_of(event) for event in posted.events]
    assert kinds == [Quartz.kCGEventMouseMoved, *[down, up] * count]
    states = [click_state_of(event) for event in posted.events[1:]]
    assert states == [state for state in range(1, count + 1) for _ in range(2)]
    assert {point_of(event) for event in posted.events} == {(10, 20)}
    assert not desktop.left_down
    assert not desktop.right_down


def play_clicks(desktop, posted, *presses: tuple[ScreenPoint, bool, bool]) -> list[int]:
    for at, left, right in presses:
        desktop.apply(MouseCommand(at, left, right, 0))
        desktop.apply(MouseCommand(at, False, False, 0))
    edges = (LEFT_DOWN, LEFT_UP, RIGHT_DOWN, RIGHT_UP)
    return [click_state_of(event) for event in posted.events if kind_of(event) in edges]


def test_a_played_double_click_carries_the_click_count_an_app_reads(desktop, posted):
    states = play_clicks(desktop, posted, (ScreenPoint(10, 20), True, False), (ScreenPoint(13, 20), True, False))
    assert states == [1, 1, 2, 2]


@pytest.mark.parametrize(
    "second",
    [(ScreenPoint(60, 20), True, False), (ScreenPoint(10, 20), False, True)],
    ids=["elsewhere", "other-button"],
)
def test_a_played_press_elsewhere_or_of_the_other_button_is_a_new_click(desktop, posted, second):
    assert play_clicks(desktop, posted, (ScreenPoint(10, 20), True, False), second) == [1, 1, 1, 1]


def test_a_played_press_after_the_double_click_time_is_a_new_click(desktop, posted, monkeypatch):
    monkeypatch.setattr(mouse, "DOUBLE_CLICK_S", -1.0)
    press = (ScreenPoint(10, 20), True, False)
    assert play_clicks(desktop, posted, press, press) == [1, 1, 1, 1]


@pytest.mark.parametrize("count", [0, 4])
def test_click_count_outside_the_range_is_refused_before_any_input(desktop, posted, count):
    with pytest.raises(ValueError, match="count must be between 1 and 3"):
        desktop.click(ScreenPoint(1, 1), "left", count, threading.Event())
    assert posted.events == []


def test_click_after_cancellation_posts_nothing(desktop, posted):
    stopped = threading.Event()
    stopped.set()
    desktop.click(ScreenPoint(1, 1), "left", 2, stopped)
    assert posted.events == []


def test_cancelling_a_double_click_between_the_pairs_never_leaves_a_pair_half_done(desktop, posted):
    stopped = threading.Event()
    posted.after_post = lambda number: stopped.set() if number == 3 else None
    desktop.click(ScreenPoint(1, 1), "left", 3, stopped)
    assert [kind_of(event) for event in posted.events] == [Quartz.kCGEventMouseMoved, LEFT_DOWN, LEFT_UP]
    assert not desktop.left_down


def test_a_drag_presses_at_the_start_moves_along_the_path_and_releases_at_the_end(desktop, posted, monkeypatch):
    monkeypatch.setattr(desktop, "drag_hold_s", 0.0)
    monkeypatch.setattr(desktop, "drag_step_s", 0.0)
    desktop.drag(ScreenPoint(0, 0), ScreenPoint(200, 100), threading.Event())
    kinds = [kind_of(event) for event in posted.events]
    assert kinds[:2] == [Quartz.kCGEventMouseMoved, LEFT_DOWN]
    assert set(kinds[2:-1]) == {Quartz.kCGEventLeftMouseDragged}
    assert kinds[-1] == LEFT_UP
    assert point_of(posted.events[1]) == (0, 0)
    assert point_of(posted.events[-1]) == (200, 100)
    assert click_state_of(posted.events[1]) == click_state_of(posted.events[-1]) == 1
    assert not desktop.left_down


def test_a_drag_cancelled_during_the_hold_releases_at_the_start_and_does_not_wait_it_out(desktop, posted, monkeypatch):
    monkeypatch.setattr(desktop, "drag_hold_s", 30.0)
    stopped = threading.Event()
    threading.Timer(0.1, stopped.set).start()
    began = time.monotonic()
    desktop.drag(ScreenPoint(5, 6), ScreenPoint(200, 100), stopped)
    assert time.monotonic() - began < 5
    assert [kind_of(event) for event in posted.events] == [Quartz.kCGEventMouseMoved, LEFT_DOWN, LEFT_UP]
    assert point_of(posted.events[-1]) == (5, 6)
    assert not desktop.left_down


def test_a_drag_cancelled_between_steps_releases_at_the_last_posted_point(desktop, posted, monkeypatch):
    monkeypatch.setattr(desktop, "drag_hold_s", 0.0)
    monkeypatch.setattr(desktop, "drag_step_s", 30.0)
    stopped = threading.Event()
    posted.after_post = lambda number: threading.Timer(0.1, stopped.set).start() if number == 3 else None
    began = time.monotonic()
    desktop.drag(ScreenPoint(0, 0), ScreenPoint(200, 100), stopped)
    assert time.monotonic() - began < 5
    kinds = [kind_of(event) for event in posted.events]
    assert kinds == [Quartz.kCGEventMouseMoved, LEFT_DOWN, Quartz.kCGEventLeftMouseDragged, LEFT_UP]
    assert point_of(posted.events[-1]) == point_of(posted.events[2]) == (10, 5)
    assert not desktop.left_down


def test_a_drag_cancelled_before_it_starts_posts_nothing(desktop, posted):
    stopped = threading.Event()
    stopped.set()
    desktop.drag(ScreenPoint(0, 0), ScreenPoint(10, 10), stopped)
    assert posted.events == []


def test_a_post_that_fails_halfway_through_a_drag_still_releases_the_button(desktop, posted, monkeypatch):
    monkeypatch.setattr(desktop, "drag_hold_s", 0.0)
    monkeypatch.setattr(desktop, "drag_step_s", 0.0)
    posted.fail_on = 4
    with pytest.raises(RuntimeError, match="post failed"):
        desktop.drag(ScreenPoint(0, 0), ScreenPoint(200, 100), threading.Event())
    kinds = [kind_of(event) for event in posted.events]
    assert kinds[-1] == LEFT_UP
    assert not desktop.left_down


def test_the_drag_waits_are_the_legacy_ones():
    assert (DRAG_HOLD_S, DRAG_STEP_S) == (0.1, 0.01)


class TypingKeyboard:
    def __init__(self, at: list) -> None:
        self.at = at

    def type(self, character) -> None:
        self.at.append((character, time.monotonic()))


def test_typing_leaves_a_gap_between_characters_so_the_app_keeps_up(monkeypatch):
    at: list = []
    monkeypatch.setattr(desktop_module, "KeyboardController", lambda: TypingKeyboard(at))

    desktop_module.MacDesktop().type_text("abc", threading.Event())

    assert [character for character, _ in at] == ["a", "b", "c"]
    gaps = [later - earlier for (_, earlier), (_, later) in zip(at, at[1:], strict=False)]
    assert all(gap >= TYPE_KEY_GAP_S for gap in gaps)


def test_a_stop_during_typing_ends_it_before_the_next_character(monkeypatch):
    at: list = []
    stopped = threading.Event()

    class StoppingKeyboard(TypingKeyboard):
        def type(self, character) -> None:
            super().type(character)
            stopped.set()

    monkeypatch.setattr(desktop_module, "KeyboardController", lambda: StoppingKeyboard(at))

    desktop_module.MacDesktop().type_text("abc", stopped)

    assert [character for character, _ in at] == ["a"]


def test_characters_on_keypad_keys_are_typed_as_text_and_the_rest_by_key(monkeypatch, posted):
    at: list = []
    monkeypatch.setattr(desktop_module, "KeyboardController", lambda: TypingKeyboard(at))
    monkeypatch.setattr(desktop_module, "get_unicode_to_keycode_map", lambda: {".": 0x41, "/": 0x4B, "a": 0x00, "7": 0x59})
    monkeypatch.setattr(desktop_module, "TYPE_KEY_GAP_S", 0.0)

    desktop_module.MacDesktop().type_text("a./", threading.Event())

    assert [character for character, _ in at] == ["a"]
    texts = [Quartz.CGEventKeyboardGetUnicodeString(event, 4, None, None)[1] for event in posted.events]
    downs = [Quartz.CGEventGetType(event) == Quartz.kCGEventKeyDown for event in posted.events]
    assert texts == [".", ".", "/", "/"]
    assert downs == [True, False, True, False]
    assert all(Quartz.CGEventGetFlags(event) == 0 for event in posted.events)


def test_require_keys_accepts_what_press_keys_accepts_and_sends_nothing(desktop, posted):
    desktop.require_keys(["cmd", "a", "é"])
    assert posted.events == []


@pytest.mark.parametrize("keys", [["cmd", "notakey"], []])
def test_require_keys_refuses_what_press_keys_refuses(desktop, posted, keys):
    with pytest.raises(ValueError, match="unknown key|no keys given"):
        desktop.require_keys(keys)
    with pytest.raises(ValueError, match="unknown key|no keys given"):
        desktop.press_keys(keys, threading.Event())
    assert posted.events == []


def test_press_keys_presses_in_order_and_releases_in_reverse(monkeypatch):
    log: list = []

    class FakeKeyboard:
        def press(self, key) -> None:
            log.append(("press", key))

        def release(self, key) -> None:
            log.append(("release", key))

    monkeypatch.setattr(desktop_module, "KeyboardController", lambda: FakeKeyboard())
    desktop = desktop_module.MacDesktop()
    desktop.press_keys(["cmd", "a"], threading.Event())
    letter = desktop_module.resolve_key("a")
    assert log == [("press", Key.cmd), ("press", letter), ("release", letter), ("release", Key.cmd)]
    assert desktop.chord.held == []


@pytest.mark.parametrize(
    ("name", "vk"), [("a", 0x00), ("A", 0x00), ("b", 0x0B), ("i", 0x22), ("1", 0x12), ("/", 0x2C), (";", 0x29)]
)
def test_a_character_in_a_shortcut_is_its_us_key_in_every_layout(name, vk):
    assert desktop_module.resolve_key(name) == KeyCode.from_vk(vk)


def test_named_keys_and_other_characters_resolve_as_pynput_does():
    assert desktop_module.resolve_key("cmd") == Key.cmd
    assert desktop_module.resolve_key("é") == KeyCode.from_char("é")
    with pytest.raises(ValueError, match="unknown key"):
        desktop_module.resolve_key("hyper")


def test_a_capital_letter_resolves_with_shift_before_it():
    assert desktop_module.resolve_keys(["A"]) == [Key.shift, KeyCode.from_vk(0x00)]


def test_shift_goes_in_just_before_the_first_capital_of_a_chord():
    assert desktop_module.resolve_keys(["cmd", "Q"]) == [Key.cmd, Key.shift, KeyCode.from_vk(0x0C)]


def test_a_chord_that_has_shift_gets_no_second_shift():
    assert desktop_module.resolve_keys(["shift", "A"]) == [Key.shift, KeyCode.from_vk(0x00)]
    assert desktop_module.resolve_keys(["A", "shift_r"]) == [Key.shift_r, KeyCode.from_vk(0x00)]


def test_a_lower_case_letter_and_a_capital_off_the_us_block_get_no_shift():
    assert desktop_module.resolve_keys(["z"]) == [KeyCode.from_vk(0x06)]
    assert desktop_module.resolve_keys(["É"]) == [KeyCode.from_char("É")]


@pytest.mark.parametrize(("ticks", "lines"), [(1, 3), (-1, -3), (-4, -12)])
def test_a_notch_is_three_lines_so_a_chrome_page_moves_120_pixels(desktop, posted, ticks, lines):
    desktop.apply(MouseCommand(ScreenPoint(30, 40), left_down=False, right_down=False, scroll_ticks=ticks))

    [event] = [e for e in posted.events if kind_of(e) == Quartz.kCGEventScrollWheel]
    assert Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventDeltaAxis1) == lines
    assert Quartz.CGEventGetIntegerValueField(event, Quartz.kCGScrollWheelEventIsContinuous) == 0
