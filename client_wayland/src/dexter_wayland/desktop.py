"""Linux desktop input for Wayland UInput and X11 pynput sessions."""

from __future__ import annotations

import atexit
import os
import re
import subprocess
import threading
import time
from collections.abc import Callable, Sequence
from typing import Literal, Protocol

from dexter_base.config import DRAG_HOLD_S, DRAG_STEP_S, DRAG_STEPS, MAX_CLICK_COUNT
from dexter_base.mouse import ButtonName, RawMouse
from vla_client.screen import MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect

Button = Literal["left", "right"]
DISPLAY_FIELDS = 4

KEY_ALIASES = {
    "control": "ctrl",
    "return": "enter",
    "escape": "esc",
    "meta": "super",
    "cmd": "super",
}
KEY_NAMES = {
    "ctrl": "ctrl",
    "shift": "shift",
    "alt": "alt",
    "super": "cmd",
    "enter": "enter",
    "esc": "esc",
    "tab": "tab",
    "space": "space",
    "backspace": "backspace",
    "delete": "delete",
    "insert": "insert",
    "up": "up",
    "down": "down",
    "left": "left",
    "right": "right",
    "home": "home",
    "end": "end",
    "pageup": "page_up",
    "pagedown": "page_down",
    "capslock": "caps_lock",
    "numlock": "num_lock",
    **{f"f{number}": f"f{number}" for number in range(1, 13)},
}

# Linux input-event codes from linux/input-event-codes.h.
YDO_KEYCODES = {
    "ctrl": 29,
    "shift": 42,
    "alt": 56,
    "super": 125,
    "enter": 28,
    "esc": 1,
    "tab": 15,
    "space": 57,
    "backspace": 14,
    "delete": 111,
    "insert": 110,
    "up": 103,
    "down": 108,
    "left": 105,
    "right": 106,
    "home": 102,
    "end": 107,
    "pageup": 104,
    "pagedown": 109,
    "capslock": 58,
    "numlock": 69,
    **{f"f{number}": code for number, code in enumerate(range(59, 69), 1)},
    "f11": 87,
    "f12": 88,
    "minus": 12,
    "equal": 13,
    "leftbracket": 26,
    "rightbracket": 27,
    "backslash": 43,
    "semicolon": 39,
    "apostrophe": 40,
    "grave": 41,
    "comma": 51,
    "dot": 52,
    "slash": 53,
}
YDO_KEYCODES.update(
    dict(
        zip(
            "qwertyuiopasdfghjklzxcvbnm1234567890",
            [16, 17, 18, 19, 20, 21, 22, 23, 24, 25, 30, 31, 32, 33, 34, 35, 36, 37, 38, 44, 45, 46, 47, 48, 49, 50]
            + list(range(2, 11))
            + [11],
            strict=True,
        )
    )
)
YDO_CHARCODES = {char: (code,) for char, code in YDO_KEYCODES.items() if len(char) == 1}
YDO_CHARCODES.update(
    {
        " ": (YDO_KEYCODES["space"],),
        "\n": (YDO_KEYCODES["enter"],),
        "\r": (YDO_KEYCODES["enter"],),
        "\t": (YDO_KEYCODES["tab"],),
        "\b": (YDO_KEYCODES["backspace"],),
        "'": (YDO_KEYCODES["apostrophe"],),
        ",": (YDO_KEYCODES["comma"],),
        "-": (YDO_KEYCODES["minus"],),
        ".": (YDO_KEYCODES["dot"],),
        "/": (YDO_KEYCODES["slash"],),
        ";": (YDO_KEYCODES["semicolon"],),
        "=": (YDO_KEYCODES["equal"],),
        "[": (YDO_KEYCODES["leftbracket"],),
        "]": (YDO_KEYCODES["rightbracket"],),
        "\\": (YDO_KEYCODES["backslash"],),
        "`": (YDO_KEYCODES["grave"],),
    }
)
YDO_CHARCODES.update({char.upper(): (42, code) for char, (code,) in YDO_CHARCODES.copy().items() if char.isalpha()})
YDO_SHIFTED_CHARACTERS = {
    "!": "1",
    '"': "apostrophe",
    "#": "3",
    "$": "4",
    "%": "5",
    "&": "7",
    "(": "9",
    ")": "0",
    "*": "8",
    "+": "equal",
    ":": "semicolon",
    "<": "comma",
    ">": "dot",
    "?": "slash",
    "@": "2",
    "^": "6",
    "_": "minus",
    "{": "leftbracket",
    "|": "backslash",
    "}": "rightbracket",
    "~": "grave",
}
YDO_CHARCODES.update({char: (42, YDO_KEYCODES[name]) for char, name in YDO_SHIFTED_CHARACTERS.items()})


