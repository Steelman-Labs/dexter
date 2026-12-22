"""The keymaps that Dexter's virtual keyboard uploads, and the keycodes of key names.

Hyprland shares a virtual keyboard's key state with the physical keyboards and
matches its binds against their keymap, by keycode. A keyboard that numbers its
keycodes from 1, as wtype does, reaches the binds as Escape, Backspace and Enter:
Super+2 sent through wtype is Super+Escape. Presses here use the evdev keycodes
of a standard US keyboard, so the compositor and the focused app read the same
key a person would press.

Text goes through a keymap of its own that puts each character on a letter,
digit or punctuation key. The app reads the character, and the binds read a key
a person types freely.

This module needs no Wayland library, so key names and text are checked anywhere.
"""

import unicodedata
from dataclasses import dataclass

KEYMAP_END = "  };\n};\n"
# Includes resolve against the system xkb data, like a keyboard set to layout us.
KEYMAP = (
    "xkb_keymap {\n"
    '  xkb_keycodes { include "evdev+aliases(qwerty)" };\n'
    '  xkb_types { include "complete" };\n'
    '  xkb_compat { include "complete" };\n'
    '  xkb_symbols { include "pc+us+inet(evdev)"\n'
    # inet(evdev) gives most of F13 to F24 media and touchpad keysyms; the key names mean the function keys.
    + "".join(f"    replace key <FK{i}> {{ [ F{i} ] }};\n" for i in range(13, 25))
    + KEYMAP_END
)
# Real modifier masks of the keymap above.
SHIFT, CTRL, ALT, SUPER = 1, 4, 8, 64
# The names of dexter_adapter_linux.keysyms, with the mask and the evdev code of each.
MODIFIERS = {
    "cmd": (SUPER, 125),
    "cmd_l": (SUPER, 125),
    "cmd_r": (SUPER, 126),
    "ctrl": (CTRL, 29),
    "ctrl_l": (CTRL, 29),
    "ctrl_r": (CTRL, 97),
    "shift": (SHIFT, 42),
    "shift_l": (SHIFT, 42),
    "shift_r": (SHIFT, 54),
    "alt": (ALT, 56),
    "alt_l": (ALT, 56),
    "alt_r": (ALT, 100),
}
# The US keymap has no AltGr level, so an AltGr shortcut cannot be pressed as such.
# A press states every modifier and ends with none, so a lock would go off again with the key that set it.
NO_LOCK = "Dexter's keyboard keeps no lock on. Use the type action for the text itself"
UNSUPPORTED = {
    "alt_gr": "the US keymap of Dexter's keyboard has no AltGr. Use the type action for its characters",
    "caps_lock": NO_LOCK,
    "num_lock": NO_LOCK,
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
CHARACTERS |= {" ": (NAMED["space"], 0), "\n": (NAMED["enter"], 0), "\t": (NAMED["tab"], 0)}


def resolve_keys(keys) -> tuple[int, list[int]]:
    """Return the modifier mask and the evdev codes to press, in order.

    Modifiers alone, such as ["cmd"], press their own keys, so a tap of Super reaches Hyprland.
    """
    mask, codes, modifier_codes = 0, [], []
    for name in keys:
        if name in MODIFIERS:
            bit, code = MODIFIERS[name]
            mask |= bit
            modifier_codes.append(code)
        elif name in NAMED:
            codes.append(NAMED[name])
        elif name in CHARACTERS:
            code, shift = CHARACTERS[name]
            mask |= shift
            codes.append(code)
        elif name in UNSUPPORTED:
            raise ValueError(f"cannot press {name!r}: {UNSUPPORTED[name]}")
        else:
            known = "a modifier, a named key or a character of a US keyboard"
            raise ValueError(f"unknown key {name!r}: use {known}, and the type action for other text")
    return mask, codes or modifier_codes


# The keys of the four character rows: typing on them never reaches a bind on Escape, Enter or a modifier.
TEXT_CODES = tuple(start + i for start, row in ROWS.items() for i in range(len(row)))
TEXT_KEYSYMS = {"\n": "Return", "\t": "Tab"}
# The xkb names of those keys. The text keymap is the US one with these keys replaced: XWayland drops a keymap
# that holds them alone, and X11 apps then read "hi" as "12".
TEXT_KEY_NAMES = {
    start + i: f"{row}{i + 1:02}"
    for start, row, count in ((2, "AE", 12), (16, "AD", 12), (30, "AC", 11), (44, "AB", 10))
    for i in range(count)
} | {41: "TLDE", 43: "BKSL"}


@dataclass(frozen=True)
class TextKeymap:
    """A keymap for a run of text, and the evdev code that types each of its characters."""

    keymap: str
    codes: dict[str, int]


def text_keysym(character: str, index: int) -> str:
    if character in TEXT_KEYSYMS:
        return TEXT_KEYSYMS[character]
    if unicodedata.category(character) in ("Cc", "Cs"):
        raise ValueError(f"cannot type U+{ord(character):04X} at index {index}: it is not a printable character")
    return f"U{ord(character):04X}"


def text_keymaps(text: str) -> list[tuple[str, TextKeymap]]:
    """Split text into runs of at most len(TEXT_CODES) distinct characters, each with its keymap.

    Every character is checked before any keymap is built, so text that cannot be typed is refused whole.
    """
    keysyms = {character: text_keysym(character, index) for index, character in enumerate(text)}
    runs: list[tuple[str, TextKeymap]] = []
    start, codes = 0, {}
    for index, character in enumerate(text):
        if character not in codes and len(codes) == len(TEXT_CODES):
            runs.append((text[start:index], text_keymap(codes, keysyms)))
            start, codes = index, {}
        if character not in codes:
            codes[character] = TEXT_CODES[len(codes)]
    if start < len(text):
        runs.append((text[start:], text_keymap(codes, keysyms)))
    return runs


def text_keymap(codes: dict[str, int], keysyms: dict[str, str]) -> TextKeymap:
    lines = [f"    replace key <{TEXT_KEY_NAMES[code]}> {{ [ {keysyms[char]} ] }};\n" for char, code in codes.items()]
    return TextKeymap(KEYMAP.removesuffix(KEYMAP_END) + "".join(lines) + KEYMAP_END, dict(codes))
