"""ScreenCast-only access for the explicit uinput backend."""

import os
import threading
from contextlib import ExitStack

import numpy as np
from PIL import Image

from dexter_adapter_linux.kde.windows import Workspace, bounds
from dexter_adapter_linux.wayland.capture import WaylandFrameSource, WaylandStream
from dexter_adapter_linux.wayland.link import Link
from dexter_adapter_linux.wayland.portal import (
    CURSOR_HIDDEN,
    PERSIST_UNTIL_REVOKED,
    PORTAL_PATH,
    SCREEN_CAST,
    SESSION_INTERFACE,
    SOURCE_MONITOR,
    Bus,
    PortalDenied,
    PortalSession,
    PortalUnsupported,
    require_response,
    stream_of,
)
from dexter_adapter_linux.wayland.tokens import RestoreTokenStore
from vla_client.screen import FrameSource, PixelFrameSource, ScreenStream, StreamFrame
from vla_protocol import Rect

PERSIST_VERSION = 4


class Screens(Link):
    def __init__(self, portal: PortalSession, tokens: RestoreTokenStore, child_command: list[str]) -> None:
        super().__init__(portal, portal.bus, tokens, child_command)
        self.sources: list[Link] = [self]

    def add(self, portal: PortalSession) -> None:
        self.sources.append(Link(portal, self.bus, self.tokens, self.child_command))

    def capture(self) -> FrameSource:
        if len(self.sources) == 1:
            return WaylandFrameSource(self)
        return MonitorFrameSource(self.sources)

    def close(self) -> None:
        if self.closed:
            return
        with ExitStack() as stack:
            # One session handle and bus for all streams. Each child has its
            # own PipeWire connection, not a dup of another client's socket.
            stack.callback(super().close)
            for source in self.sources[1:]:
                stack.callback(os.close, source.portal.pipewire_fd)
                if source.child:
                    stack.callback(source.child.stop)


def select_screens(bus: Bus, handle: str, tokens: RestoreTokenStore) -> dict:
    token = tokens.load()
    options = {
        "types": ("u", SOURCE_MONITOR),
        "multiple": ("b", True),
        "cursor_mode": ("u", CURSOR_HIDDEN),
    }
    if bus.property(SCREEN_CAST, "version") >= PERSIST_VERSION:
        options["persist_mode"] = ("u", PERSIST_UNTIL_REVOKED)
        if token:
            options["restore_token"] = ("s", token)
    try:
        code, _ = bus.request(SCREEN_CAST, "SelectSources", (("o", handle),), options)
        require_response(code, "source")
        code, result = bus.request(SCREEN_CAST, "Start", (("o", handle), ("s", "")), {})
        require_response(code, "start")
    except PortalDenied:
        if token:
            tokens.clear()
        raise
    return result


def open_screens(bus: Bus, tokens: RestoreTokenStore, child_command: list[str], workspace: Workspace) -> Screens:
    revoked = threading.Event()
    screens: Screens | None = None

    def revoke() -> None:
        if screens is None or not screens.closed:
            revoked.set()
            tokens.clear()

    with ExitStack() as stack:
        stack.callback(bus.close)
        code, result = bus.request(SCREEN_CAST, "CreateSession", (), {"session_handle_token": ("s", "dexter")})
        require_response(code, "session")
        handle = result["session_handle"]
        stack.callback(bus.call, handle, SESSION_INTERFACE, "Close", "", ())
        bus.on_session_closed(handle, revoke)
        result = select_screens(bus, handle, tokens)
        streams = []
        for entry in result.get("streams", ()):
            node, rect = stream_of({"streams": [entry]})
            streams.append((node, workspace.monitor(rect, position_known="position" in entry[1])))
        if not streams or len({rect for _, rect in streams}) != len(streams):
            raise PortalUnsupported("select one or more distinct monitors for the KDE session")
        workspace.bind(tuple(rect for _, rect in streams))
        for node, rect in streams:
            (fd,) = bus.call(PORTAL_PATH, SCREEN_CAST, "OpenPipeWireRemote", "oa{sv}", (handle, {}))
            stack.callback(os.close, fd)
            portal = PortalSession(bus, handle, node, rect, fd)
            portal.revoked = revoked
            if screens is None:
                screens = Screens(portal, tokens, child_command)
            else:
                screens.add(portal)
        if result.get("restore_token"):
            tokens.replace(result["restore_token"])
        stack.pop_all()
        return screens


class MonitorFrameSource(PixelFrameSource):
    def __init__(self, sources: list[Link]) -> None:
        super().__init__(MonitorStream(sources))
        self.sources = sources

    def check(self) -> None:
        for source in self.sources:
            source.require_alive()


class MonitorStream(ScreenStream):
    def __init__(self, sources: list[Link]) -> None:
        self.streams = [WaylandStream(source) for source in sources]
        self.display = bounds(tuple(source.display for source in sources))

    def start(self, display: Rect) -> None:
        if self.display != display:
            raise ValueError(f"the shared desktop has changed to {self.display}")
        for stream in self.streams:
            stream.start(stream.provider.display)

    def latest(self) -> StreamFrame:
        # KWin reports logical points. Scale each physical frame independently
        # before composing it, leaving the space between monitors black.
        rect = self.display
        pixels = np.zeros((rect.h, rect.w, 3), dtype=np.uint8)
        frames = [stream.latest() for stream in self.streams]
        for frame in frames:
            d = frame.display
            x, y = d.x - rect.x, d.y - rect.y
            image = frame.pixels
            if image.shape[:2] != (d.h, d.w):
                image = np.asarray(Image.fromarray(image).resize((d.w, d.h), Image.Resampling.BILINEAR))
            pixels[y : y + d.h, x : x + d.w] = image
        return StreamFrame(pixels, min(f.captured_at for f in frames), max(f.number for f in frames), rect)

    def stop(self) -> None:
        for stream in self.streams:
            stream.stop()
