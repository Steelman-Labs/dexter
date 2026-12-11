"""Connect the Linux desktop to a Dexter-1 server."""

from __future__ import annotations

import os
import time
from collections.abc import Callable
from urllib.parse import urlsplit

from dexter_base.mouse import RawMouse
from dexter_wayland import __version__
from dexter_wayland.desktop import LinuxDesktop, LinuxMouse
from dexter_wayland.frames import CommandFrameSource
from vla_client.screen import Desktop, FrameSource, WindowInfo
from vla_client.session import FixedEndpoint, Phase, ThinSession
from vla_protocol import Platform, Rect

READY_TIMEOUT_S = 60.0
def server_url() -> str:
    url = os.environ.get("DEXTER_SERVER_URL", "ws://127.0.0.1:8765/ws").strip()
    try:
        parts = urlsplit(url)
        _ = parts.port
    except ValueError as error:
        raise ValueError("DEXTER_SERVER_URL is malformed; use ws://host:port/path or wss://host:port/path") from error
    if parts.scheme not in {"ws", "wss"} or not parts.hostname or parts.username or parts.password or parts.fragment:
        raise ValueError("DEXTER_SERVER_URL must be a ws:// or wss:// URL with a host and no credentials or fragment")
    return url


def server_key() -> str | None:
    key = os.environ.get("DEXTER_SERVER_KEY")
    if key is not None and not key.strip():
        raise ValueError("DEXTER_SERVER_KEY is set but empty")
    return key.strip() if key is not None else None


def build_session(desktop: Desktop, frames: FrameSource) -> ThinSession:
    endpoint = FixedEndpoint(server_url(), server_key())
    return ThinSession(endpoint, desktop, frames, Platform.LINUX, __version__)


def open_and_wait(session: ThinSession, timeout_s: float = READY_TIMEOUT_S) -> None:
    session.open()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        state = session.state()
        if state.phase is Phase.READY:
            return
        if state.phase in (Phase.CLOSED, Phase.FAILED):
            session.close()
            raise RuntimeError(f"the Dexter-1 session did not open: {state.shown()}")
        time.sleep(0.05)
    session.close()
    raise TimeoutError(f"the Dexter-1 session was not ready within {timeout_s:g}s")


class NoopMouseWatch:
    """Wayland does not provide a portable user-mouse watcher for v1."""

    def stop(self) -> None:
        return None


class WaylandBackend:
    """Backend consumed by the shared dexter_base.Player and ThinSession."""

    def __init__(
        self,
        desktop: LinuxDesktop | None = None,
        frames: FrameSource | None = None,
    ) -> None:
        self.desktop = LinuxDesktop() if desktop is None else desktop
        self.frames = CommandFrameSource() if frames is None else frames
        self.mouse: RawMouse = LinuxMouse(self.desktop)
        self.takeover_s = 0.0

    def displays(self) -> tuple[Rect, ...]:
        return self.desktop.display_rects()

    def windows(self) -> tuple[WindowInfo, ...]:
        # shortcut: window discovery is unavailable in v1, add a compositor API when one is stable.
        return ()

    def release_all(self) -> None:
        self.desktop.release_all()

    def new_session(self) -> ThinSession:
        return build_session(self.desktop, self.frames)

    def watch_user_mouse(self, on_user_mouse: Callable[[float], None]) -> NoopMouseWatch:
        # shortcut: no compositor-neutral mouse watch exists, add one when Wayland standardizes it.
        del on_user_mouse
        return NoopMouseWatch()
