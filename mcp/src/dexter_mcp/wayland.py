"""Linux MCP entrypoint using the shared Dexter action player."""

from __future__ import annotations

import atexit
import logging
import os
import shlex
import shutil
import sys
import threading
from collections.abc import Callable
from contextlib import ExitStack
from typing import Protocol

import anyio
from mcp.server.lowlevel import Server
from mcp.server.stdio import stdio_server

from dexter_base.mouse import RawMouse
from dexter_base.player import Player
from dexter_mcp.tools import SESSION_TOOL_NAMES, TOOL_DEFINITIONS, Backend, SessionHost, SessionTools
from dexter_wayland import __version__
from dexter_wayland.desktop import capture_command, display_rects, input_kind
from dexter_wayland.session import NoopMouseWatch, open_and_wait, server_key, server_url
from dexter_wayland.session import WaylandBackend as ClientBackend
from mcp import types
from vla_client.session import Refused, Session, SessionState

log = logging.getLogger(__name__)
UINPUT_HINT = (
    "enable /dev/uinput and grant this login access through the input group or a udev rule, then log in again"
)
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

    def watch_user_mouse(self, on_user_mouse: Callable[[float], None]) -> NoopMouseWatch: ...

    def release_all(self) -> None: ...


def validate_capture_command(command: str) -> None:
    if "{path}" not in command:
        raise ValueError("DEXTER_CAPTURE_COMMAND must include {path}, where the command writes its PNG")
    try:
        args = shlex.split(command)
    except ValueError as error:
        raise ValueError(f"DEXTER_CAPTURE_COMMAND is invalid: {error}") from error
    if not args:
        raise ValueError("DEXTER_CAPTURE_COMMAND is empty")
    executable = args[0]
    if shutil.which(executable) is None:
        raise ValueError(f"capture command {executable!r} was not found in PATH")


def validate_environment() -> None:
    server_url()
    server_key()
    display_rects()
    validate_capture_command(capture_command())
    selected = input_kind()
    if selected == "uinput" and not os.access("/dev/uinput", os.W_OK):
        raise RuntimeError(f"/dev/uinput is missing or not writable; {UINPUT_HINT}")
    if selected == "ydotool" and shutil.which("ydotool") is None:
        raise RuntimeError("DEXTER_LINUX_INPUT=ydotool but ydotool is not installed or missing from PATH")


class LinuxKeyStatus:
    def require(self) -> None:
        return None


class LiveSession:
    def __init__(self, session: Session, watch: NoopMouseWatch, player: Player) -> None:
        self.session = session
        self.watch = watch
        self.player = player


class WaylandSessionHost:
    def __init__(self, backend: LinuxBackend, *, wait_ready: Callable[[Session], None] = open_and_wait) -> None:
        self.backend = backend
        self.wait_ready = wait_ready
        self.lifecycle = threading.RLock()
        self.guard = threading.Lock()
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
            watch: NoopMouseWatch | None = None
            try:
                watch = self.backend.watch_user_mouse(self.user_mouse)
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

    def free(self, session: Session | None, watch: NoopMouseWatch | None, *, release: bool = True) -> None:
        with ExitStack() as frees:
            if release:
                frees.callback(self.backend.release_all)
            if session is not None:
                frees.callback(session.close)
            if watch is not None:
                frees.callback(watch.stop)

    def user_mouse(self, at: float) -> None:
        with self.guard:
            live = self.live
        if live is not None:
            live.player.user_mouse(at)

    def on_ended(self, session: Session, watch: NoopMouseWatch, state: SessionState) -> None:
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
            try:
                self.free(live.session, live.watch, release=False)
            finally:
                try:
                    live.player.shutdown()
                finally:
                    try:
                        self.backend.release_all()
                    finally:
                        with self.guard:
                            self.live = None
                            self.ended = None
            return live.player.played_pointer_count()


class WaylandApp:
    def __init__(self, backend: LinuxBackend | None = None) -> None:
        self.backend = ClientBackend() if backend is None else backend
        self.key = LinuxKeyStatus()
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
        validate_environment()
        app = WaylandApp()
    except (RuntimeError, ValueError) as error:
        raise SystemExit(str(error)) from error
    atexit.register(app.close)
    anyio.run(serve, build_server(app))


if __name__ == "__main__":
    main()