class InputBackend(Protocol):
    def move(self, to: ScreenPoint) -> None: ...

    def down(self, button: Button) -> None: ...

    def up(self, button: Button) -> None: ...

    def scroll(self, ticks: int) -> None: ...

    def type_text(self, text: str) -> None: ...

    def press_keys(self, keys: Sequence[str]) -> None: ...


class PynputInput:
    """X11 input through pynput. Does not move the pointer on Wayland."""

    def __init__(self) -> None:
        from pynput import keyboard, mouse  # noqa: PLC0415

        self._mouse = mouse.Controller()
        self._keyboard = keyboard.Controller()
        self._key = keyboard.Key

    def move(self, to: ScreenPoint) -> None:
        self._mouse.position = (to.x, to.y)

    def down(self, button: Button) -> None:
        self._mouse.press(self._mouse_button(button))

    def up(self, button: Button) -> None:
        self._mouse.release(self._mouse_button(button))

    def _mouse_button(self, button: Button):
        from pynput.mouse import Button as PynputButton  # noqa: PLC0415

        return PynputButton.left if button == "left" else PynputButton.right

    def scroll(self, ticks: int) -> None:
        if ticks:
            self._mouse.scroll(0, ticks)

    def type_text(self, text: str) -> None:
        self._keyboard.write(text)

    def press_keys(self, keys: Sequence[str]) -> None:
        held = []
        try:
            for key in keys:
                target = self._resolve_key(key)
                self._keyboard.press(target)
                held.append(target)
        finally:
            for target in reversed(held):
                self._keyboard.release(target)

    def _resolve_key(self, key: str):
        name = KEY_ALIASES.get(key.lower(), key if len(key) == 1 else key.lower())
        if len(name) == 1:
            return name
        target = getattr(self._key, KEY_NAMES.get(name, name), None)
        if target is None:
            raise ValueError(f"pynput has no key mapping for {key!r}")
        return target


class YdotoolInput:
    """Fallback input through the user's ydotool daemon."""

    def __init__(self, socket: str | None = None) -> None:
        self.socket = socket or os.environ.get("YDOTOOL_SOCKET", "/tmp/.ydotool_socket")
        self.held: set[Button] = set()

    def run(self, *args: str) -> None:
        env = dict(os.environ, YDOTOOL_SOCKET=self.socket)
        subprocess.run(["ydotool", *args], env=env, check=True, stdout=subprocess.DEVNULL, timeout=10)

    def move(self, to: ScreenPoint) -> None:
        self.run("mousemove", "--absolute", "-x", str(to.x), "-y", str(to.y))

    def down(self, button: Button) -> None:
        if button not in self.held:
            self.run("click", "0x40" if button == "left" else "0x41")
            self.held.add(button)

    def up(self, button: Button) -> None:
        if button in self.held:
            self.run("click", "0x80" if button == "left" else "0x81")
            self.held.discard(button)

    def scroll(self, ticks: int) -> None:
        if ticks:
            self.run("mousemove", "--wheel", "-y", str(int(ticks)))

    def type_text(self, text: str) -> None:
        if text:
            self.run("type", "-d", "12", "--", text)

    def press_keys(self, keys: Sequence[str]) -> None:
        codes: list[int] = []
        for key in keys:
            name = KEY_ALIASES.get(key.lower(), key if len(key) == 1 else key.lower())
            mapped = YDO_CHARCODES.get(name) if len(name) == 1 else None
            if mapped is not None:
                codes.extend(code for code in mapped if code not in codes)
            elif name not in YDO_KEYCODES:
                raise ValueError(f"ydotool has no keycode mapping for {key!r}")
            else:
                code = YDO_KEYCODES[name]
                if code not in codes:
                    codes.append(code)
        events = [f"{code}:1" for code in codes] + [f"{code}:0" for code in reversed(codes)]
        if events:
            self.run("key", *events)


