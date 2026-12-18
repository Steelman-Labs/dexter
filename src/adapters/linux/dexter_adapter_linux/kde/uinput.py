"""Optional Linux virtual devices, owned solely by adapter.permissions()."""

import fcntl
import os
import struct
import time
from collections.abc import Iterator
from contextlib import contextmanager

from dexter_adapter_linux.kde.windows import Workspace, bounds
from dexter_adapter_linux.keysyms import keysym_for_key
from dexter_adapter_linux.wayland import config
from vla_client.screen import ScreenPoint

# Linux uinput.h and input-event-codes.h.
EV_SYN, EV_KEY, EV_REL, EV_ABS = 0, 1, 2, 3
ABS_X, ABS_Y, REL_WHEEL = 0, 1, 8
ABS_MAX = 32767
BUS_VIRTUAL = 6
UI_DEV_CREATE, UI_DEV_DESTROY = 0x5501, 0x5502
UI_DEV_SETUP, UI_ABS_SETUP = 0x405C5503, 0x401C5504
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT = 0x40045564, 0x40045565, 0x40045566
UI_SET_ABSBIT, UI_SET_PROPBIT = 0x40045567, 0x4004556E

KEYS = {
    **{c: i for i, c in enumerate("1234567890-=", 2)},
    **{c: i for i, c in enumerate("qwertyuiop[]", 16)},
    **{c: i for i, c in enumerate("asdfghjkl;'\x60", 30)},
    **{c: i for i, c in enumerate("zxcvbnm,./", 44)},
    **{f"f{n}": code for n, code in enumerate((*range(59, 69), 87, 88, *range(183, 191)), 1)},
    "esc": 1,
    "backspace": 14,
    "tab": 15,
    "enter": 28,
    "ctrl": 29,
    "shift": 42,
    "\\": 43,
    "shift_r": 54,
    "alt": 56,
    "space": 57,
    "caps_lock": 58,
    "num_lock": 69,
    "scroll_lock": 70,
    "ctrl_r": 97,
    "print_screen": 99,
    "alt_r": 100,
    "alt_gr": 100,
    "home": 102,
    "up": 103,
    "page_up": 104,
    "left": 105,
    "right": 106,
    "end": 107,
    "down": 108,
    "page_down": 109,
    "insert": 110,
    "delete": 111,
    "media_volume_mute": 113,
    "media_volume_down": 114,
    "media_volume_up": 115,
    "pause": 119,
    "cmd": 125,
    "cmd_r": 126,
    "menu": 127,
    "media_next": 163,
    "media_play_pause": 164,
    "media_previous": 165,
}
KEYCODES = {keysym_for_key(key): code for key, code in KEYS.items()}
KEYCODES.update({ord(c.upper()): code for c, code in KEYS.items() if len(c) == 1 and c.isalpha()})


class Device:
    def __init__(self, fd: int) -> None:
        self.fd = fd
        self.held: set[int] = set()

    def send(self, kind: int, code: int, value: int) -> None:
        os.write(self.fd, struct.pack("llHHi", 0, 0, kind, code, value))
        if kind == EV_KEY:
            if value:
                self.held.add(code)
            else:
                self.held.discard(code)

    def sync(self) -> None:
        self.send(EV_SYN, 0, 0)

    def release(self) -> None:
        for code in self.held.copy():
            self.send(EV_KEY, code, 0)
        self.sync()


@contextmanager
def open_device(*, pointer: bool) -> Iterator[Device]:
    fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
    try:
        for kind in (EV_SYN, EV_KEY):
            fcntl.ioctl(fd, UI_SET_EVBIT, kind)
        if pointer:
            for kind in (EV_ABS, EV_REL):
                fcntl.ioctl(fd, UI_SET_EVBIT, kind)
            for code in (ABS_X, ABS_Y):
                fcntl.ioctl(fd, UI_SET_ABSBIT, code)
                fcntl.ioctl(fd, UI_ABS_SETUP, struct.pack("HHiiiiii", code, 0, 0, 0, ABS_MAX, 0, 0, 0))
            fcntl.ioctl(fd, UI_SET_PROPBIT, 0)
            fcntl.ioctl(fd, UI_SET_RELBIT, REL_WHEEL)
        for key in set(config.BUTTON_CODES.values() if pointer else KEYCODES.values()):
            fcntl.ioctl(fd, UI_SET_KEYBIT, key)
        name = b"Dexter Pointer" if pointer else b"Dexter Keyboard"
        setup = struct.pack("HHHH80sI", BUS_VIRTUAL, 0x4453, 1 if pointer else 2, 1, name, 0)
        fcntl.ioctl(fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(fd, UI_DEV_CREATE)
        device = Device(fd)
        try:
            time.sleep(0.15)  # Give libinput time to attach the new virtual device.
            yield device
        finally:
            try:
                device.release()
            finally:
                fcntl.ioctl(fd, UI_DEV_DESTROY)
    finally:
        os.close(fd)


class UInput:
    def __init__(self, workspace: Workspace, pointer: Device, keyboard: Device) -> None:
        self.workspace = workspace
        self.pointer = pointer
        self.keyboard = keyboard
        self.virtual = bounds(workspace.monitors)

    def move(self, point: ScreenPoint) -> None:
        # Absolute axes address the complete seat, even when only some outputs
        # are shared. Correct small differences using compositor coordinates.
        screen = self.virtual
        x, y = point.x - screen.x, point.y - screen.y
        for _ in range(3):
            self.pointer.send(EV_ABS, ABS_X, round(x * ABS_MAX / max(1, screen.w - 1)))
            self.pointer.send(EV_ABS, ABS_Y, round(y * ABS_MAX / max(1, screen.h - 1)))
            self.pointer.sync()
            deadline = time.monotonic() + 0.04
            while True:
                actual = self.workspace.cursor()
                dx, dy = point.x - actual.x, point.y - actual.y
                if max(abs(dx), abs(dy)) <= config.POSITION_TOLERANCE_PX:
                    return
                if time.monotonic() >= deadline:
                    break
                time.sleep(0.008)
            x = max(0, min(screen.w - 1, x + dx))
            y = max(0, min(screen.h - 1, y + dy))
        raise RuntimeError(f"KWin pointer reached {actual}, expected {point}")

    def notify(self, member: str, body: tuple) -> None:
        code, state = body
        if member == "NotifyKeyboardKeysym":
            if code not in KEYCODES:
                raise ValueError(f"no physical Linux key for keysym {code:#x}")
            self.keyboard.send(EV_KEY, KEYCODES[code], state)
            self.keyboard.sync()
        elif member == "NotifyPointerButton":
            self.pointer.send(EV_KEY, code, state)
            self.pointer.sync()
        elif member == "NotifyPointerAxisDiscrete":
            self.pointer.send(EV_REL, REL_WHEEL, -state)
            self.pointer.sync()
        else:
            raise ValueError(f"unsupported uinput operation {member}")
