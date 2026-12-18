"""A session-owned, optional Qt indicator. No Qt imports in the input process."""

import json
import logging
import os
import re
import socket
import subprocess
import threading
import time
from pathlib import Path

from dexter_client.actions import Action, Click, Drag, Key, Move, Pointer, Scroll, Type, Wait
from dexter_client.feedback import FeedbackDesktop
from vla_client.screen import Desktop, ScreenPoint

log = logging.getLogger(__name__)
UI = Path(__file__).with_name("overlay_ui.py")
DISPLAY_ENV = ("DISPLAY", "XAUTHORITY", "WAYLAND_DISPLAY", "XDG_RUNTIME_DIR", "DBUS_SESSION_BUS_ADDRESS", "HOME", "LANG")
RING_LINGER_S = 0.14
PREVIEW_CHARS = 72
# Suppress common credentials before sending anything to the Qt process.
# A generic desktop client cannot reliably detect a password field.
SECRET = re.compile(
    r"(?i)(?:\b(?:password|passwd|пароль|secret|token|api[_-]?key|authorization)\s*[:=]"
    r"|\bbearer\s+|-----BEGIN [^\n]*PRIVATE KEY|\b(?:sk-|gh[pousr]_|github_pat_|xox[baprs]-)\S+"
    r"|^[0-9]{4,8}$|[a-z0-9_+/=-]{32,})"
)


def preview(text: str) -> str:
    if SECRET.search(text.strip()):
        return "••••"
    line = " ".join(text.split())
    line = "".join(c for c in line if c.isprintable())
    return line if len(line) <= PREVIEW_CHARS else line[: PREVIEW_CHARS - 1] + "…"


def coords(point: ScreenPoint) -> str:
    return f"({point.x}, {point.y})"


def typed_text(action: Type) -> str:
    if action.sensitive or os.environ.get("DEXTER_OVERLAY_TEXT") == "0":
        return "••••"
    return f"“{preview(action.text)}”"


def label(action: Action | str, point: ScreenPoint | None, detail: str) -> tuple[str, str]:
    if isinstance(action, Pointer):
        target = f"{coords(point)}  " if point else ""
        return "Pointer", target + preview(action.instruction)
    if isinstance(action, Type):
        return "Type", typed_text(action)
    if isinstance(action, Click):
        button = "Right-click" if action.button == "right" else "Click"
        count = f" ×{action.count}" if action.count > 1 else ""
        return button + count, coords(action.at)
    if isinstance(action, Drag):
        return "Drag", f"{coords(action.start)} → {coords(action.end)}"
    if isinstance(action, Move):
        return "Move", coords(action.to)
    if isinstance(action, Scroll):
        direction = "↓" if action.notches < 0 else "↑"
        return "Scroll", f"{direction} {abs(action.notches)}   {coords(action.at)}"
    if isinstance(action, Key):
        return "Press", preview(" + ".join(k.capitalize() for k in action.keys))
    if isinstance(action, Wait):
        return "Wait", f"{action.seconds:g} s"
    if action == "window":
        return "Window", preview(detail)
    return "Action", ""


def with_feedback(desktop: Desktop, *, enabled_by_default: bool = True) -> Desktop:
    if isinstance(desktop, FeedbackDesktop):
        return desktop
    default = "1" if enabled_by_default else "0"
    smooth = os.environ.get("DEXTER_SMOOTH_MOUSE", default) == "1"
    mode = os.environ.get("DEXTER_OVERLAY", default)
    indicator = Overlay(mode, wayland=hasattr(desktop, "link")) if mode in ("1", "ring", "badge") else None
    if not smooth and indicator is None:
        return desktop
    # KDE's first capture rectangle can include gaps between outputs.
    displays = getattr(getattr(desktop, "workspace", None), "available", ())
    return FeedbackDesktop(
        desktop,
        smooth=smooth,
        indicator=indicator,
        displays=displays,
        indicate_model=os.environ.get("DEXTER_OVERLAY_VLA") == "1",
    )


class Overlay:
    def __init__(self, mode: str, *, wayland: bool) -> None:
        self.mode = mode
        self.wayland = wayland
        self.process: subprocess.Popen | None = None
        self.channel: socket.socket | None = None
        self.closed = False

    def start(self) -> None:
        environment = {key: os.environ[key] for key in DISPLAY_ENV if key in os.environ}
        # A nested X server can coexist with an unrelated Wayland session.
        environment.pop("DISPLAY" if self.wayland else "WAYLAND_DISPLAY", None)
        if not environment.get("WAYLAND_DISPLAY" if self.wayland else "DISPLAY"):
            self.closed = True
            return
        self.channel, child = socket.socketpair(type=socket.SOCK_SEQPACKET)
        with child:
            self.channel.setblocking(False)
            self.process = subprocess.Popen(
                ["/usr/bin/python3", "-I", str(UI), self.mode],
                stdin=child,
                stdout=subprocess.DEVNULL,
                env=environment,
            )

    def send(self, event: str, *args) -> None:
        if self.closed:
            return
        try:
            if self.channel is None:
                self.start()
            if self.channel is not None:
                self.channel.send(json.dumps([event, *args]).encode("ascii"))
        except OSError as error:
            # Missing optional packages, a crashed compositor, or a full queue must not block input.
            log.warning("Dexter indicator disabled: %s", error)
            self.closed = True
            if self.channel is not None:
                self.channel.close()
                self.channel = None

    def notice(self, action: Action | str, point: ScreenPoint | None, detail: str = "") -> None:
        if self.mode == "ring":
            return
        title, value = label(action, point, detail)
        position = [point.x, point.y] if point else None
        self.send("notice", isinstance(action, Pointer), title, value, position)

    def show(self, tool: str, point: ScreenPoint | None) -> None:
        if self.mode != "badge" and point is not None:
            self.send("ring", point.x, point.y)

    def pause(self) -> None:
        if self.channel is not None:
            self.send("pause")

    def hide(self, *, immediately: bool) -> None:
        if self.channel is not None:
            self.send("clear" if immediately else "finish", time.monotonic() + RING_LINGER_S)

    def close(self) -> None:
        self.closed = True
        if self.channel is not None:
            self.channel.close()
            self.channel = None
        if self.process is not None:
            try:
                self.process.wait(timeout=0.1)
            except subprocess.TimeoutExpired:
                # The input session can release its lock immediately while the
                # last notices finish their normal lifetime in the helper.
                threading.Thread(target=reap, args=(self.process,), daemon=True).start()


def reap(process: subprocess.Popen) -> None:
    try:
        process.wait(timeout=4)
    except subprocess.TimeoutExpired:
        process.kill()
        process.wait()
