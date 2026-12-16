"""Client bindings for the virtual keyboard protocol, version 1, used for key presses.

Hyprland shares a virtual keyboard's key state with the physical keyboards and
matches its binds against their keymap, by keycode. wtype numbers keycodes by
the order the keysyms appear, so Super+2 sent through it reaches the binds as
Super+Escape. Presses here use the evdev keycodes of a standard US keyboard, so
the compositor and the focused app read the same key a person would press.

Request order follows wayland-protocols virtual-keyboard-unstable-v1.xml (wire opcodes).
"""

import tempfile

from pywayland.protocol.wayland import WlSeat
from pywayland.protocol_core import Argument, ArgumentType, Interface, Proxy

UINT = Argument(ArgumentType.Uint)
XKB_V1 = 1
PRESSED, RELEASED = 1, 0
# Includes resolve against the system xkb data, like a keyboard set to layout us.
KEYMAP = (
    "xkb_keymap {\n"
    '  xkb_keycodes { include "evdev+aliases(qwerty)" };\n'
    '  xkb_types { include "complete" };\n'
    '  xkb_compat { include "complete" };\n'
    '  xkb_symbols { include "pc+us+inet(evdev)" };\n'
    "};\n"
)
# Real modifier masks of the keymap above.
SHIFT, CTRL, ALT, SUPER = 1, 4, 8, 64
# The names of dexter_adapter_linux.keysyms. In the US keymap the right Alt is Alt too.
MODIFIERS = {
    **dict.fromkeys(("cmd", "cmd_l", "cmd_r"), SUPER),
    **dict.fromkeys(("ctrl", "ctrl_l", "ctrl_r"), CTRL),
    **dict.fromkeys(("shift", "shift_l", "shift_r"), SHIFT),
    **dict.fromkeys(("alt", "alt_l", "alt_r", "alt_gr"), ALT),
}

# Linux evdev codes, from linux/input-event-codes.h.
NAMED = {
    "esc": 1,
    "backspace": 14,
    "tab": 15,
    "enter": 28,
    "space": 57,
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
    "caps_lock": 58,
    "num_lock": 69,
    "scroll_lock": 70,
    "print_screen": 99,
    "media_volume_mute": 113,
    "media_volume_down": 114,
    "media_volume_up": 115,
    "pause": 119,
    "menu": 127,
    "media_next": 163,
    "media_play_pause": 164,
    "media_previous": 165,
    **{f"f{i}": 58 + i for i in range(1, 11)},
    "f11": 87,
    "f12": 88,
    **{f"f{i}": 170 + i for i in range(13, 25)},
}
ROWS = {2: "1234567890-=", 16: "qwertyuiop[]", 30: "asdfghjkl;'`", 43: "\\zxcvbnm,./"}
SHIFTED_ROWS = {2: "!@#$%^&*()_+", 16: "QWERTYUIOP{}", 30: 'ASDFGHJKL:"~', 43: "|ZXCVBNM<>?"}
CHARACTERS = {char: (start + i, 0) for start, row in ROWS.items() for i, char in enumerate(row)}
CHARACTERS |= {char: (start + i, SHIFT) for start, row in SHIFTED_ROWS.items() for i, char in enumerate(row)}


def resolve_keys(keys) -> tuple[int, list[int]]:
    """Return the modifier mask and the evdev codes to press, in order."""
    mask, codes = 0, []
    for name in keys:
        if name in MODIFIERS:
            mask |= MODIFIERS[name]
        elif name in NAMED:
            codes.append(NAMED[name])
        elif name in CHARACTERS:
            code, shift = CHARACTERS[name]
            mask |= shift
            codes.append(code)
        else:
            known = "a modifier, a named key or a character of a US keyboard"
            raise ValueError(f"unknown key {name!r}: use {known}, and the type action for other text")
    return mask, codes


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
        data = KEYMAP.encode() + b"\0"
        # An unlinked file: Python builds without memfd_create exist.
        with tempfile.TemporaryFile() as keymap:
            keymap.write(data)
            keymap.flush()
            # libwayland duplicates the descriptor while queuing the request.
            self.keyboard.keymap(XKB_V1, keymap.fileno(), len(data))

    def press(self, keys, stamp: int):
        mask, codes = resolve_keys(keys)
        if not codes:
            raise ValueError("press at least one key that is not a modifier")
        self.keyboard.modifiers(mask, 0, 0, 0)
        try:
            for code in codes:
                self.keyboard.key(stamp, code, PRESSED)
        finally:
            for code in reversed(codes):
                self.keyboard.key(stamp, code, RELEASED)
            self.keyboard.modifiers(0, 0, 0, 0)
