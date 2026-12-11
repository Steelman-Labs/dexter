"""Minimal libei sender binding (ctypes) for synthetic input through the KDE portal.

Why ctypes: libei has a plain C ABI with no static-inline macros (unlike SPA), so the
whole sender fits in a few hundred lines without a C build step.
"""
from __future__ import annotations

import ctypes
import ctypes.util
import os
import select
import socket
import threading
import time
from ctypes import (CDLL, CFUNCTYPE, POINTER, byref, c_bool, c_char_p, c_double,
                    c_int, c_uint32, c_uint64, c_void_p, cast)

LIBEI_CANDIDATES = (
    "/usr/lib/x86_64-linux-gnu/libei.so.1",
    "/usr/lib64/libei.so.1",
    "libei.so.1",
)

EI_DEVICE_CAP_POINTER = 1 << 0
EI_DEVICE_CAP_POINTER_ABSOLUTE = 1 << 1
EI_DEVICE_CAP_KEYBOARD = 1 << 2
EI_DEVICE_CAP_SCROLL = 1 << 4
EI_DEVICE_CAP_BUTTON = 1 << 5

EI_EVENT_CONNECT = 1
EI_EVENT_DISCONNECT = 2
EI_EVENT_SEAT_ADDED = 3
EI_EVENT_SEAT_REMOVED = 4
EI_EVENT_DEVICE_ADDED = 5
EI_EVENT_DEVICE_REMOVED = 6
EI_EVENT_DEVICE_PAUSED = 7
EI_EVENT_DEVICE_RESUMED = 8
EI_EVENT_DEVICE_START_EMULATING = 200
EI_EVENT_DEVICE_STOP_EMULATING = 201


def _load() -> CDLL:
    last = None
    for name in LIBEI_CANDIDATES:
        try:
            return CDLL(name)
        except OSError as exc:  # pragma: no cover - depends on the box
            last = exc
    raise OSError(f"libei not found: {last}")


class _Region(ctypes.Structure):
    pass


class EisError(RuntimeError):
    pass


class EisDevice:
    """One EIS device; a KDE seat usually offers an absolute pointer and a keyboard."""

    def __init__(self, lib: CDLL, ptr, name: str, caps: int, width: int, height: int,
                 regions: list[tuple[int, int, int, int, int | None]]) -> None:
        self._lib = lib
        self.ptr = ptr
        self.name = name
        self.caps = caps
        self.width = width
        self.height = height
        self.regions = regions
        self.emulating = False

    def __repr__(self) -> str:
        return f"<EisDevice {self.name!r} caps={self.caps:#x} {self.width}x{self.height} regions={self.regions}>"

    @property
    def absolute(self) -> bool:
        return bool(self.caps & EI_DEVICE_CAP_POINTER_ABSOLUTE)

    @property
    def pointer(self) -> bool:
        return bool(self.caps & EI_DEVICE_CAP_POINTER)

    def to_device(self, x: float, y: float) -> tuple[float, float]:
        """Map compositor-logical (region offset space) coordinates into device space."""
        if self.width <= 1 or self.height <= 1:
            return x, y
        for rx, ry, rw, rh, _mid in self.regions:
            if rx <= x < rx + rw and ry <= y < ry + rh:
                return (x - rx) * self.width / max(rw, 1), (y - ry) * self.height / max(rh, 1)
        return x * self.width / max(self.width, 1), y * self.height / max(self.height, 1)


