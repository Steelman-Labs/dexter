import subprocess
import sys
from threading import Event

import pytest

from dexter_adapter_linux.overlay import Overlay, label, with_feedback
from dexter_adapter_linux.overlay_ui import History
from dexter_client.actions import Click, Drag, Key, Move, Pointer, Scroll, Type, Wait
from dexter_client.feedback import FeedbackDesktop, action_feedback
from tests.adapters.linux.wayland_fakes import FakeBus, MemoryStore, child_command, wl
from tests.adapters.linux.x11_support import X, recorder, serve, wait_until, x11
from tests.client.fake_desktop import FakeDesktop
from vla_client.screen import MouseCommand, ScreenPoint

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="Linux desktop feedback")
START = ScreenPoint(100, 200)
END = ScreenPoint(800, 200)


def test_feedback_switches_are_independent_and_lazy(monkeypatch):
    raw = FakeDesktop()
    monkeypatch.delenv("DEXTER_SMOOTH_MOUSE", raising=False)
    monkeypatch.delenv("DEXTER_OVERLAY", raising=False)
    assert with_feedback(raw, enabled_by_default=False) is raw
    enabled = with_feedback(raw)
    assert enabled.smooth
    assert enabled.indicator.process is None
    assert with_feedback(enabled) is enabled
    monkeypatch.setenv("DEXTER_SMOOTH_MOUSE", "0")
    monkeypatch.setenv("DEXTER_OVERLAY", "badge")
    badge = with_feedback(raw)
    assert not badge.smooth
    assert badge.indicator.mode == "badge"
    monkeypatch.setenv("DEXTER_OVERLAY", "0")
    assert with_feedback(raw) is raw


def test_failed_ui_launch_does_not_prevent_input(monkeypatch):
    def missing(*args, **kwargs):
        assert "WAYLAND_DISPLAY" not in kwargs["env"]
        assert "SECRET_TOKEN" not in kwargs["env"]
        raise FileNotFoundError("system interpreter")

    monkeypatch.setattr(subprocess, "Popen", missing)
    monkeypatch.setenv("DISPLAY", ":42")
    monkeypatch.setenv("WAYLAND_DISPLAY", "wayland-other")
    monkeypatch.setenv("SECRET_TOKEN", "test")
    indicator = Overlay("1", wayland=False)
    raw = FakeDesktop()
    desktop = FeedbackDesktop(raw, smooth=False, indicator=indicator)
    stopped = Event()
    with action_feedback(desktop, "click", stopped):
        desktop.click(START, "left", 1, stopped)
    assert raw.events[-1] == ("up", "left", 1)
    assert indicator.closed
    desktop.close_feedback()


def test_overlay_sends_one_notice_per_action_and_no_details_with_ring_only(monkeypatch):
    messages = []
    indicator = Overlay("1", wayland=True)
    monkeypatch.setattr(indicator, "send", lambda *event: messages.append(event))
    indicator.notice(Click(END), END)
    indicator.show("click", START)
    indicator.show("click", END)
    indicator.notice(Pointer('Click "Save"', 7), END)
    assert messages == [
        ("notice", False, "Click", "(800, 200)", [800, 200]),
        ("ring", 100, 200),
        ("ring", 800, 200),
        ("notice", True, "Pointer", '(800, 200)  Click "Save"', [800, 200]),
    ]
    indicator.mode = "ring"
    indicator.notice(Type("private"), START)
    assert len(messages) == 4


def test_descriptions_are_bounded_and_masked_before_reaching_the_ui(monkeypatch):
    monkeypatch.delenv("DEXTER_OVERLAY_TEXT", raising=False)
    assert label(Type("Снег ❄\n雪"), None, "") == ("Type", "“Снег ❄ 雪”")
    assert label(Drag(START, END), None, "") == ("Drag", "(100, 200) → (800, 200)")
    assert label(Click(END, "right", 2), None, "") == ("Right-click ×2", "(800, 200)")
    assert label(Key(["ctrl", "shift", "v"]), None, "") == ("Press", "Ctrl + Shift + V")
    assert label(Move(START), None, "") == ("Move", "(100, 200)")
    assert label(Scroll(END, -2), None, "") == ("Scroll", "↓ 2   (800, 200)")
    assert label(Wait(0.5), None, "") == ("Wait", "0.5 s")
    assert label("window", None, "Activate #2") == ("Window", "Activate #2")
    assert label("unknown-private", None, "private") == ("Action", "")
    assert label(Type("test " * 1000), None, "")[1].endswith("…”")
    assert "private" not in label(Type("private", sensitive=True), None, "")[1]
    assert "private" not in label(Type("password=private"), None, "")[1]
    monkeypatch.setenv("DEXTER_OVERLAY_TEXT", "0")
    assert label(Type("private"), None, "")[1] == "••••"


def test_notice_expiry_is_independent_and_the_oldest_is_evicted_first():
    history = History()
    history.add(0, "Type", "A", model=False)
    history.add(1, "Type", "A", model=False)
    assert len(history.rows(2.999)) == 2
    assert len(history.rows(3)) == 1
    assert history.rows(4) == []
    for i in range(7):
        history.add(5 + i * 0.1, "Click", str(i), model=False)
    assert [row["detail"] for row in history.rows(6)] == ["2", "3", "4", "5", "6"]
    assert [row["detail"] for row in history.rows(8.35)] == ["4", "5", "6"]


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


def test_xvfb_overlay_moves_without_intercepting_clicks_or_focus(monkeypatch, tmp_path):
    qt = subprocess.run(
        ["/usr/bin/python3", "-I", "-c", "from PyQt6 import QtQuick, QtQml"], capture_output=True, check=False
    )
    if qt.returncode:
        pytest.skip("optional system Qt 6 bindings are missing")
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
    monkeypatch.setenv("DBUS_SESSION_BUS_ADDRESS", f"unix:path={tmp_path}/no-bus")
    with serve("Xvfb", "-screen", "0", "1024x768x24", "-extension", "GLX", "-nolisten", "tcp") as display:
        monkeypatch.setenv("DISPLAY", display)
        with recorder(0, 0, 1024, 768) as app:
            app.focus()
            raw = x11("desktop").X11Desktop()
            indicator = Overlay("1", wayland=False)

            def windows():
                return [
                    w for w in raw.root.query_tree().children
                    if w.get_wm_name() == "Dexter feedback" and w.get_attributes().map_state == X.IsViewable
                ]

            try:
                indicator.notice(Move(START), START)
                indicator.show("move", START)
                wait_until(lambda: len(windows()) == 2, "both overlays to be mapped")
                indicator.show("click", END)
                wait_until(lambda: any(w.get_geometry().x == END.x - 21 for w in windows()), "the ring to follow")
                for point in (END, ScreenPoint(930, 30)):
                    raw.click(point, "left", 1, Event())
                wait_until(lambda: len(app.of_kind("up")) == 2, "clicks through the ring and badge")
                assert raw.display.get_input_focus().focus.id == app.window.id
                indicator.hide(immediately=True)
                wait_until(lambda: not windows(), "the overlays to disappear")
            finally:
                indicator.close()
                raw.display.close()
            assert indicator.process.returncode == 0
