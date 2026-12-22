"""Client bindings for the virtual keyboard protocol, version 1, used for key presses and text.

Request order follows wayland-protocols virtual-keyboard-unstable-v1.xml (wire opcodes).
The keymaps and the keycodes come from dexter_adapter_linux.hyprland.keys.
"""

import tempfile

from pywayland.protocol.wayland import WlSeat
from pywayland.protocol_core import Argument, ArgumentType, Interface, Proxy

from dexter_adapter_linux.hyprland.keys import KEYMAP, resolve_keys

UINT = Argument(ArgumentType.Uint)
XKB_V1 = 1
PRESSED, RELEASED = 1, 0


class Keyboard(Interface):
    name = "zwp_virtual_keyboard_v1"
    version = 1


class KeyboardProxy(Proxy):
    interface = Keyboard

    @Keyboard.request(UINT, Argument(ArgumentType.FileDescriptor), UINT)
    def keymap(self, format, fd, size):
        self._marshal(0, format, fd, size)

    @Keyboard.request(UINT, UINT, UINT)
    def key(self, stamp, key, state):
        self._marshal(1, stamp, key, state)

    @Keyboard.request(UINT, UINT, UINT, UINT)
    def modifiers(self, depressed, latched, locked, group):
        self._marshal(2, depressed, latched, locked, group)


class Manager(Interface):
    name = "zwp_virtual_keyboard_manager_v1"
    version = 1


class ManagerProxy(Proxy):
    interface = Manager

    @Manager.request(Argument(ArgumentType.Object, interface=WlSeat), Argument(ArgumentType.NewId, interface=Keyboard))
    def create_virtual_keyboard(self, seat):
        return self._marshal_constructor(0, Keyboard, seat)


Keyboard._gen_c()
Keyboard.proxy_class = KeyboardProxy
Manager._gen_c()
Manager.proxy_class = ManagerProxy


class VirtualKeyboard:
    def __init__(self, manager, seat):
        self.keyboard = manager.create_virtual_keyboard(seat)
        self.upload(KEYMAP)

    def upload(self, keymap_text: str) -> None:
        data = keymap_text.encode() + b"\0"
        # An unlinked file: Python builds without memfd_create exist.
        with tempfile.TemporaryFile() as keymap:
            keymap.write(data)
            keymap.flush()
            # libwayland duplicates the descriptor while queuing the request.
            self.keyboard.keymap(XKB_V1, keymap.fileno(), len(data))

    def tap(self, code: int, stamp: int, mask: int = 0) -> None:
        """Press and release one key. A text keymap types each character with no modifier."""
        self.keyboard.modifiers(mask, 0, 0, 0)
        try:
            self.keyboard.key(stamp, code, PRESSED)
            self.keyboard.key(stamp, code, RELEASED)
        finally:
            if mask:
                self.keyboard.modifiers(0, 0, 0, 0)

    def press(self, keys, stamp: int) -> None:
        mask, codes = resolve_keys(keys)
        if not codes:
            raise ValueError("no keys given")
        pressed: list[int] = []
        failure: BaseException | None = None
        self.keyboard.modifiers(mask, 0, 0, 0)
        try:
            for code in codes:
                self.keyboard.key(stamp, code, PRESSED)
                pressed.append(code)
        finally:
            # Every release is tried, so one failure leaves no other key or modifier held.
            for code in reversed(pressed):
                try:
                    self.keyboard.key(stamp, code, RELEASED)
                except BaseException as error:  # noqa: BLE001
                    failure = failure or error
            try:
                self.keyboard.modifiers(0, 0, 0, 0)
            except BaseException as error:  # noqa: BLE001
                failure = failure or error
        if failure is not None:
            raise failure