class EisInput:
    """libei sender: absolute pointer, buttons, scroll and keyboard keys.

    The ei context is owned by a background thread: libei wants one thread to drive
    ei_dispatch() and the sender calls, and portal sessions can drop at any moment.
    """

    def __init__(self, fd: int, name: str = "dsh-computer-use",
                 bind_caps: int | None = None) -> None:
        self._lib = _load()
        self._lib.ei_new.restype = c_void_p
        self._lib.ei_new.argtypes = [c_void_p]
        self._lib.ei_configure_name.argtypes = [c_void_p, c_char_p]
        self._lib.ei_setup_backend_fd.restype = c_int
        self._lib.ei_setup_backend_fd.argtypes = [c_void_p, c_int]
        self._lib.ei_get_fd.restype = c_int
        self._lib.ei_get_fd.argtypes = [c_void_p]
        self._lib.ei_dispatch.argtypes = [c_void_p]
        self._lib.ei_get_event.restype = c_void_p
        self._lib.ei_get_event.argtypes = [c_void_p]
        self._lib.ei_event_unref.argtypes = [c_void_p]
        self._lib.ei_event_get_type.restype = c_int
        self._lib.ei_event_get_type.argtypes = [c_void_p]
        self._lib.ei_event_get_device.restype = c_void_p
        self._lib.ei_event_get_device.argtypes = [c_void_p]
        self._lib.ei_event_get_seat.restype = c_void_p
        self._lib.ei_event_get_seat.argtypes = [c_void_p]
        self._lib.ei_seat_bind_capabilities.argtypes = [c_void_p, c_uint32]
        self._lib.ei_device_has_capability.restype = c_bool
        self._lib.ei_device_has_capability.argtypes = [c_void_p, c_uint32]
        self._lib.ei_device_get_name.restype = c_char_p
        self._lib.ei_device_get_name.argtypes = [c_void_p]
        for fn in ("ei_device_get_width", "ei_device_get_height"):
            getattr(self._lib, fn).restype = c_uint32
            getattr(self._lib, fn).argtypes = [c_void_p]
        self._lib.ei_device_get_region.restype = c_void_p
        self._lib.ei_device_get_region.argtypes = [c_void_p, ctypes.c_size_t]
        for fn in ("ei_region_get_x", "ei_region_get_y", "ei_region_get_width",
                   "ei_region_get_height"):
            getattr(self._lib, fn).restype = c_int
            getattr(self._lib, fn).argtypes = [c_void_p]
        self._lib.ei_region_get_mapping_id.restype = c_uint64
        self._lib.ei_region_get_mapping_id.argtypes = [c_void_p]

        self._lib.ei_device_start_emulating.argtypes = [c_void_p, c_uint32]
        self._lib.ei_device_stop_emulating.argtypes = [c_void_p]
        self._lib.ei_device_pointer_motion_absolute.argtypes = [c_void_p, c_double, c_double]
        self._lib.ei_device_pointer_motion.argtypes = [c_void_p, c_double, c_double]
        self._lib.ei_device_button_button.argtypes = [c_void_p, c_uint32, c_bool]
        self._lib.ei_device_scroll_discrete.argtypes = [c_void_p, c_int, c_int]
        self._lib.ei_device_keyboard_key.argtypes = [c_void_p, c_uint32, c_bool]
        self._lib.ei_device_frame.argtypes = [c_void_p, c_uint64]

        self._ei = self._lib.ei_new(None)
        if not self._ei:
            raise EisError("ei_new failed")
        self._lib.ei_configure_name(self._ei, name.encode())
        rc = self._lib.ei_setup_backend_fd(self._ei, fd)
        if rc < 0:
            raise EisError(f"ei_setup_backend_fd failed: {rc}")
        self._fd = self._lib.ei_get_fd(self._ei)
        self._devices: dict[int, EisDevice] = {}
        self._lock = threading.Lock()
        self._wake_r, self._wake_w = socket.socketpair()
        self._stop = threading.Event()
        self._connected = threading.Event()
        self._ready = threading.Event()
        self._dead: str | None = None
        self._error: Exception | None = None
        self._queue: list[tuple] = []
        self._emulate_seq = 0
        self.bind_caps = bind_caps if bind_caps is not None else (
            EI_DEVICE_CAP_POINTER_ABSOLUTE | EI_DEVICE_CAP_BUTTON
            | EI_DEVICE_CAP_SCROLL | EI_DEVICE_CAP_KEYBOARD)
        self._thread = threading.Thread(target=self._run, name="libei", daemon=True)
        self._thread.start()

    # -- public API ---------------------------------------------------------
    def wait_ready(self, timeout_s: float = 10.0) -> bool:
        return self._ready.wait(timeout_s)

    @property
    def devices(self) -> list[EisDevice]:
        return list(self._devices.values())

    @property
    def alive(self) -> bool:
        return self._dead is None and not self._stop.is_set()

    def pointer(self) -> EisDevice | None:
        for dev in self._devices.values():
            if dev.absolute:
                return dev
        return None

    def move(self, x: float, y: float) -> None:
        self._post(("move", x, y))

    def button(self, number: int, down: bool) -> None:
        self._post(("button", number, down))

    def click(self, number: int = 1, count: int = 1) -> None:
        self._post(("click", number, count))

    def scroll(self, dx: int, dy: int) -> None:
        self._post(("scroll", dx, dy))

    def key(self, keycode: int, down: bool) -> None:
        self._post(("key", keycode, down))

    def release_all(self) -> None:
        self._post(("release_all",))

    def close(self) -> None:
        self._stop.set()
        try:
            self._wake_w.send(b"x")
        except OSError:
            pass
        self._thread.join(timeout=2.0)

    # -- internals ----------------------------------------------------------
    def _post(self, item: tuple) -> None:
        if not self.alive:
            raise EisError(f"libei session is dead: {self._dead}")
        with self._lock:
            self._queue.append(item)
        try:
            self._wake_w.send(b"x")
        except OSError:
            pass

    def _drain(self) -> None:
        while True:
            ev = self._lib.ei_get_event(self._ei)
            if not ev:
                return
            try:
                self._handle(ev)
            finally:
                self._lib.ei_event_unref(ev)

    def _handle(self, ev) -> None:
        etype = self._lib.ei_event_get_type(ev)
        if etype == EI_EVENT_CONNECT:
            self._connected.set()
        elif etype == EI_EVENT_DISCONNECT:
            self._dead = "the portal closed the input session"
            self._stop.set()
        elif etype == EI_EVENT_SEAT_ADDED:
            seat = self._lib.ei_event_get_seat(ev)
            if seat:
                self._bind(seat)
        elif etype == EI_EVENT_DEVICE_ADDED:
            dev_ptr = self._lib.ei_event_get_device(ev)
            if dev_ptr:
                self._add_device(dev_ptr)
        elif etype == EI_EVENT_DEVICE_REMOVED:
            dev_ptr = self._lib.ei_event_get_device(ev)
            self._devices.pop(int(dev_ptr), None)

    def _bind(self, seat) -> None:
        """ei_seat_bind_capabilities takes ONE capability per argument, not a bitmask."""
        wanted = [cap for cap in (EI_DEVICE_CAP_POINTER, EI_DEVICE_CAP_POINTER_ABSOLUTE,
                                  EI_DEVICE_CAP_BUTTON, EI_DEVICE_CAP_SCROLL,
                                  EI_DEVICE_CAP_KEYBOARD)
                  if self.bind_caps & cap]
        self._lib.ei_seat_bind_capabilities(seat, *[c_uint32(cap) for cap in wanted], None)

    def _add_device(self, dev_ptr) -> None:
        name = (self._lib.ei_device_get_name(dev_ptr) or b"").decode("utf-8", "replace")
        caps = 0
        for cap in (EI_DEVICE_CAP_POINTER, EI_DEVICE_CAP_POINTER_ABSOLUTE,
                    EI_DEVICE_CAP_BUTTON, EI_DEVICE_CAP_SCROLL, EI_DEVICE_CAP_KEYBOARD):
            if self._lib.ei_device_has_capability(dev_ptr, cap):
                caps |= cap
        width = int(self._lib.ei_device_get_width(dev_ptr))
        height = int(self._lib.ei_device_get_height(dev_ptr))
        regions = []
        index = 0
        while True:
            region = self._lib.ei_device_get_region(dev_ptr, ctypes.c_size_t(index))
            if not region:
                break
            regions.append((
                int(self._lib.ei_region_get_x(region)),
                int(self._lib.ei_region_get_y(region)),
                int(self._lib.ei_region_get_width(region)),
                int(self._lib.ei_region_get_height(region)),
                int(self._lib.ei_region_get_mapping_id(region)),
            ))
            index += 1
        dev = EisDevice(self._lib, dev_ptr, name, caps, width, height, regions)
        self._devices[int(dev_ptr)] = dev
        if dev.absolute:
            self._ready.set()

    def _run(self) -> None:
        while not self._stop.is_set():
            try:
                readable, _, _ = select.select([self._fd, self._wake_r], [], [], 0.2)
            except (OSError, ValueError):
                break
            if self._wake_r in readable:
                try:
                    self._wake_r.recv(64)
                except OSError:
                    pass
            if self._fd in readable:
                try:
                    self._lib.ei_dispatch(self._ei)
                    self._drain()
                except Exception as exc:  # pragma: no cover - keep the thread alive
                    import traceback
                    self._error = exc
                    traceback.print_exc()
            self._flush()
        try:
            self._wake_r.close()
            self._wake_w.close()
        except OSError:
            pass

    def _flush(self) -> None:
        with self._lock:
            pending = self._queue
            self._queue = []
        if not pending:
            return
        dev = self.pointer()
        keyboard = next((d for d in self._devices.values()
                         if d.caps & EI_DEVICE_CAP_KEYBOARD), None)
        touched: dict[int, EisDevice] = {}
        for item in pending:
            kind = item[0]
            if kind == "move" and dev is not None:
                dev.emulating or self._start(dev)
                x, y = dev.to_device(item[1], item[2])
                if dev.absolute:
                    self._lib.ei_device_pointer_motion_absolute(dev.ptr, x, y)
                else:
                    self._lib.ei_device_pointer_motion(dev.ptr, 0.0, 0.0)
                touched[int(dev.ptr)] = dev
            elif kind == "button" and dev is not None:
                dev.emulating or self._start(dev)
                self._lib.ei_device_button_button(dev.ptr, item[1], item[2])
                touched[int(dev.ptr)] = dev
            elif kind == "click" and dev is not None:
                dev.emulating or self._start(dev)
                for _ in range(item[2]):
                    self._lib.ei_device_button_button(dev.ptr, item[1], True)
                    self._lib.ei_device_frame(dev.ptr, self._now())
                    self._lib.ei_device_button_button(dev.ptr, item[1], False)
                    self._lib.ei_device_frame(dev.ptr, self._now())
                touched[int(dev.ptr)] = dev
            elif kind == "scroll" and dev is not None:
                dev.emulating or self._start(dev)
                self._lib.ei_device_scroll_discrete(dev.ptr, item[1], item[2])
                touched[int(dev.ptr)] = dev
            elif kind == "key" and keyboard is not None:
                keyboard.emulating or self._start(keyboard)
                self._lib.ei_device_keyboard_key(keyboard.ptr, item[1], item[2])
                touched[int(keyboard.ptr)] = keyboard
            elif kind == "release_all":
                for d in self._devices.values():
                    if d.caps & EI_DEVICE_CAP_BUTTON:
                        for btn in (0x110, 0x111, 0x112):
                            self._lib.ei_device_button_button(d.ptr, btn, False)
                    touched[int(d.ptr)] = d
        for dev_ in touched.values():
            self._lib.ei_device_frame(dev_.ptr, self._now())

    def _start(self, dev: EisDevice) -> None:
        self._emulate_seq += 1
        self._lib.ei_device_start_emulating(dev.ptr, self._emulate_seq)
        dev.emulating = True

    @staticmethod
    def _now() -> int:
        return int(time.monotonic() * 1000)