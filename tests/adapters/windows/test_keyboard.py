import sys
from threading import Event

import pytest

if sys.platform != "win32":
    pytest.skip("the Windows keyboard runs on Windows", allow_module_level=True)

from pynput.keyboard import Key, KeyCode

from dexter_adapter_windows import win32
from dexter_adapter_windows.config import INJECTED_MARKER
from dexter_adapter_windows.keyboard import Keyboard, character_inputs, resolve_key

UNICODE, KEYUP = win32.KEYEVENTF_UNICODE, win32.KEYEVENTF_KEYUP


class SentKeys:
    def __init__(self, fail_at: int | None = None, on_send=None) -> None:
        self.batches: list[list[tuple[int, int, int]]] = []
        self.fail_at = fail_at
        self.on_send = on_send

    def __call__(self, inputs) -> None:
        if len(self.batches) == self.fail_at:
            raise OSError(5, "SendInput failed")
        assert all(e.type == win32.INPUT_KEYBOARD for e in inputs)
        assert all(e.union.ki.dwExtraInfo == INJECTED_MARKER for e in inputs)
        self.batches.append([(e.union.ki.wVk, e.union.ki.wScan, e.union.ki.dwFlags) for e in inputs])
        if self.on_send is not None:
            self.on_send(len(self.batches))


class PressedKeys:
    def __init__(self, on_press=None) -> None:
        self.events: list[tuple[str, object]] = []
        self.on_press = on_press

    def press(self, key) -> None:
        self.events.append(("press", key))
        if self.on_press is not None:
            self.on_press(key)

    def release(self, key) -> None:
        self.events.append(("release", key))


def test_text_goes_in_as_characters_not_as_keys_of_some_layout():
    sent = SentKeys()
    Keyboard(PressedKeys(), sent).type_text("a1&é A", Event())
    assert sent.batches == [[(0, ord(c), UNICODE), (0, ord(c), UNICODE | KEYUP)] for c in "a1&é A"]


def test_a_character_beyond_the_basic_plane_is_both_surrogates_pressed_then_released():
    events = [(e.union.ki.wVk, e.union.ki.wScan, e.union.ki.dwFlags) for e in character_inputs("\U0001f600")]
    assert events == [
        (0, 0xD83D, UNICODE),
        (0, 0xDE00, UNICODE),
        (0, 0xD83D, UNICODE | KEYUP),
        (0, 0xDE00, UNICODE | KEYUP),
    ]


def test_line_breaks_and_tabs_are_the_enter_and_tab_keys():
    sent = SentKeys()
    Keyboard(PressedKeys(), sent).type_text("a\r\nb\rc\td", Event())
    assert [batch[0][0] for batch in sent.batches] == [0, win32.VK_RETURN, 0, win32.VK_RETURN, 0, win32.VK_TAB, 0]
    (_, scan, down), (_, up_scan, up) = sent.batches[1]
    assert scan == up_scan != 0
    assert (down, up) == (0, KEYUP)


def test_a_failed_send_says_how_much_was_typed():
    with pytest.raises(OSError, match="cannot type 'c' at position 2; the 2 characters before it were typed"):
        Keyboard(PressedKeys(), SentKeys(fail_at=2)).type_text("abcd", Event())


def test_typing_stops_between_characters_when_stopped():
    stopped = Event()
    sent = SentKeys(on_send=lambda count: stopped.set() if count == 2 else None)
    Keyboard(PressedKeys(), sent).type_text("abcd", stopped)
    assert [batch[0][1] for batch in sent.batches] == [ord("a"), ord("b")]


def test_typing_after_a_stop_sends_nothing():
    stopped = Event()
    stopped.set()
    sent = SentKeys()
    Keyboard(PressedKeys(), sent).type_text("abcd", stopped)
    assert sent.batches == []


@pytest.mark.parametrize(("name", "vk"), [("a", 0x41), ("A", 0x41), ("1", 0x31), ("/", 0xBF), (";", 0xBA), ("=", 0xBB)])
def test_a_character_in_a_shortcut_is_its_us_key_in_every_layout(name, vk):
    assert resolve_key(name) == KeyCode.from_vk(vk)


def test_named_keys_and_other_characters_resolve_as_pynput_does():
    assert resolve_key("ctrl") == Key.ctrl
    assert resolve_key("é") == KeyCode.from_char("é")
    with pytest.raises(ValueError, match="unknown key"):
        resolve_key("hyper")


def test_a_shortcut_presses_in_order_and_releases_in_reverse():
    keys = PressedKeys()
    Keyboard(keys, SentKeys()).press_keys(["ctrl", "shift", "t"], Event())
    t = KeyCode.from_vk(0x54)
    assert keys.events == [
        ("press", Key.ctrl),
        ("press", Key.shift),
        ("press", t),
        ("release", t),
        ("release", Key.shift),
        ("release", Key.ctrl),
    ]


def test_a_shortcut_stopped_midway_releases_what_it_pressed():
    stopped = Event()
    keys = PressedKeys(on_press=lambda key: stopped.set() if key == Key.ctrl else None)
    Keyboard(keys, SentKeys()).press_keys(["ctrl", "shift", "t"], stopped)
    assert keys.events == [("press", Key.ctrl), ("release", Key.ctrl)]


def test_require_keys_accepts_what_press_keys_accepts_and_sends_nothing():
    keys, sent = PressedKeys(), SentKeys()
    Keyboard(keys, sent).require_keys(["ctrl", "shift", "t", "é"])
    assert keys.events == []
    assert sent.batches == []


@pytest.mark.parametrize("names", [["ctrl", "notakey"], []])
def test_require_keys_refuses_what_press_keys_refuses(names):
    keys, sent = PressedKeys(), SentKeys()
    with pytest.raises(ValueError, match="unknown key|no keys given"):
        Keyboard(keys, sent).require_keys(names)
    with pytest.raises(ValueError, match="unknown key|no keys given"):
        Keyboard(keys, sent).press_keys(names, Event())
    assert keys.events == []
    assert sent.batches == []


def test_an_empty_shortcut_is_an_error():
    with pytest.raises(ValueError, match="no keys given"):
        Keyboard(PressedKeys(), SentKeys()).press_keys([], Event())


def test_held_keys_are_released_once():
    keys = PressedKeys()
    keyboard = Keyboard(keys, SentKeys())
    keyboard.chord.held.append(Key.ctrl)
    keyboard.release_held()
    keyboard.release_held()
    assert keys.events == [("release", Key.ctrl)]
