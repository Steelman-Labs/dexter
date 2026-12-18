import threading
import time
from contextlib import contextmanager

import pytest

from tests.adapters.linux import x11_support
from tests.adapters.linux.x11_support import (
    line_reader,
    nested_display,
    pointer_mask,
    recorder,
    require_display,
    wait_until,
    x11,
    xdotool,
)
from vla_client.screen import MouseCommand, ScreenPoint

CONTROL_L = 0xFFE3
SHIFT_L = 0xFFE1
LEFT_BUTTON = 1
RIGHT_BUTTON = 3
SCROLL_UP = 4
SCROLL_DOWN = 5


@pytest.fixture
def desktop():
    require_display()
    typist = x11("desktop").X11Desktop()
    yield typist
    typist.restore_all()


def command(x: int, y: int, *, left=False, right=False, scroll=0) -> MouseCommand:
    return MouseCommand(ScreenPoint(x, y), left, right, scroll)


def test_a_move_puts_the_pointer_on_the_point(desktop):
    desktop.move(ScreenPoint(300, 250), threading.Event())

    assert desktop.position() == ScreenPoint(300, 250)


def test_a_move_after_a_stop_does_nothing(desktop):
    desktop.move(ScreenPoint(10, 10), threading.Event())
    stopped = threading.Event()
    stopped.set()

    desktop.move(ScreenPoint(300, 250), stopped)

    assert desktop.position() == ScreenPoint(10, 10)


def test_a_command_moves_presses_and_releases_the_left_button(desktop):
    with recorder() as shown:
        desktop.apply(command(200, 180, left=True))
        desktop.apply(command(220, 190, left=True))
        desktop.apply(command(220, 190))
        wait_until(lambda: shown.of_kind("up"), "the button release")

    assert [(e[0], e[3]) for e in shown.snapshot() if e[0] != "motion"] == [("down", LEFT_BUTTON), ("up", LEFT_BUTTON)]
    assert shown.of_kind("down")[0][1:3] == (200, 180)
    assert shown.of_kind("up")[0][1:3] == (220, 190)


def test_a_command_presses_the_right_button(desktop):
    with recorder() as shown:
        desktop.apply(command(200, 180, right=True))
        desktop.apply(command(200, 180))
        wait_until(lambda: shown.of_kind("up"), "the button release")

    assert [e[3] for e in shown.of_kind("down")] == [RIGHT_BUTTON]


def test_a_command_holds_a_button_only_once_across_repeated_commands(desktop):
    with recorder() as shown:
        for _ in range(3):
            desktop.apply(command(200, 180, left=True))
        desktop.apply(command(200, 180))
        wait_until(lambda: shown.of_kind("up"), "the button release")

    assert len(shown.of_kind("down")) == 1
    assert len(shown.of_kind("up")) == 1


@pytest.mark.parametrize(("ticks", "button", "presses"), [(2, SCROLL_UP, 2), (-3, SCROLL_DOWN, 3)])
def test_scroll_ticks_press_the_wheel_buttons(desktop, ticks, button, presses):
    with recorder() as shown:
        desktop.apply(command(200, 180, scroll=ticks))
        wait_until(lambda: len(shown.of_kind("up")) >= presses, "the wheel releases")

    assert [e[3] for e in shown.of_kind("down")] == [button] * presses


def test_release_all_lets_go_of_a_held_button(desktop):
    with recorder() as shown:
        desktop.apply(command(200, 180, left=True))
        desktop.release_all()
        wait_until(lambda: shown.of_kind("up"), "the button release")

    assert pointer_mask() & x11_support.BUTTON_MASK == 0


def test_typed_text_reaches_the_focused_window(desktop):
    with recorder() as shown:
        shown.focus()
        desktop.type_text("ab", threading.Event())
        wait_until(lambda: len(shown.of_kind("key_up")) >= 2, "the typed keys")

    assert [e[1] for e in shown.of_kind("key_down")] == [ord("a"), ord("b")]


def test_a_capital_letter_is_typed_with_shift_held(desktop):
    with recorder() as shown:
        shown.focus()
        desktop.type_text("A", threading.Event())
        wait_until(lambda: shown.of_kind("key_up"), "the typed key")

    assert [e[1] for e in shown.of_kind("key_down")] == [SHIFT_L, ord("A")]


def test_typing_stops_when_asked_to(desktop):
    stopped = threading.Event()
    stopped.set()
    with recorder() as shown:
        shown.focus()
        desktop.type_text("abc", stopped)
        shown.display.sync()
        shown.display.flush()
        events = shown.snapshot()

    assert events == []


def test_a_character_no_key_can_make_names_its_position(desktop):
    with pytest.raises(ValueError, match=r"cannot type '\\x07' at position 2; the 2 characters before it were typed"):
        desktop.type_text("ab\x07", threading.Event())


def test_keys_go_down_in_order_and_up_in_reverse(desktop):
    with recorder() as shown:
        shown.focus()
        desktop.press_keys(["ctrl", "a"], threading.Event())
        wait_until(lambda: len(shown.of_kind("key_up")) >= 2, "the key releases")

    assert [(e[0], e[1]) for e in shown.snapshot()] == [
        ("key_down", CONTROL_L),
        ("key_down", ord("a")),
        ("key_up", ord("a")),
        ("key_up", CONTROL_L),
    ]


