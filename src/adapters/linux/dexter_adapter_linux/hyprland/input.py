"""One Wayland connection with a virtual pointer and a virtual keyboard."""

import select
import time
from collections.abc import Sequence
from threading import Event

from pywayland.client import Display
from pywayland.protocol.wayland import WlSeat

from dexter_adapter_linux.hyprland import config, virtual_keyboard, virtual_pointer
from dexter_adapter_linux.hyprland.keys import KEYMAP
from vla_client.screen import ScreenPoint
from vla_protocol import Rect

REQUIRED = (virtual_pointer.Manager.name, virtual_keyboard.Manager.name, WlSeat.name)


class CompositorSilent(RuntimeError):
    pass


def millis() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


class VirtualInput:
    def __init__(self, display: Display | None = None) -> None:
        self.display = Display() if display is None else display
        self.broken: str | None = None
        # The keymap the compositor has, or None while an upload is unconfirmed.
        self.keymap: str | None = KEYMAP
        self.display.connect()
        try:
            registry = self.display.get_registry()
            globals_by_name: dict[str, int] = {}

            def record(_registry, number, interface, _version):
                globals_by_name[interface] = number

            registry.dispatcher["global"] = record
            self.sync()
            for protocol in REQUIRED:
                if protocol not in globals_by_name:
                    raise RuntimeError(f"the Wayland compositor does not offer {protocol}")
            pointers = registry.bind(globals_by_name[virtual_pointer.Manager.name], virtual_pointer.Manager, 1)
            self.pointer = pointers.create_virtual_pointer()
            seat = registry.bind(globals_by_name[WlSeat.name], WlSeat, 1)
            keyboards = registry.bind(globals_by_name[virtual_keyboard.Manager.name], virtual_keyboard.Manager, 1)
            self.keyboard = virtual_keyboard.VirtualKeyboard(keyboards, seat)
            self.sync()
        except BaseException:
            self.close()
            raise

    def require_usable(self) -> None:
        if self.broken is not None:
            raise RuntimeError(f"the Wayland connection is unusable: {self.broken}")

    def sync(self, timeout_s: float = config.WAYLAND_SYNC_S) -> None:
        """Wait until the compositor has handled every request, but never past the deadline.

        roundtrip() blocks without one, and the caller holds the lock that the mouse
        watch and the session teardown need.
        """
        self.require_usable()
        done: list[bool] = []
        callback = self.display.sync()
        callback.dispatcher["done"] = lambda *_: done.append(True)
        deadline = time.monotonic() + timeout_s
        try:
            while True:
                self.display.flush()
                self.display.dispatch(block=False)
                if done:
                    return
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    raise CompositorSilent(f"the compositor did not answer within {timeout_s:g} s")
                readable, _, _ = select.select([self.display.get_fd()], [], [], remaining)
                if readable:
                    self.display.read()
        except BaseException as error:
            self.broken = str(error)
            raise

    def move(self, point: ScreenPoint, bounds: Rect) -> None:
        x, y = point.x - bounds.x, point.y - bounds.y
        if not (0 <= x < bounds.w and 0 <= y < bounds.h):
            raise ValueError(f"{point} is outside the desktop {bounds}")
        self.require_usable()
        self.pointer.motion_absolute(millis(), x, y, bounds.w, bounds.h)
        self.pointer.frame()
        self.sync()

    def button(self, code: int, *, down: bool) -> None:
        if down or self.broken is None:
            self.require_usable()
            self.pointer.button(millis(), code, down)
            self.pointer.frame()
            self.sync()
            return
        # A press whose sync timed out may have reached the compositor: its release still goes out, unconfirmed.
        self.pointer.button(millis(), code, False)
        self.pointer.frame()
        self.display.flush()
        self.require_usable()

    def scroll(self, ticks: int) -> None:
        self.require_usable()
        # Dexter counts up as positive, Wayland counts down as positive.
        self.pointer.axis_source(config.AXIS_SOURCE_WHEEL)
        self.pointer.axis_discrete(millis(), config.AXIS_VERTICAL, -config.SCROLL_DISTANCE_PER_TICK * ticks, -ticks)
        self.pointer.frame()
        self.sync()

    def use_keymap(self, keymap: str) -> None:
        self.require_usable()
        self.keymap = None
        self.keyboard.upload(keymap)
        self.sync()
        self.keymap = keymap

    def tap(self, code: int, mask: int = 0) -> None:
        self.require_usable()
        try:
            self.keyboard.tap(code, millis(), mask)
        finally:
            self.sync()

    def press_keys(self, keys: Sequence[str], stopped: Event | None = None) -> None:
        self.require_usable()
        if self.keymap != KEYMAP:
            # Key names mean US keys: a text keymap left by a failed restore would press other characters.
            self.use_keymap(KEYMAP)
            # The restore waited for the compositor, and the action may have stopped meanwhile.
            if stopped is not None and stopped.is_set():
                return
        try:
            self.keyboard.press(keys, millis())
        finally:
            self.sync()

    def close(self) -> None:
        self.display.disconnect()
