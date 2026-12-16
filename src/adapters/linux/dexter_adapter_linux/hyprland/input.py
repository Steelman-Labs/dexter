"""One Wayland connection with a virtual pointer and a virtual keyboard."""

import time
from collections.abc import Sequence

from pywayland.client import Display
from pywayland.protocol.wayland import WlSeat

from dexter_adapter_linux.hyprland import config, virtual_keyboard, virtual_pointer
from vla_client.screen import ScreenPoint
from vla_protocol import Rect

REQUIRED = (virtual_pointer.Manager.name, virtual_keyboard.Manager.name, WlSeat.name)


def millis() -> int:
    return int(time.monotonic() * 1000) & 0xFFFFFFFF


class VirtualInput:
    def __init__(self) -> None:
        self.display = Display()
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

    def sync(self) -> None:
        if self.display.roundtrip() < 0:
            raise RuntimeError("lost the connection to the Wayland compositor")

    def move(self, point: ScreenPoint, bounds: Rect) -> None:
        x, y = point.x - bounds.x, point.y - bounds.y
        if not (0 <= x < bounds.w and 0 <= y < bounds.h):
            raise ValueError(f"{point} is outside the desktop {bounds}")
        self.pointer.motion_absolute(millis(), x, y, bounds.w, bounds.h)
        self.pointer.frame()
        self.sync()

    def button(self, code: int, *, down: bool) -> None:
        self.pointer.button(millis(), code, down)
        self.pointer.frame()
        self.sync()

    def scroll(self, ticks: int) -> None:
        # Dexter counts up as positive, Wayland counts down as positive.
        self.pointer.axis_source(config.AXIS_SOURCE_WHEEL)
        self.pointer.axis_discrete(millis(), config.AXIS_VERTICAL, -config.SCROLL_DISTANCE_PER_TICK * ticks, -ticks)
        self.pointer.frame()
        self.sync()

    def press_keys(self, keys: Sequence[str]) -> None:
        self.keyboard.press(keys, millis())
        self.sync()

    def close(self) -> None:
        self.display.disconnect()
