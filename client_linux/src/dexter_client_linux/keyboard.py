"""Keyboard for the dshcu stack: /dev/uinput keys plus a Wayland clipboard.

Dexter-1 itself is mouse-only, so typing is a harness-level tool, not a model action.
Text goes through the clipboard plus Ctrl+V because the box may run any keyboard layout
(this one runs ru): a physical KeyA would produce "ф" if it were typed as keys.
Chords take physical evdev names, so "ctrl+a" is Ctrl and the A key wherever the layout
puts it -- which is exactly what applications expect.
"""
from __future__ import annotations

import os
import subprocess
import threading
import time
from collections.abc import Sequence

from .uinput import Device

WAYLAND_DIR = f"/run/user/{os.getuid()}"

KEYS = {
    "esc": 1, "escape": 1, "1": 2, "2": 3, "3": 4, "4": 5, "5": 6, "6": 7, "7": 8,
    "8": 9, "9": 10, "0": 11, "minus": 12, "equal": 13, "backspace": 14, "tab": 15,
    "q": 16, "w": 17, "e": 18, "r": 19, "t": 20, "y": 21, "u": 22, "i": 23, "o": 24,
    "p": 25, "leftbrace": 26, "rightbrace": 27, "enter": 28, "return": 28,
    "ctrl": 29, "leftctrl": 29, "a": 30, "s": 31, "d": 32, "f": 33, "g": 34, "h": 35,
    "j": 36, "k": 37, "l": 38, "semicolon": 39, "apostrophe": 40, "grave": 41,
    "shift": 42, "leftshift": 42, "backslash": 43, "z": 44, "x": 45, "c": 46, "v": 47,
    "b": 48, "n": 49, "m": 50, "comma": 51, "dot": 52, "period": 52, "slash": 53,
    "rightshift": 54, "alt": 56, "leftalt": 56, "space": 57, "capslock": 58,
    "f1": 59, "f2": 60, "f3": 61, "f4": 62, "f5": 63, "f6": 64, "f7": 65, "f8": 66,
    "f9": 67, "f10": 68, "f11": 87, "f12": 88, "rightctrl": 97, "rightalt": 100,
    "home": 102, "up": 103, "pageup": 104, "pgup": 104, "left": 105, "right": 106,
    "end": 107, "down": 108, "pagedown": 109, "pgdn": 109, "insert": 110,
    "delete": 111, "del": 111, "super": 125, "meta": 125, "leftmeta": 125,
}


def _wayland_display() -> str | None:
    """The daemon may run without the session env, so look the socket up."""
    env = os.environ.get("WAYLAND_DISPLAY")
    if env and os.path.exists(os.path.join(WAYLAND_DIR, env)):
        return env
    try:
        names = sorted(os.listdir(WAYLAND_DIR))
    except OSError:
        return None
    for name in names:
        if name.startswith("wayland-") and not name.endswith(".lock"):
            return name
    return None


def _wl(args: list[str], text: str | None = None, timeout: float = 2.0,
        capture: bool = True) -> str | None:
    display = _wayland_display()
    if display is None:
        return None
    env = dict(os.environ, WAYLAND_DISPLAY=display)
    # wl-copy forks a daemon that keeps the selection; its inherited stdout pipe never
    # closes, so copying must not use capture_output (the call would block until timeout).
    sink = subprocess.PIPE if capture else subprocess.DEVNULL
    try:
        done = subprocess.run(["wl-" + args[0], *args[1:]],
                              input=text.encode() if text is not None else None,
                              stdout=sink, stderr=subprocess.DEVNULL,
                              timeout=timeout, env=env)
    except (OSError, subprocess.TimeoutExpired):
        return None
    if done.returncode != 0:
        return None
    return (done.stdout or b"").decode("utf-8", "replace") if capture else ""


def get_clipboard() -> str | None:
    return _wl(["paste", "--no-newline"])


def set_clipboard(text: str) -> bool:
    """Copy text and wait until a reader actually sees it."""
    if _wl(["copy"], text, timeout=5.0, capture=False) is None:
        return False
    for _ in range(10):
        if get_clipboard() == text:
            return True
        time.sleep(0.03)
    return False


class UinputKeyboard:
    def __init__(self) -> None:
        self.device = Device("DSH Computer Use Keyboard", product=0x0003,
                             pointer=False, keys=sorted(set(KEYS.values())))
        self._down: set[int] = set()

    def key(self, code: int, down: bool) -> None:
        if down:
            self._down.add(code)
        else:
            self._down.discard(code)
        self.device.emit(0x01, code, 1 if down else 0)
        self.device.sync()

    def tap(self, code: int, hold_s: float = 0.02) -> None:
        self.key(code, True)
        time.sleep(hold_s)
        self.key(code, False)

    def chord(self, names: Sequence[str]) -> None:
        codes = []
        for name in names:
            code = KEYS.get(name.lower())
            if code is None:
                raise KeyError(f"unknown key {name!r}")
            codes.append(code)
        for code in codes:
            self.key(code, True)
            time.sleep(0.03)
        for code in reversed(codes):
            self.key(code, False)
            time.sleep(0.02)

    def release_all(self) -> None:
        for code in list(self._down):
            self.key(code, False)

    def close(self) -> None:
        try:
            self.release_all()
        finally:
            self.device.close()


class Keyboard(UinputKeyboard):
    """Typing facade: text through the clipboard, chords through uinput."""

    def __init__(self, restore_clipboard: bool = True, restore_delay_s: float = 2.0) -> None:
        super().__init__()
        self.restore_clipboard = restore_clipboard
        self.restore_delay_s = restore_delay_s

    def type_text(self, text: str, paste: Sequence[str] = ("ctrl", "v")) -> bool:
        if not text:
            return True
        previous = get_clipboard() if self.restore_clipboard else None
        if not set_clipboard(text):
            return False
        time.sleep(0.05)
        self.chord(paste)
        # The receiving app reads the selection asynchronously: restoring it too early
        # leaves the app with the previous content (seen with Chrome's address bar),
        # so the old clipboard comes back only after a generous pause.
        if previous and self.restore_delay_s > 0:
            threading.Timer(self.restore_delay_s, set_clipboard, args=(previous,)).start()
        return True

    def press_keys(self, keys: Sequence[str]) -> None:
        if isinstance(keys, str):
            keys = [keys]
        self.chord(list(keys))
