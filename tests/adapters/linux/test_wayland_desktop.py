import re
import sys
from threading import Event

import pytest

from dexter_client.permissions import PermissionMissing
from tests.adapters.linux.wayland_fakes import FakeBus, MemoryStore, child_command, wl
from vla_client.screen import InputSurface, MouseCommand, ScreenPoint
from vla_protocol import Rect

pytestmark = pytest.mark.skipif(sys.platform == "win32", reason="the Wayland backend needs a POSIX system")


@pytest.fixture(autouse=True)
def fast(monkeypatch):
    config = wl("config")
    for name in ("CLICK_HOLD_S", "CLICK_GAP_S", "DRAG_HOLD_S"):
        monkeypatch.setattr(config, name, 0.0)


@pytest.fixture
def rig():
    bus = FakeBus(streams=[(7, {"position": (100, 50), "size": (1280, 800)})])
    portal = wl("portal").open_portal(bus, MemoryStore())
    link = wl("link").Link(portal, bus, MemoryStore(), child_command(("ok",)))
    yield wl("desktop").WaylandDesktop(link), bus, link
    link.close()


def summary(bus):
    out = []
    for call in bus.notifications():
        member, body = call[1], call[4]
        if member == "NotifyPointerMotionAbsolute":
            out.append(("move", body[3], body[4]))
        elif member == "NotifyPointerButton":
            out.append(("button", body[2], body[3]))
        elif member == "NotifyKeyboardKeysym":
            out.append(("key", body[2], body[3]))
        else:
            out.append((member, body[2:]))
    return out


def test_the_desktop_satisfies_the_desktop_protocol(rig):
    desktop, _, _ = rig
    assert isinstance(desktop, InputSurface)
    assert desktop.display_rects() == (Rect(100, 50, 1280, 800),)
    assert desktop.list_windows() == ()


def test_motion_is_absolute_in_stream_coordinates_on_the_stream_node(rig):
    desktop, bus, _ = rig
    desktop.move(ScreenPoint(140, 90), Event())
    (call,) = bus.notifications()
    assert call[1:2] == ("NotifyPointerMotionAbsolute",)
    assert call[4] == ("/session/one", {}, 7, 40.0, 40.0)


def test_a_point_outside_the_shared_display_is_refused(rig):
    desktop, bus, _ = rig
    with pytest.raises(ValueError, match="outside"):
        desktop.move(ScreenPoint(0, 0), Event())
    assert bus.notifications() == []


def test_a_stopped_move_sends_nothing(rig):
    desktop, bus, _ = rig
    stopped = Event()
    stopped.set()
    desktop.move(ScreenPoint(140, 90), stopped)
    assert bus.notifications() == []


@pytest.mark.parametrize("count", [1, 2, 3])
def test_a_click_count_sends_that_many_press_release_pairs(rig, count):
    desktop, bus, _ = rig
    desktop.click(ScreenPoint(140, 90), "right", count, Event())
    assert summary(bus) == [("move", 40.0, 40.0)] + [("button", 273, 1), ("button", 273, 0)] * count


@pytest.mark.parametrize("count", [0, 4])
def test_a_bad_click_count_is_refused(rig, count):
    desktop, bus, _ = rig
    with pytest.raises(ValueError, match="count"):
        desktop.click(ScreenPoint(140, 90), "left", count, Event())
    assert bus.notifications() == []


def test_a_drag_presses_moves_in_steps_and_releases_at_the_end(rig):
    desktop, bus, _ = rig
    desktop.drag(ScreenPoint(110, 60), ScreenPoint(210, 60), Event())
    events = summary(bus)
    assert events[0] == ("move", 10.0, 10.0)
    assert events[1] == ("button", 272, 1)
    assert events[-2] == ("move", 110.0, 10.0)
    assert events[-1] == ("button", 272, 0)
    assert len(events) == 2 + 20 + 1


def test_a_cancelled_drag_releases_the_button_where_it_stopped(rig):
    desktop, bus, _ = rig
    stopped = Event()
    original = desktop.send_motion
    moves = []

    def cancelling(point):
        moves.append(point)
        original(point)
        if len(moves) == 4:
            stopped.set()

    desktop.send_motion = cancelling
    desktop.drag(ScreenPoint(110, 60), ScreenPoint(210, 60), stopped)
    events = summary(bus)
    assert events[-1] == ("button", 272, 0)
    assert events.count(("button", 272, 1)) == 1
    assert desktop.left_down is False
    assert len(events) < 20


def test_a_failure_during_a_drag_still_releases_the_button(rig):
    desktop, bus, link = rig
    original = desktop.send_motion

    def failing(point):
        if point.x > 130:
            raise OSError("bus gone")
        original(point)

    desktop.send_motion = failing
    with pytest.raises(OSError, match="bus gone"):
        desktop.drag(ScreenPoint(110, 60), ScreenPoint(210, 60), Event())
    assert summary(bus)[-1] == ("button", 272, 0)


