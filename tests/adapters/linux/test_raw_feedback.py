import sys
from threading import Event

import pytest

from dexter_client.feedback import FeedbackDesktop, action_feedback
from tests.adapters.linux.wayland_fakes import FakeBus, MemoryStore, child_command, wl
from vla_client.screen import MouseCommand, ScreenPoint

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux desktop feedback")
START = ScreenPoint(100, 200)
END = ScreenPoint(800, 200)


@pytest.fixture
def wayland(monkeypatch):
    bus = FakeBus()
    portal = wl("portal").open_portal(bus, MemoryStore())
    link = wl("link").Link(portal, bus, MemoryStore(), child_command(("ok",)))
    raw = wl("desktop").WaylandDesktop(link)
    monkeypatch.setattr(raw, "position", lambda: ScreenPoint(20, 200))
    try:
        yield FeedbackDesktop(raw, smooth=True), bus, link
    finally:
        link.close()


@pytest.mark.parametrize("cancel", [True, False])
def test_wayland_drag_tracks_all_sent_positions_and_releases_at_the_last_one(wayland, cancel):
    desktop, bus, link = wayland
    stopped = Event()
    move = desktop.desktop.send_motion

    def track(point):
        move(point)
        if cancel and point.x > 250:
            stopped.set()

    desktop.desktop.send_motion = track
    desktop.drag(START, END, stopped)
    moves = [ScreenPoint(*call[4][-2:]) for call in bus.notifications("NotifyPointerMotionAbsolute")]
    assert moves == [point for _, point in link.sent.entries]
    assert START in moves
    assert (moves[-1] != END) is cancel
    assert not desktop.left_down
    assert [call[4][-1] for call in bus.notifications("NotifyPointerButton")] == [1, 0]
    assert bus.notifications()[-1][1] == "NotifyPointerButton"


def test_takeover_at_the_final_wayland_move_blocks_the_scroll(wayland):
    desktop, bus, _ = wayland
    stopped = Event()
    move = desktop.desktop.send_motion

    def stop_after_positioning(point):
        move(point)
        if point == END:
            stopped.set()

    desktop.desktop.send_motion = stop_after_positioning
    with action_feedback(desktop, "scroll", stopped):
        desktop.apply(MouseCommand(END, False, False, -3))
    assert stopped.is_set()
    assert not bus.notifications("NotifyPointerAxisDiscrete")
