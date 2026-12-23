import io
import json
import subprocess
import sys
from contextlib import contextmanager
from threading import Event
from unittest.mock import Mock

import pytest

from dexter_adapter_linux import clipboard
from tests.adapters.linux.wayland_fakes import FakeBus, MemoryStore, child_command, wl

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="the Wayland backend needs Linux")


@pytest.fixture
def rig(monkeypatch):
    monkeypatch.setattr(clipboard, "RESTORE_DELAY_S", 0.0)
    bus = FakeBus()
    adapter = wl("adapter").WaylandAdapter(
        MemoryStore(), bus_factory=lambda: bus, child_command=child_command(), clipboard_typing=True
    )
    with adapter.permissions():
        adapter.attempt()
        yield adapter.desktop(), bus


@pytest.fixture
def owner(monkeypatch):
    owner = Mock(stdin=io.BytesIO())
    owner.messages = ["saved", "ready", "sent", "restored"]
    owner.request = None

    @contextmanager
    def open_owner():
        yield owner

    def status(child, stopped=None):
        state = child.messages.pop(0)
        if state == "ready":
            owner.request = json.loads(child.stdin.getvalue())
        if state in ("restored", "changed"):
            assert child.stdin.closed
        return state

    monkeypatch.setattr(clipboard, "_owner", open_owner)
    monkeypatch.setattr(clipboard, "_status", status)
    return owner


@pytest.mark.parametrize(
    "method, keys, result",
    [("type_text", [0xFFE3, ord("v")], "restored"), ("paste_terminal", [0xFFE3, 0xFFE1, ord("v")], "changed")],
)
def test_unicode_paste_waits_for_restoration_or_a_new_copy(rig, owner, method, keys, result):
    desktop, bus = rig
    owner.messages[-1] = result
    text = "тест 漢字 🎉\nsecond\tline"
    getattr(desktop, method)(text, Event())
    assert owner.request == text
    assert not owner.messages
    assert [call[4][2:] for call in bus.notifications()] == [(key, 1) for key in keys] + [
        (key, 0) for key in reversed(keys)
    ]


def test_disabled_typing_never_claims_the_clipboard(rig, owner):
    enabled, bus = rig
    desktop = wl("desktop").WaylandDesktop(enabled.link)
    with pytest.raises(ValueError, match="only ASCII"):
        desktop.type_text("ok é", Event())
    with pytest.raises(clipboard.ClipboardUnavailable, match="terminal"):
        desktop.paste_terminal("one\ntwo", Event())
    assert owner.messages == ["saved", "ready", "sent", "restored"]
    assert not bus.notifications()


def test_unavailable_backend_allows_only_normal_ascii_fallback(rig, owner):
    desktop, bus = rig
    owner.messages = ["unavailable: missing PyWayland"] * 3
    with pytest.raises(clipboard.ClipboardUnavailable, match="PyWayland"):
        desktop.type_text("test ☃", Event())
    with pytest.raises(clipboard.ClipboardUnavailable, match="PyWayland"):
        desktop.paste_terminal("echo hi\n", Event())
    assert not bus.notifications()
    desktop.type_text("X", Event())
    assert [call[4][2:] for call in bus.notifications()] == [(ord("X"), 1), (ord("X"), 0)]


def test_no_display_does_not_guess_a_socket(rig, monkeypatch):
    desktop, bus = rig
    monkeypatch.delenv("WAYLAND_DISPLAY", raising=False)
    with pytest.raises(clipboard.ClipboardUnavailable, match="WAYLAND_DISPLAY"):
        desktop.type_text("ю", Event())
    assert not bus.notifications()


def test_missing_pywayland_reports_a_recoverable_error():
    reply = subprocess.check_output(
        [sys.executable, "-I", "-S", str(clipboard.OWNER)], stdin=subprocess.DEVNULL, env={}, timeout=5
    )
    assert reply.startswith(b"unavailable: ")
    assert b"PyWayland" in reply


@pytest.mark.parametrize(
    "statuses",
    [["snapshot too large"], ["saved", "selection changed"], ["saved", "ready", "restore failed"]],
)
def test_nonrecoverable_errors_never_retry_as_direct_keys(rig, owner, statuses):
    desktop, bus = rig
    pressed = "ready" in statuses
    owner.messages = list(statuses)
    with pytest.raises(RuntimeError, match="clipboard"):
        desktop.type_text("X", Event())
    assert bool(bus.notifications()) is pressed
    assert not any(call[4][2] == ord("X") for call in bus.notifications())


def test_cancellation_prevents_start_and_releases_a_pressed_modifier(rig, owner, monkeypatch):
    desktop, bus = rig
    stopped = Event()
    stopped.set()
    desktop.type_text("ю", stopped)
    assert owner.request is None
    stopped.clear()
    notify = desktop.link.notify

    def cancel(*args, **kwargs):
        notify(*args, **kwargs)
        stopped.set()

    monkeypatch.setattr(desktop.link, "notify", cancel)
    desktop.paste_terminal("ю", stopped)
    assert [call[4][2:] for call in bus.notifications()] == [(0xFFE3, 1), (0xFFE3, 0)]
    assert not owner.messages


def test_cancellation_during_snapshot_never_writes_text(rig, owner, monkeypatch):
    desktop, bus = rig
    stopped = Event()

    def cancel(child, stop):
        stop.set()
        return "saved"

    monkeypatch.setattr(clipboard, "_status", cancel)
    desktop.type_text("ю", stopped)
    assert not owner.stdin.getvalue()
    assert not bus.notifications()


def test_guard_failure_still_waits_for_restore(rig, owner, monkeypatch):
    desktop, bus = rig
    monkeypatch.setattr(desktop.link, "notify", Mock(side_effect=RuntimeError("focus changed")))
    with pytest.raises(RuntimeError, match="focus changed"):
        desktop.type_text("文", Event())
    assert not owner.messages
    assert not bus.notifications()


def test_control_character_rejected_before_claiming_the_clipboard(rig, owner):
    desktop, bus = rig
    with pytest.raises(ValueError, match="control characters"):
        desktop.type_text("prefix\x00", Event())
    assert owner.request is None
    assert not bus.notifications()

def test_no_clipboard_reader_reports_failure_after_restore(rig, owner):
    desktop, _ = rig
    owner.messages = ["saved", "ready", "restored"]
    with pytest.raises(RuntimeError, match="No Wayland client read"):
        desktop.type_text("ю", Event())
    assert owner.stdin.closed
