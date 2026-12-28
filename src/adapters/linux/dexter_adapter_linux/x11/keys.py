from collections.abc import Sequence
from dataclasses import dataclass

from dexter_adapter_linux.keysyms import keysym_for_character, keysym_for_key
from dexter_client.keyboard import resolve_chord

NO_SYMBOL = 0
BASE_LEVEL = 0
SHIFT_LEVEL = 1
SHIFT_KEYSYM = keysym_for_key("shift")


@dataclass(frozen=True)
class Binding:
    keycode: int
    shifted: bool


class KeyMap:

    def __init__(self, first_keycode: int, rows: Sequence[Sequence[int]]) -> None:
        self.first_keycode = first_keycode
        self.rows = [tuple(row) for row in rows]

    def row(self, keycode: int) -> tuple[int, ...]:
        return self.rows[keycode - self.first_keycode]

    def find(self, keysym: int) -> Binding | None:
        found: list[tuple[int, int]] = []
        for offset, row in enumerate(self.rows):
            for level in (BASE_LEVEL, SHIFT_LEVEL):
                if level < len(row) and row[level] == keysym:
                    found.append((level, self.first_keycode + offset))
                    break
        if not found:
            return None
        level, keycode = min(found)
        return Binding(keycode, level == SHIFT_LEVEL)

    def spare_keycode(self) -> int | None:
        for offset, row in enumerate(self.rows):
            if all(symbol == NO_SYMBOL for symbol in row):
                return self.first_keycode + offset
        return None


def resolve_keys(names: Sequence[str]) -> list[int]:
    return resolve_chord(names, keysym_for_key)


def character_keysym(character: str, index: int) -> int:
    try:
        return keysym_for_character(character)
    except ValueError as failure:
        raise cannot_type(character, index) from failure


def cannot_type(character: str, index: int) -> ValueError:
    return ValueError(f"cannot type {character!r} at position {index}; the {index} characters before it were typed")