def test_an_unknown_key_name_is_refused(desktop):
    with pytest.raises(ValueError, match="unknown key"):
        desktop.press_keys(["ctrl", "nonsense"], threading.Event())


def test_require_keys_matches_press_keys_and_sends_nothing(desktop):
    with recorder() as shown:
        desktop.require_keys(["ctrl", "a"])
        with pytest.raises(ValueError, match="unknown key"):
            desktop.require_keys(["ctrl", "notakey"])
        with pytest.raises(ValueError, match="no keys"):
            desktop.require_keys([])
        assert shown.snapshot() == []


def test_no_keys_are_refused(desktop):
    with pytest.raises(ValueError, match="no keys"):
        desktop.press_keys([], threading.Event())


def test_keys_after_a_stop_are_not_pressed(desktop):
    stopped = threading.Event()
    stopped.set()
    with recorder() as shown:
        shown.focus()
        desktop.press_keys(["a"], stopped)
        shown.display.sync()
        events = shown.snapshot()

    assert events == []


TYPED = "Dexter, Live: \"x+y\" = (1 * 2) / 3 & {4} [5] <6> ~7 `8 #9 $0 %a ^b |c \\d ;e 'f' ?g @h _i -j\u00e9\u00fc \u20ac"
PLAIN = "dexter live"


def type_into(typist, display_name, output, text, *, focus):
    with line_reader(display_name, output) as window:
        focus(window)
        typist.type_text(text, threading.Event())
        typist.press_keys(["enter"], threading.Event())
        wait_until(output.exists, "the line the terminal read")
    return output.read_text()


@pytest.mark.parametrize("text", [PLAIN, TYPED])
def test_text_reaches_a_terminal_exactly(desktop, tmp_path, text):
    display_name = require_display()

    def focus(window):
        xdotool(display_name, "windowfocus", window)

    assert type_into(desktop, display_name, tmp_path / "line", text, focus=focus) == text


def novel_text(typist) -> str:
    free = sum(1 for row in typist.read_keymap().rows if not any(row))
    return "".join(chr(0x100 + offset) for offset in range(free + 5))


@contextmanager
def keys_bound_before_the_nested_server_starts(text):
    primer = x11("desktop").X11Desktop()
    with primer.lock:
        for index, character in enumerate(text):
            primer.keycodes_for(x11("keys").character_keysym(character, index))
        if primer.restorer is not None:
            primer.restorer.cancel()
            primer.restorer = None
    try:
        yield
    finally:
        primer.restore_all()


@pytest.mark.parametrize("text", [PLAIN, TYPED])
def test_text_reaches_a_terminal_in_a_nested_server_exactly(tmp_path, text):
    with keys_bound_before_the_nested_server_starts(text), nested_display() as nested:
        outer = require_display()
        xdotool(outer, "windowfocus", xdotool(outer, "search", "--onlyvisible", "--class", "Xephyr").split()[0])
        wait_until(lambda: xdotool(nested.inner, "getdisplaygeometry"), f"{nested.inner} to accept clients")

        def focus(window):
            xdotool(nested.inner, "windowfocus", window)

        assert type_into(nested.outer_desktop, nested.inner, tmp_path / "line", text, focus=focus) == text


def test_a_character_without_a_key_is_typed_and_the_map_is_restored(desktop):
    desktop.type_text("\u00e9\u20ac", threading.Event())
    originals = {keycode: rebinding.original for keycode, rebinding in desktop.rebound.items()}
    assert originals

    wait_until(lambda: desktop.rebound == {}, "the keyboard map to be restored")

    keymap = desktop.read_keymap()
    assert {keycode: keymap.row(keycode) for keycode in originals} == originals


def test_more_new_characters_than_free_keycodes_are_all_typed(desktop, tmp_path):
    display_name = require_display()
    text = novel_text(desktop)

    def focus(window):
        xdotool(display_name, "windowfocus", window)

    assert type_into(desktop, display_name, tmp_path / "line", text, focus=focus) == text


def test_release_all_restores_every_rebinding_before_it_returns(desktop):
    desktop.type_text("\u00e9\u20ac", threading.Event())
    originals = {keycode: rebinding.original for keycode, rebinding in desktop.rebound.items()}
    assert originals

    desktop.release_all()

    assert desktop.rebound == {}
    assert desktop.restorer is None
    rows = desktop.read_keymap()
    assert {keycode: rows.row(keycode) for keycode in originals} == originals


def test_other_threads_are_not_blocked_while_restore_all_waits(desktop, monkeypatch):
    monkeypatch.setattr(x11("desktop"), "KEYMAP_IDLE_S", 1.0)
    desktop.type_text("\u00e9", threading.Event())
    assert desktop.rebound
    restoring = threading.Thread(target=desktop.restore_all)
    restoring.start()
    time.sleep(0.1)

    started = time.monotonic()
    desktop.position()
    elapsed = time.monotonic() - started
    waiting = restoring.is_alive() and bool(desktop.rebound)
    restoring.join()

    assert waiting
    assert elapsed < 0.2
    assert desktop.rebound == {}