def test_scroll_ticks_turn_into_discrete_axis_steps_with_up_as_negative(rig):
    desktop, bus, _ = rig
    desktop.apply(MouseCommand(ScreenPoint(140, 90), False, False, 3))
    assert summary(bus) == [("move", 40.0, 40.0), ("NotifyPointerAxisDiscrete", (0, -3))]


def test_apply_tracks_button_edges_and_release_all_lifts_them(rig):
    desktop, bus, _ = rig
    desktop.apply(MouseCommand(ScreenPoint(140, 90), True, True, 0))
    desktop.apply(MouseCommand(ScreenPoint(141, 90), True, True, 0))
    desktop.release_all()
    buttons = [event for event in summary(bus) if event[0] == "button"]
    assert buttons == [("button", 272, 1), ("button", 273, 1), ("button", 273, 0), ("button", 272, 0)]


def test_typing_sends_a_keysym_press_and_release_per_character(rig):
    desktop, bus, _ = rig
    desktop.type_text("aB\n", Event())
    assert summary(bus) == [
        ("key", 0x61, 1),
        ("key", 0x61, 0),
        ("key", 0x42, 1),
        ("key", 0x42, 0),
        ("key", 0xFF0D, 1),
        ("key", 0xFF0D, 0),
    ]


@pytest.mark.parametrize("text, position, character", [("ab\x01c", 2, "\x01"), ("Dexter live \u00e9!", 12, "\u00e9"), ("ok \u4e2d", 3, "\u4e2d"), ("a\r", 1, "\r")])
def test_typing_refuses_any_non_ascii_character_before_sending_anything(rig, text, position, character):
    desktop, bus, _ = rig
    message = re.escape(f"cannot type {character!r} at position {position}")
    with pytest.raises(ValueError, match=message + ".*no access to the keyboard layout.*only ASCII"):
        desktop.type_text(text, Event())
    assert bus.notifications() == []


def test_a_stopped_typing_run_sends_no_more(rig):
    desktop, bus, _ = rig
    stopped = Event()
    stopped.set()
    desktop.type_text("abc", stopped)
    assert bus.notifications() == []


def test_a_shortcut_presses_in_order_and_releases_in_reverse(rig):
    desktop, bus, _ = rig
    desktop.press_keys(["ctrl", "shift", "a"], Event())
    assert summary(bus) == [
        ("key", 0xFFE3, 1),
        ("key", 0xFFE1, 1),
        ("key", 0x61, 1),
        ("key", 0x61, 0),
        ("key", 0xFFE1, 0),
        ("key", 0xFFE3, 0),
    ]


def test_an_unknown_key_name_is_refused_before_any_key_goes_down(rig):
    desktop, bus, _ = rig
    with pytest.raises(ValueError, match="unknown key"):
        desktop.press_keys(["ctrl", "hyperdrive"], Event())
    assert bus.notifications() == []


def test_require_keys_matches_press_keys_and_sends_nothing(rig):
    desktop, bus, _ = rig
    desktop.require_keys(["ctrl", "shift", "a"])
    with pytest.raises(ValueError, match="unknown key"):
        desktop.require_keys(["ctrl", "notakey"])
    with pytest.raises(ValueError, match="no keys"):
        desktop.require_keys([])
    assert bus.notifications() == []


def test_a_failure_halfway_through_a_shortcut_releases_the_pressed_keys(rig):
    desktop, bus, link = rig
    original = link.notify
    state = {"presses": 0}

    def flaky(member, signature, body, *, releasing=False):
        if member == "NotifyKeyboardKeysym" and body[1] == 1:
            state["presses"] += 1
            if state["presses"] == 2:
                raise OSError("bus gone")
        original(member, signature, body, releasing=releasing)

    link.notify = flaky
    with pytest.raises(OSError, match="bus gone"):
        desktop.press_keys(["ctrl", "a"], Event())
    assert summary(bus) == [("key", 0xFFE3, 1), ("key", ord("a"), 0), ("key", 0xFFE3, 0)]
    assert desktop.chord.held == []


def test_a_revoked_session_refuses_input_with_permission_missing(rig):
    desktop, bus, _ = rig
    bus.revoke()
    with pytest.raises(PermissionMissing):
        desktop.move(ScreenPoint(140, 90), Event())
    assert bus.notifications() == []


def test_a_tracking_failure_stops_input_but_still_releases_held_input(rig):
    desktop, bus, link = rig
    desktop.apply(MouseCommand(ScreenPoint(140, 90), True, False, 0))
    link.fail(RuntimeError("cursor lost"))
    with pytest.raises(RuntimeError, match="cursor lost"):
        desktop.move(ScreenPoint(150, 90), Event())
    desktop.release_all()
    assert summary(bus)[-1] == ("button", 272, 0)


def test_the_position_is_the_observed_cursor_in_logical_coordinates(rig):
    desktop, _, _ = rig
    assert desktop.position() == ScreenPoint(round(100 + 1.0 * 1280 / 4), round(50 + 1.0 * 800 / 2))


def test_the_sent_positions_are_recorded_for_the_watcher(rig):
    desktop, _, link = rig
    desktop.move(ScreenPoint(140, 90), Event())
    assert [point for _, point in link.sent.entries] == [ScreenPoint(140, 90)]
