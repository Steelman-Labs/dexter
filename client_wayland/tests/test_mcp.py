import io
import threading

import pytest
from PIL import Image

from dexter_mcp import wayland
from dexter_mcp.tools import TOOL_DEFINITIONS
from dexter_mcp.wayland import LINUX_TOOL_DEFINITIONS, WaylandApp, WaylandSessionHost
from mcp import types
from vla_client.screen import ScreenPoint, WindowInfo
from vla_client.session import EndRule, Phase, PointerEnd, PointerHow, SessionState
from vla_protocol import Rect

FRAME = io.BytesIO()
Image.new("RGB", (1280, 960), "white").save(FRAME, format="JPEG")
JPEG = FRAME.getvalue()


class FakeMouse:
    def __init__(self):
        self.moves = []

    def move(self, to):
        self.moves.append(to)

    def click(self, at, button, count):
        self.moves.append((at, button, count))

    def drag(self, start, end):
        self.moves.append((start, end))


class FakeSession:
    def __init__(self):
        self.current = SessionState(Phase.CLOSED)
        self.closed = False
        self.keepalives = 0
        self.pointers = []

    def open(self):
        self.current = SessionState(Phase.READY, model="fake")

    def close(self):
        self.closed = True
        self.current = SessionState(Phase.CLOSED)

    def state(self):
        return self.current

    def play_pointer(self, instruction, view, timeout_s, stopped: threading.Event, end_rule=EndRule.RELEASE):
        self.pointers.append((instruction, view, timeout_s, end_rule))
        return PointerEnd(PointerHow.COMPLETE, 0.1)

    def send_keys(self, _keys):
        return None

    def type_text(self, _text):
        return None

    def scroll(self, _x, _y, _notches):
        return None

    def frame(self, _view):
        return JPEG

    def keepalive(self):
        self.keepalives += 1

    def capture_restarts(self):
        return ()


class FakeWatch:
    def stop(self):
        return None


class FakeBackend:
    def __init__(self):
        self.mouse = FakeMouse()
        self.takeover_s = 0.0
        self.sessions = []
        self.release_calls = 0

    def displays(self):
        return (Rect(0, 0, 1280, 960),)

    def windows(self) -> tuple[WindowInfo, ...]:
        return ()

    def new_session(self):
        session = FakeSession()
        self.sessions.append(session)
        return session

    def watch_user_mouse(self, _on_user_mouse):
        return FakeWatch()

    def release_all(self):
        self.release_calls += 1


def test_wayland_reuses_the_existing_mcp_tool_schema():
    assert [tool.name for tool in TOOL_DEFINITIONS] == ["act", "close"]
    assert all(isinstance(tool, types.Tool) for tool in TOOL_DEFINITIONS)
    assert "actions" in TOOL_DEFINITIONS[0].inputSchema["properties"]
    assert "physical mouse takeover" in LINUX_TOOL_DEFINITIONS[0].description


@pytest.mark.asyncio
async def test_act_opens_fake_session_then_routes_shared_player_actions():
    backend = FakeBackend()
    app = WaylandApp(backend)

    opened = await app.call_tool("act", {"wait_s": 0})
    result = await app.call_tool(
        "act",
        {"wait_s": 1, "actions": [{"id": "move_1", "tool": "move", "x": 42, "y": 27}]},
    )

    assert opened[0].type == "text"
    assert opened[1].type == "image"
    assert "session ready" in opened[0].text
    assert "moved" in result[0].text
    assert backend.mouse.moves == [ScreenPoint(42, 27)]
    assert backend.sessions[0].keepalives >= 1
    app.close()
    assert backend.sessions[0].closed
    assert backend.release_calls == 1


def test_session_end_during_player_startup_is_not_cleared(monkeypatch):
    backend = FakeBackend()
    host = WaylandSessionHost(backend, wait_ready=lambda _session: None)
    ended = SessionState(Phase.CLOSED)
    callback_finished = threading.Event()

    def start_player(_session, _mouse, _screen, on_ended, _takeover_s):
        def end_session():
            on_ended(ended)
            callback_finished.set()

        thread = threading.Thread(target=end_session)
        thread.start()
        thread.join(timeout=0.02)
        return object()

    monkeypatch.setattr(wayland, "Player", start_player)

    host.open()

    assert callback_finished.wait(timeout=1)
    assert host.ended_state() == ended


def test_startup_reports_when_capture_command_is_missing(monkeypatch):
    monkeypatch.delenv("DEXTER_SERVER_URL", raising=False)
    monkeypatch.delenv("DEXTER_SERVER_KEY", raising=False)
    monkeypatch.setenv("DEXTER_CAPTURE_COMMAND", "")
    monkeypatch.setattr(wayland, "display_rects", lambda: (Rect(0, 0, 1280, 960),))

    with pytest.raises(ValueError, match="DEXTER_CAPTURE_COMMAND must include \\{path\\}"):
        wayland.validate_environment()


def test_startup_reports_uinput_permissions_with_a_hint(monkeypatch):
    monkeypatch.delenv("DEXTER_SERVER_URL", raising=False)
    monkeypatch.delenv("DEXTER_SERVER_KEY", raising=False)
    monkeypatch.setenv("DEXTER_CAPTURE_COMMAND", "python3 {path}")
    monkeypatch.setenv("DEXTER_LINUX_INPUT", "uinput")
    monkeypatch.setattr(wayland, "display_rects", lambda: (Rect(0, 0, 1280, 960),))
    monkeypatch.setattr(wayland.shutil, "which", lambda executable: executable)
    monkeypatch.setattr(wayland.os, "access", lambda _path, _mode: False)

    with pytest.raises(RuntimeError, match="input group or a udev rule"):
        wayland.validate_environment()