class UInputAbsoluteInput:
    """One persistent absolute device, shared by the Wayland client process."""

    def __init__(
        self,
        width: int = 1920,
        height: int = 1080,
        name: str = "DexterAbsInput",
        origin_x: int = 0,
        origin_y: int = 0,
    ) -> None:
        try:
            from evdev import AbsInfo, UInput  # noqa: PLC0415
            from evdev import ecodes as e  # noqa: PLC0415
        except ImportError as error:
            raise RuntimeError("the uinput backend needs evdev; reinstall dexter-client-wayland") from error

        if width <= 0 or height <= 0:
            raise ValueError("the uinput display width and height must be positive")
        self._e = e
        self._charmap = self._build_charmap(e)
        self._keymap = self._build_keymap(e)
        all_keys = sorted({code for codes in self._charmap.values() for code in codes} | set(self._keymap.values()))
        caps = {
            e.EV_ABS: [(e.ABS_X, AbsInfo(0, 0, width - 1, 0, 0, 0)), (e.ABS_Y, AbsInfo(0, 0, height - 1, 0, 0, 0))],
            e.EV_REL: [e.REL_WHEEL],
            e.EV_KEY: [e.BTN_LEFT, e.BTN_RIGHT, e.BTN_MIDDLE, *all_keys],
        }
        try:
            self._dev = UInput(caps, name=name, phys="dexter-abs-input")
        except OSError as error:
            if error.errno in (1, 13, 2):
                raise RuntimeError(
                    "cannot open /dev/uinput; enable the uinput module and grant this login access through the "
                    "input group or a udev rule, then log in again"
                ) from error
            raise
        self._w, self._h = width, height
        self._origin_x, self._origin_y = origin_x, origin_y
        self._lock = threading.RLock()
        self._closed = False
        atexit.register(self.close)
        time.sleep(0.6)  # let KWin/libinput enumerate this process's device

    @staticmethod
    def _build_charmap(e) -> dict[str, list[int]]:
        charmap = {ch: [getattr(e, f"KEY_{ch.upper()}")] for ch in "abcdefghijklmnopqrstuvwxyz"}
        charmap.update({ch: [e.KEY_LEFTSHIFT, getattr(e, f"KEY_{ch}")] for ch in "ABCDEFGHIJKLMNOPQRSTUVWXYZ"})
        charmap.update({ch: [getattr(e, f"KEY_{ch}")] for ch in "0123456789"})
        pairs = {
            " ": "SPACE",
            "'": "APOSTROPHE",
            ",": "COMMA",
            "-": "MINUS",
            ".": "DOT",
            "/": "SLASH",
            ";": "SEMICOLON",
            "=": "EQUAL",
            "[": "LEFTBRACE",
            "]": "RIGHTBRACE",
            "\\": "BACKSLASH",
            "`": "GRAVE",
        }
        charmap.update({ch: [getattr(e, f"KEY_{code}")] for ch, code in pairs.items()})
        shifted = {
            "!": "1",
            '"': "APOSTROPHE",
            "#": "3",
            "$": "4",
            "%": "5",
            "&": "7",
            "(": "9",
            ")": "0",
            "*": "8",
            "+": "EQUAL",
            ":": "SEMICOLON",
            "<": "COMMA",
            ">": "DOT",
            "?": "SLASH",
            "@": "2",
            "^": "6",
            "_": "MINUS",
            "{": "LEFTBRACE",
            "|": "BACKSLASH",
            "}": "RIGHTBRACE",
            "~": "GRAVE",
        }
        charmap.update({ch: [e.KEY_LEFTSHIFT, getattr(e, f"KEY_{code}")] for ch, code in shifted.items()})
        charmap.update({"\n": [e.KEY_ENTER], "\r": [e.KEY_ENTER], "\t": [e.KEY_TAB], "\b": [e.KEY_BACKSPACE]})
        return charmap

    @staticmethod
    def _build_keymap(e) -> dict[str, int]:
        names = {
            "ctrl": "LEFTCTRL",
            "shift": "LEFTSHIFT",
            "alt": "LEFTALT",
            "super": "LEFTMETA",
            "enter": "ENTER",
            "esc": "ESC",
            "tab": "TAB",
            "space": "SPACE",
            "backspace": "BACKSPACE",
            "delete": "DELETE",
            "insert": "INSERT",
            "up": "UP",
            "down": "DOWN",
            "left": "LEFT",
            "right": "RIGHT",
            "home": "HOME",
            "end": "END",
            "pageup": "PAGEUP",
            "pagedown": "PAGEDOWN",
            "capslock": "CAPSLOCK",
            "numlock": "NUMLOCK",
        }
        keymap = {name: getattr(e, f"KEY_{code}") for name, code in names.items()}
        keymap.update({f"f{number}": getattr(e, f"KEY_F{number}") for number in range(1, 13)})
        for ch in "abcdefghijklmnopqrstuvwxyz0123456789":
            keymap[ch] = getattr(e, f"KEY_{ch.upper()}")
        for name, code in {
            "minus": "MINUS",
            "equal": "EQUAL",
            "leftbracket": "LEFTBRACE",
            "rightbracket": "RIGHTBRACE",
            "backslash": "BACKSLASH",
            "semicolon": "SEMICOLON",
            "apostrophe": "APOSTROPHE",
            "grave": "GRAVE",
            "comma": "COMMA",
            "dot": "DOT",
            "slash": "SLASH",
        }.items():
            keymap[name] = getattr(e, f"KEY_{code}")
        return keymap

    def close(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                self._dev.close()
            except OSError:
                pass

    def _send(self, events: list[tuple[int, int, int]]) -> None:
        with self._lock:
            if self._closed:
                raise RuntimeError("the uinput device is closed")
            for event_type, code, value in events:
                self._dev.write(event_type, code, value)
            self._dev.syn()

    def move(self, to: ScreenPoint) -> None:
        x = max(0, min(self._w - 1, int(to.x) - self._origin_x))
        y = max(0, min(self._h - 1, int(to.y) - self._origin_y))
        self._send([(self._e.EV_ABS, self._e.ABS_X, x), (self._e.EV_ABS, self._e.ABS_Y, y)])

    def _button(self, button: Button) -> int:
        return {"left": self._e.BTN_LEFT, "right": self._e.BTN_RIGHT, "middle": self._e.BTN_MIDDLE}[button]

    def down(self, button: Button) -> None:
        self._send([(self._e.EV_KEY, self._button(button), 1)])

    def up(self, button: Button) -> None:
        self._send([(self._e.EV_KEY, self._button(button), 0)])

    def scroll(self, ticks: int) -> None:
        for _ in range(abs(int(ticks))):
            self._send([(self._e.EV_REL, self._e.REL_WHEEL, 1 if ticks > 0 else -1)])

    def type_text(self, text: str) -> None:
        unsupported = next((char for char in text if char not in self._charmap), None)
        if unsupported is not None:
            raise ValueError(f"uinput cannot type {unsupported!r}; use ASCII text")
        for char in text:
            codes = self._charmap[char]
            self._send(
                [(self._e.EV_KEY, code, 1) for code in codes]
                + [(self._e.EV_KEY, code, 0) for code in reversed(codes)]
            )
            time.sleep(0.012)

    def press_keys(self, keys: Sequence[str]) -> None:
        codes = []
        for key in keys:
            name = KEY_ALIASES.get(key.lower(), key if len(key) == 1 else key.lower())
            mapped = self._charmap.get(name) if len(name) == 1 else None
            if mapped is None:
                code = self._keymap.get(name)
                if code is None:
                    raise ValueError(f"uinput has no keycode mapping for {name!r}")
                mapped = [code]
            codes.extend(code for code in mapped if code not in codes)
        self._send([(self._e.EV_KEY, code, 1) for code in codes] + [(self._e.EV_KEY, code, 0) for code in reversed(codes)])


def display_rects() -> tuple[Rect, ...]:
    configured = os.environ.get("DEXTER_DISPLAY")
    if configured:
        try:
            values = tuple(int(part.strip()) for part in configured.split(","))
        except ValueError as error:
            raise ValueError("DEXTER_DISPLAY must be x,y,width,height using integers") from error
        if len(values) != DISPLAY_FIELDS or values[2] <= 0 or values[3] <= 0:
            raise ValueError("DEXTER_DISPLAY must be x,y,width,height with positive width and height")
        return (Rect(*values),)
    try:
        output = subprocess.run(["xrandr", "--current"], check=True, capture_output=True, text=True).stdout
    except (OSError, subprocess.CalledProcessError):
        raise RuntimeError("could not detect display geometry; set DEXTER_DISPLAY=x,y,width,height") from None
    displays = []
    for line in output.splitlines():
        if " connected " not in line:
            continue
        match = re.search(r"(\d+)x(\d+)\+(\d+)\+(\d+)", line)
        if match:
            width, height, x, y = (int(part) for part in match.groups())
            displays.append((" primary " in f" {line} ", Rect(x, y, width, height)))
    if not displays:
        raise RuntimeError("could not detect display geometry; set DEXTER_DISPLAY=x,y,width,height")
    primary = next((rect for is_primary, rect in displays if is_primary), displays[0][1])
    return (primary,)


def is_wayland() -> bool:
    return os.environ.get("XDG_SESSION_TYPE") == "wayland" or bool(os.environ.get("WAYLAND_DISPLAY"))


def input_kind(kind: str | None = None) -> str:
    chosen = kind or os.environ.get("DEXTER_LINUX_INPUT", "auto")
    if chosen == "auto":
        return "uinput" if is_wayland() else "pynput"
    if chosen not in {"uinput", "ydotool", "pynput"}:
        raise ValueError(f"unknown Linux input backend {chosen!r}; use uinput, ydotool or pynput")
    return chosen


def make_input(kind: str | None = None, rect: Rect | None = None) -> InputBackend:
    chosen = input_kind(kind)
    if chosen == "uinput":
        display = rect or display_rects()[0]
        return UInputAbsoluteInput(display.w, display.h, origin_x=display.x, origin_y=display.y)
    if chosen == "ydotool":
        return YdotoolInput()
    return PynputInput()


def capture_command() -> str:
    return os.environ.get(
        "DEXTER_CAPTURE_COMMAND",
        "spectacle -b -n -o {path}" if is_wayland() else "import -window root {path}",
    )


class LinuxDesktop:
    """Desktop implementation over a single screen and a pluggable input backend."""

    def __init__(
        self,
        input_backend: InputBackend | None = None,
        displays: tuple[Rect, ...] | None = None,
    ) -> None:
        self._displays = display_rects() if displays is None else displays
        if not self._displays:
            raise RuntimeError("no display found")
        self.display = self._displays[0]
        self.input = make_input(rect=self.display) if input_backend is None else input_backend
        self._position = ScreenPoint(self.display.x, self.display.y)
        self._left = False
        self._right = False

    def display_rects(self) -> tuple[Rect, ...]:
        return self._displays

    def list_windows(self) -> tuple[WindowInfo, ...]:
        # shortcut: window discovery is unavailable in v1, add a compositor API when one is stable.
        return ()

    def position(self) -> ScreenPoint:
        return self._position

    def apply(self, command: MouseCommand) -> None:
        self.input.move(command.position)
        self._position = command.position
        if command.left_down != self._left:
            (self.input.down if command.left_down else self.input.up)("left")
        if command.right_down != self._right:
            (self.input.down if command.right_down else self.input.up)("right")
        self._left, self._right = command.left_down, command.right_down
        if command.scroll_ticks:
            self.input.scroll(command.scroll_ticks)
            time.sleep(0.01)

    def release_all(self) -> None:
        self.input.up("left")
        self.input.up("right")
        self._left = self._right = False

    def type_text(self, text: str) -> None:
        self.input.type_text(text)

    def press_keys(self, keys: Sequence[str]) -> None:
        self.input.press_keys(keys)


class LinuxMouse(RawMouse):
    def __init__(self, desktop: LinuxDesktop, sleep: Callable[[float], None] = time.sleep) -> None:
        self.desktop = desktop
        self.sleep = sleep

    def move(self, to: ScreenPoint) -> None:
        self.desktop.apply(MouseCommand(to, self.desktop._left, self.desktop._right, 0))

    def click(self, at: ScreenPoint, button: ButtonName, count: int) -> None:
        if not 1 <= count <= MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {MAX_CLICK_COUNT}")
        self.move(at)
        left, right = self.desktop._left, self.desktop._right
        for _ in range(count):
            self.desktop.apply(MouseCommand(at, left or button == "left", right or button == "right", 0))
            try:
                self.sleep(0.05)
            finally:
                self.desktop.apply(MouseCommand(at, left, right, 0))

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None:
        self.move(start)
        left, right = self.desktop._left, self.desktop._right
        self.desktop.apply(MouseCommand(start, True, right, 0))
        last = start
        try:
            self.sleep(DRAG_HOLD_S)
            for step in range(1, DRAG_STEPS + 1):
                last = ScreenPoint(
                    round(start.x + (end.x - start.x) * step / DRAG_STEPS),
                    round(start.y + (end.y - start.y) * step / DRAG_STEPS),
                )
                self.desktop.apply(MouseCommand(last, True, right, 0))
                self.sleep(DRAG_STEP_S)
        finally:
            self.desktop.apply(MouseCommand(last, left, right, 0))
