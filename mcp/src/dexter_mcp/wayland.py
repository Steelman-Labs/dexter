"""Linux MCP entrypoint using the shared Dexter action player."""

from __future__ import annotations

import atexit
import logging
import sys
import threading
from collections.abc import Callable
from contextlib import ExitStack
from types import SimpleNamespace
from typing import NamedTuple, Protocol

import anyio
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from dexter_base.mouse import RawMouse
from dexter_base.player import Player
from dexter_mcp.tools import SESSION_TOOL_NAMES, TOOL_DEFINITIONS, Backend, SessionHost, SessionTools
from dexter_wayland import __version__
from dexter_wayland.session import WaylandBackend as ClientBackend
from dexter_wayland.session import open_and_wait, server_key, server_url
from mcp import types
from vla_client.session import Refused, Session, SessionState

log = logging.getLogger(__name__)
LINUX_TOOL_DEFINITIONS = tuple(
    tool.model_copy(
        update={
            "description": f"{tool.description} Linux Wayland v1 does not detect physical mouse takeover; "
            "run actions only while the desktop is idle."
        }
    )
    if tool.name == "act"
    else tool
    for tool in TOOL_DEFINITIONS
)


class LinuxBackend(Backend, Protocol):
    mouse: RawMouse
    takeover_s: float

    def new_session(self) -> Session: ...

    def watch_user_mouse(self, on_user_mouse: Callable[[float], None]) -> object: ...

    def release_all(self) -> None: ...


class LiveSession(NamedTuple):
    session: Session
    watch: object
    player: Player


class WaylandSessionHost:
    def __init__(self, backend: LinuxBackend, *, wait_ready: Callable[[Session], None] = open_and_wait) -> None:
        self.backend = backend
        self.wait_ready = wait_ready
        self.lifecycle = threading.RLock()
        self.guard = threading.RLock()
        self.live: LiveSession | None = None
        self.ended: SessionState | None = None

    def held(self) -> bool:
        with self.guard:
            return self.live is not None

    def player_for_act(self) -> tuple[Player, bool]:
        with self.lifecycle:
            with self.guard:
                live, ended = self.live, self.ended
            if live is None:
                return self.open(), True
            if ended is not None:
                raise Refused(f"the session ended ({ended.shown()}). Call close, then act to start a new session")
            return live.player, False

    def open(self) -> Player:
        with self.lifecycle:
            if self.held():
                raise Refused("a session is held; call close first")
            session: Session | None = None
            watch: object | None = None
            try:
                watch = self.backend.watch_user_mouse(lambda _at: None)
                session = self.backend.new_session()
                self.wait_ready(session)
                with self.guard:
                    self.ended = None
                    player = Player(
                        session,
                        self.backend.mouse,
                        self.backend,
                        lambda state: self.on_ended(session, watch, state),
                        self.backend.takeover_s,
                    )
                    self.live = LiveSession(session, watch, player)
            except BaseException:
                self.free(session, watch)
                raise
            return player

    def free(self, session: Session | None, watch: object | None, *, release: bool = True) -> None:
        with ExitStack() as frees:
            if release:
                frees.callback(self.backend.release_all)
            if session is not None:
                frees.callback(session.close)
            if watch is not None:
                frees.callback(watch.stop)

    def on_ended(self, session: Session, watch: object, state: SessionState) -> None:
        with self.guard:
            self.ended = state
        log.info("The session ended: %s", state.shown())
        try:
            self.free(session, watch)
        except Exception:
            log.exception("closing the ended Wayland session failed")

    def ended_state(self) -> SessionState | None:
        with self.guard:
            return self.ended

    def keepalive(self) -> None:
        with self.guard:
            live, ended = self.live, self.ended
        if live is not None and ended is None:
            live.session.keepalive()

    def close(self) -> int | None:
        with self.lifecycle:
            with self.guard:
                live = self.live
            if live is None:
                return None
            live.player.request_stop()
            with ExitStack() as teardown:
                teardown.callback(self._clear_live)
                teardown.callback(self.backend.release_all)
                teardown.callback(live.player.shutdown)
                self.free(live.session, live.watch, release=False)
            return live.player.played_pointer_count()

    def _clear_live(self) -> None:
        with self.guard:
            self.live = None
            self.ended = None


class WaylandApp:
    def __init__(self, backend: LinuxBackend | None = None) -> None:
        self.backend = ClientBackend() if backend is None else backend
        self.key = SimpleNamespace(require=lambda: None)
        self.host: SessionHost = WaylandSessionHost(self.backend)
        self.tools = SessionTools(self.host, self.backend, self.key, lambda _count: None)

    async def call_tool(self, name: str, arguments: dict) -> list[types.ContentBlock]:
        if name not in SESSION_TOOL_NAMES:
            raise ValueError(f"Unknown tool: {name}")
        return await self.tools.call(name, arguments)

    def close(self) -> None:
        self.host.close()


def build_server(app: WaylandApp) -> Server:
    server = Server("dexter-mcp-linux", version=__version__)

    @server.list_tools()
    async def list_tools() -> list[types.Tool]:
        return list(LINUX_TOOL_DEFINITIONS)

    @server.call_tool(validate_input=False)
    async def call_tool(name: str, arguments: dict) -> list[types.ContentBlock]:
        return await app.call_tool(name, arguments)

    return server


async def serve(server: Server) -> None:
    async with stdio_server() as (read_stream, write_stream):
        await server.run(read_stream, write_stream, server.create_initialization_options())


def main() -> None:
    logging.basicConfig(stream=sys.stderr, level=logging.INFO)
    try:
        server_url()
        server_key()
        app = WaylandApp()
    except (ImportError, OSError, RuntimeError, ValueError) as error:
        raise SystemExit(str(error)) from error
    atexit.register(app.close)
    anyio.run(serve, build_server(app))


if __name__ == "__main__":
    main()
