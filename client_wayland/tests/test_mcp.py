from __future__ import annotations

import asyncio
from collections.abc import Callable
from types import SimpleNamespace

import pytest

from dexter_base.player import FramePlace, Report
from dexter_mcp.wayland import LINUX_TOOL_DEFINITIONS, WaylandApp, WaylandSessionHost
from vla_client.session import Phase, Refused, SessionState
from vla_protocol import Rect


class FakeSession:
    def __init__(self, *, fail_in_start: bool = False) -> None:
        self.fail_in_start = fail_in_start
        self.moves: list[tuple[int, int]] = []
        self.closed = False
        self.on_end: Callable[[SessionState], None] | None = None

    def open(self) -> None:
        return None

    def state(self) -> SessionState:
        return SessionState(Phase.READY)

    def keepalive(self) -> None:
        return None

    def move(self, to) -> None:
        self.moves.append((to.x, to.y))

    def close(self) -> None:
        self.closed = True


class FakeBackend:
    def __init__(self, *, fail_in_start: bool = False) -> None:
        self.session = FakeSession(fail_in_start=fail_in_start)
        self.released = 0
        self.watch_stopped = 0
        self.mouse = SimpleNamespace(move=self.session.move, click=lambda *_a: None, drag=lambda *_a: None)
        self.takeover_s = 0.0

    def displays(self) -> tuple[Rect, ...]:
        return (Rect(0, 0, 1920, 1080),)

    def windows(self) -> tuple:
        return ()

    def release_all(self) -> None:
        self.released += 1

    def new_session(self) -> FakeSession:
        return self.session

    def watch_user_mouse(self, on_user_mouse):
        return SimpleNamespace(stop=self._stop_watch)

    def _stop_watch(self) -> None:
        self.watch_stopped += 1


def test_linux_tool_definitions_note_idle_disclaimer() -> None:
    act = next(tool for tool in LINUX_TOOL_DEFINITIONS if tool.name == "act")
    assert "does not detect physical mouse takeover" in (act.description or "")


def test_wayland_app_routes_act_and_releases_on_close(monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: C901
    class FakePlayer:
        def __init__(self, session, mouse, backend, on_end, takeover_s) -> None:
            self.session = session
            self.mouse = mouse
            self.on_end = on_end

        def last_place(self):
            return FramePlace(Rect(0, 0, 1920, 1080), 1920, 1080)

        def steer(self, change, *, stop: bool = False) -> None:
            for step in change.set:
                if hasattr(step.action, "to"):
                    self.mouse.move(step.action.to)

        def wait_news(self, wait_s: float, *, abandon_on_cancel: bool = False) -> None:
            return None

        def take_report(self, watch=None):
            return Report(SessionState(Phase.READY), ("moved",), "1 pointer", 0.1, (), None, None)

        def request_stop(self) -> None:
            return None

        def shutdown(self) -> None:
            return None

        def played_pointer_count(self) -> int:
            return 1

    monkeypatch.setattr("dexter_mcp.wayland.Player", FakePlayer)
    backend = FakeBackend()
    app = WaylandApp(backend)
    app.host = WaylandSessionHost(backend, wait_ready=lambda _s: None)
    app.tools = type(app.tools)(app.host, backend, app.key, lambda _c: None)

    async def run() -> None:
        first = await app.call_tool("act", {"actions": []})
        assert "session ready" in first[0].text
        moved = await app.call_tool("act", {"actions": [{"id": "move_1", "tool": "move", "x": 320, "y": 240}]})
        assert "1 pointer" in moved[0].text
        closed = await app.call_tool("close", {})
        assert "session closed" in closed[0].text
        assert await app.call_tool("close", {})  # double-close is safe

    asyncio.run(run())
    assert backend.session.moves == [(320, 240)]
    assert backend.session.closed
    assert backend.watch_stopped == 1
    assert backend.released == 1


def test_wayland_host_handles_startup_end_and_ended_refusal(monkeypatch: pytest.MonkeyPatch) -> None:
    class EndingPlayer:
        def __init__(self, session, mouse, backend, on_end, takeover_s) -> None:
            self.on_end = on_end
            if session.fail_in_start:
                on_end(SessionState(Phase.FAILED, "server dropped"))

        def request_stop(self) -> None:
            return None

        def shutdown(self) -> None:
            return None

        def played_pointer_count(self) -> int:
            return 0

    monkeypatch.setattr("dexter_mcp.wayland.Player", EndingPlayer)
    host = WaylandSessionHost(FakeBackend(fail_in_start=True), wait_ready=lambda _s: None)
    host.open()
    ended = host.ended_state()
    assert ended is not None
    assert ended.phase is Phase.FAILED
    with pytest.raises(Refused, match="Call close, then act"):
        host.player_for_act()
    host.close()
    assert host.ended_state() is None
