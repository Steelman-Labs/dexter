"""Minimal /dev/uinput pointer: absolute motion, buttons and wheel, no PyGObject.

This is the fallback input path for boxes where a portal RemoteDesktop session is not
available (or not wanted): it needs only a writable /dev/uinput, which the login user has
through the `input` group.  The absolute range does NOT map 1:1 onto the compositor
logical desktop, so callers calibrate with :class:`UinputCalibration`.
"""
from __future__ import annotations

import fcntl
import os
import struct
import time

EV_SYN, EV_KEY, EV_REL, EV_ABS = 0x00, 0x01, 0x02, 0x03
REL_WHEEL, REL_HWHEEL = 0x08, 0x06
ABS_X, ABS_Y = 0x00, 0x01
BTN_LEFT, BTN_RIGHT, BTN_MIDDLE = 0x110, 0x111, 0x112
BUS_VIRTUAL = 0x06
INPUT_PROP_POINTER = 0x00

UI_DEV_CREATE, UI_DEV_DESTROY = 0x5501, 0x5502
UI_DEV_SETUP, UI_ABS_SETUP = 0x405C5503, 0x401C5504
UI_SET_EVBIT, UI_SET_KEYBIT, UI_SET_RELBIT = 0x40045564, 0x40045565, 0x40045566
UI_SET_ABSBIT, UI_SET_PROPBIT = 0x40045567, 0x4004556E
ABS_MAX = 32767

BUTTONS = {1: BTN_LEFT, 2: BTN_MIDDLE, 3: BTN_RIGHT}


class Device:
    """One /dev/uinput node.

    pointer=True advertises absolute motion, buttons and a wheel; keyboard devices
    pass the KEY_ codes they may emit.  A node with no ABS axes must not ask for
    EV_ABS at all, otherwise the kernel rejects the device setup.
    """

    def __init__(self, name: str, vendor: int = 0x4453, product: int = 0x4C43,
                 pointer: bool = True, keys: tuple[int, ...] = ()) -> None:
        self.fd = os.open("/dev/uinput", os.O_WRONLY | os.O_NONBLOCK)
        self._ioctl(UI_SET_EVBIT, EV_SYN)
        self._ioctl(UI_SET_EVBIT, EV_KEY)
        if pointer:
            self._ioctl(UI_SET_EVBIT, EV_ABS)
            self._ioctl(UI_SET_EVBIT, EV_REL)
            for code in BUTTONS.values():
                self._ioctl(UI_SET_KEYBIT, code)
            for code in (REL_WHEEL, REL_HWHEEL):
                self._ioctl(UI_SET_RELBIT, code)
            for code in (ABS_X, ABS_Y):
                self._ioctl(UI_SET_ABSBIT, code)
                fcntl.ioctl(self.fd, UI_ABS_SETUP,
                            struct.pack("HHiiiiii", code, 0, 0, 0, ABS_MAX, 0, 0, 0))
            self._ioctl(UI_SET_PROPBIT, INPUT_PROP_POINTER)
        for code in keys:
            self._ioctl(UI_SET_KEYBIT, code)
        setup = (struct.pack("HHHH", BUS_VIRTUAL, vendor, product, 1)
                 + name.encode()[:79].ljust(80, b"\0") + struct.pack("I", 0))
        fcntl.ioctl(self.fd, UI_DEV_SETUP, setup)
        fcntl.ioctl(self.fd, UI_DEV_CREATE)
        time.sleep(0.15)

    def _ioctl(self, request: int, value: int) -> None:
        fcntl.ioctl(self.fd, request, value)

    def emit(self, etype: int, code: int, value: int) -> None:
        os.write(self.fd, struct.pack("llHHi", 0, 0, etype, code, value))

    def sync(self) -> None:
        self.emit(EV_SYN, 0, 0)

    def close(self) -> None:
        try:
            fcntl.ioctl(self.fd, UI_DEV_DESTROY)
        finally:
            os.close(self.fd)


class UinputPointer:
    """Absolute pointer for the whole desktop plus a separate wheel device."""

    def __init__(self, width: int, height: int) -> None:
        self.width = width
        self.height = height
        self.pointer = Device("DSH Computer Use Pointer", product=0x0001)
        self.wheel = Device("DSH Computer Use Wheel", product=0x0002)

    def move(self, x: float, y: float) -> None:
        ax = round(max(0, min(self.width - 1, x)) * ABS_MAX / max(1, self.width - 1))
        ay = round(max(0, min(self.height - 1, y)) * ABS_MAX / max(1, self.height - 1))
        self.pointer.emit(EV_ABS, ABS_X, ax)
        self.pointer.emit(EV_ABS, ABS_Y, ay)
        self.pointer.sync()

    def button(self, number: int, down: bool) -> None:
        self.pointer.emit(EV_KEY, BUTTONS[number], 1 if down else 0)
        self.pointer.sync()

    def click(self, number: int = 1, count: int = 1) -> None:
        for _ in range(count):
            self.button(number, True)
            time.sleep(0.02)
            self.button(number, False)
            time.sleep(0.02)

    def scroll(self, ticks: int) -> None:
        """Positive ticks scroll up, matching the X11 button-4 convention."""
        self.wheel.emit(EV_REL, REL_WHEEL, int(ticks))
        self.wheel.sync()

    def release_all(self) -> None:
        for number in BUTTONS:
            self.button(number, False)

    def close(self) -> None:
        # A device destroyed with a button held leaves that button stuck for the whole
        # session: the compositor then opens a context menu at every pointer move.
        try:
            self.release_all()
        except Exception:
            pass
        self.pointer.close()
        self.wheel.close()