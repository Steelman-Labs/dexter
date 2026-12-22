"""The keys that type each character in an X11 app under Hyprland.

XWayland keeps the keymap it has when a virtual keyboard uploads another one, so an X11 app reads
the keys of a text keymap as what its own keymap says: "hi" arrives as "12".
"""

from collections.abc import Sequence

from dexter_adapter_linux.hyprland import ipc
from dexter_adapter_linux.hyprland.keys import SHIFT, XKB_OFFSET

FIRST_KEYCODE, KEYCODES = 8, 248
# Keysyms of Latin-1 are their code points, and the other Unicode keysyms add this offset.
LATIN_1 = (*range(0x20, 0x7F), *range(0xA0, 0x100))
UNICODE_OFFSET = 0x01000000
CONTROLS = {0xFF0D: "\n", 0xFF09: "\t"}


def character(keysym: int) -> str | None:
    if keysym in LATIN_1:
        return chr(keysym)
    if UNICODE_OFFSET + 0x100 <= keysym <= UNICODE_OFFSET + 0x10FFFF:
        return chr(keysym - UNICODE_OFFSET)
    return CONTROLS.get(keysym)


def typed_by(mapping: Sequence[Sequence[int]]) -> dict[str, tuple[int, int]]:
    """Return the evdev code and the modifier mask of each character on the first layout of an X keymap."""
    keys: dict[str, tuple[int, int]] = {}
    for mask, level in ((0, 0), (SHIFT, 1)):
        for index, keysyms in enumerate(mapping):
            typed = character(keysyms[level]) if len(keysyms) > level else None
            if typed is not None:
                keys.setdefault(typed, (FIRST_KEYCODE + index - XKB_OFFSET, mask))
    return keys


def focused_x11_keys() -> dict[str, tuple[int, int]] | None:
    """Return the keys of XWayland's keymap when an X11 window has the focus, and None otherwise."""
    if not ipc.query("activewindow").get("xwayland"):
        return None
    from Xlib.display import Display  # noqa: PLC0415

    display = Display()
    try:
        return typed_by(display.get_keyboard_mapping(FIRST_KEYCODE, KEYCODES))
    finally:
        display.close()


def require_typeable(text: str, keys: dict[str, tuple[int, int]]) -> None:
    for index, wanted in enumerate(text):
        if wanted not in keys:
            raise ValueError(
                f"cannot type {wanted!r} at index {index}: the window in front is an X11 app, "
                "and its keyboard layout has no key for it. Nothing was typed"
            )
