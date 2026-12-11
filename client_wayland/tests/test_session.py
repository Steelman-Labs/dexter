from __future__ import annotations

import pytest

from dexter_wayland import session as session_mod
from dexter_wayland.session import open_and_wait, server_key, server_url
from vla_client.session import Phase, SessionState


class FakeThinSession:
    def __init__(self, phases: list[Phase]) -> None:
        self.phases = phases
        self.closed = False

    def open(self) -> None:
        return None

    def state(self) -> SessionState:
        phase = self.phases.pop(0) if len(self.phases) > 1 else self.phases[0]
        return SessionState(phase, "boom" if phase is Phase.FAILED else None)

    def close(self) -> None:
        self.closed = True


def test_server_url_and_key_validation(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("DEXTER_SERVER_URL", raising=False)
    monkeypatch.delenv("DEXTER_SERVER_KEY", raising=False)
    assert server_url() == "ws://127.0.0.1:8765/ws"
    assert server_key() is None

    monkeypatch.setenv("DEXTER_SERVER_URL", "http://127.0.0.1:8765/ws")
    with pytest.raises(ValueError, match="ws:// or wss://"):
        server_url()

    monkeypatch.setenv("DEXTER_SERVER_URL", "wss://example.com:8765/ws")
    monkeypatch.setenv("DEXTER_SERVER_KEY", "  ")
    assert server_url() == "wss://example.com:8765/ws"
    with pytest.raises(ValueError, match="empty"):
        server_key()


def test_open_and_wait_outcomes(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(session_mod.time, "sleep", lambda _s: None)

    ready = FakeThinSession([Phase.OPENING, Phase.READY])
    open_and_wait(ready, timeout_s=1.0)
    assert not ready.closed

    failed = FakeThinSession([Phase.OPENING, Phase.FAILED])
    with pytest.raises(RuntimeError, match="boom"):
        open_and_wait(failed, timeout_s=1.0)
    assert failed.closed

    ticks = iter([0.0, 0.1, 2.0])
    monkeypatch.setattr(session_mod.time, "monotonic", lambda: next(ticks))
    stuck = FakeThinSession([Phase.OPENING])
    with pytest.raises(TimeoutError, match="not ready"):
        open_and_wait(stuck, timeout_s=1.0)
    assert stuck.closed
