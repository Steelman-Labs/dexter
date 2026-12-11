import pytest

from dexter_wayland.session import build_session, open_and_wait, server_key, server_url
from vla_client.session import Phase, SessionState
from vla_protocol import Platform


class FakeSession:
    def __init__(self, ready=True):
        self.ready = ready
        self.current = SessionState(Phase.OPENING)
        self.opened = False
        self.close_calls = 0

    def open(self):
        self.opened = True
        if self.ready:
            self.current = SessionState(Phase.READY)

    def state(self):
        return self.current

    def close(self):
        self.close_calls += 1
        self.current = SessionState(Phase.CLOSED)


def test_build_session_uses_the_linux_platform_and_environment(monkeypatch):
    monkeypatch.setenv("DEXTER_SERVER_URL", "wss://dexter.example/ws")
    monkeypatch.setenv("DEXTER_SERVER_KEY", " test-key ")

    session = build_session(object(), object())

    assert session.platform is Platform.LINUX
    assert session.endpoint.endpoint() == ("wss://dexter.example/ws", "test-key")


def test_server_environment_defaults_and_rejects_invalid_values(monkeypatch):
    monkeypatch.delenv("DEXTER_SERVER_URL", raising=False)
    monkeypatch.delenv("DEXTER_SERVER_KEY", raising=False)
    assert server_url() == "ws://127.0.0.1:8765/ws"
    assert server_key() is None

    monkeypatch.setenv("DEXTER_SERVER_URL", "https://dexter.example/ws")
    with pytest.raises(ValueError, match="DEXTER_SERVER_URL"):
        server_url()
    monkeypatch.setenv("DEXTER_SERVER_KEY", "  ")
    with pytest.raises(ValueError, match="DEXTER_SERVER_KEY"):
        server_key()


def test_open_and_wait_returns_when_session_is_ready():
    session = FakeSession()

    open_and_wait(session, timeout_s=0.1)

    assert session.opened
    assert session.close_calls == 0


def test_open_and_wait_closes_and_times_out_if_session_never_gets_ready():
    session = FakeSession(ready=False)

    with pytest.raises(TimeoutError, match="not ready"):
        open_and_wait(session, timeout_s=0.01)

    assert session.close_calls == 1
