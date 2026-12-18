NAMED = {
    "alt": 0xFFE9,
    "alt_l": 0xFFE9,
    "alt_r": 0xFFEA,
    "alt_gr": 0xFE03,
    "backspace": 0xFF08,
    "caps_lock": 0xFFE5,
    "cmd": 0xFFEB,
    "cmd_l": 0xFFEB,
    "cmd_r": 0xFFEC,
    "ctrl": 0xFFE3,
    "ctrl_l": 0xFFE3,
    "ctrl_r": 0xFFE4,
    "delete": 0xFFFF,
    "down": 0xFF54,
    "end": 0xFF57,
    "enter": 0xFF0D,
    "esc": 0xFF1B,
    "home": 0xFF50,
    "insert": 0xFF63,
    "left": 0xFF51,
    "media_next": 0x1008FF17,
    "media_play_pause": 0x1008FF14,
    "media_previous": 0x1008FF16,
    "media_volume_down": 0x1008FF11,
    "media_volume_mute": 0x1008FF12,
    "media_volume_up": 0x1008FF13,
    "menu": 0xFF67,
    "num_lock": 0xFF7F,
    "page_down": 0xFF56,
    "page_up": 0xFF55,
    "pause": 0xFF13,
    "print_screen": 0xFF61,
    "return": 0xFF0D,
    "right": 0xFF53,
    "scroll_lock": 0xFF14,
    "shift": 0xFFE1,
    "shift_l": 0xFFE1,
    "shift_r": 0xFFE2,
    "space": 0x20,
    "tab": 0xFF09,
    "up": 0xFF52,
}
FUNCTION_KEYS = {f"f{number}": 0xFFBD + number for number in range(1, 21)}
CHARACTER_NAMED = {"\n": 0xFF0D, "\t": 0xFF09}
UNICODE_KEYSYM_BASE = 0x01000000
FIRST_PRINTABLE = 0x20
LAST_ASCII_PRINTABLE = 0x7E
FIRST_LATIN1_PRINTABLE = 0xA0
LAST_LATIN1 = 0xFF


def keysym_for_character(character: str) -> int:
    if len(character) != 1:
        raise ValueError(f"expected one character, got {character!r}")
    if character in CHARACTER_NAMED:
        return CHARACTER_NAMED[character]
    code = ord(character)
    if code < FIRST_PRINTABLE or LAST_ASCII_PRINTABLE < code < FIRST_LATIN1_PRINTABLE:
        raise ValueError(f"cannot type control character {code:#x}")
    if code <= LAST_ASCII_PRINTABLE or code <= LAST_LATIN1:
        return code
    return UNICODE_KEYSYM_BASE + code


def keysym_for_key(name: str) -> int:
    if len(name) == 1:
        return keysym_for_character(name)
    normalized = name.lower()
    if normalized in NAMED:
        return NAMED[normalized]
    if normalized in FUNCTION_KEYS:
        return FUNCTION_KEYS[normalized]
    raise ValueError(f"unknown key {name!r}; use a key name or one character")
