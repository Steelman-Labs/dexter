from collections.abc import Callable, Sequence
from threading import Event

from pynput import keyboard
from pynput.keyboard import Controller as KeyboardController

from dexter_adapter_windows import win32
from dexter_adapter_windows.config import INJECTED_MARKER
from dexter_client.keyboard import HeldKeys, KeyboardInput, resolve_chord, resolve_pynput_key, text_characters

PynputKey = keyboard.Key | keyboard.KeyCode

US_KEYS = {
    **{letter: ord(letter.upper()) for letter in "abcdefghijklmnopqrstuvwxyz"},
    **{digit: ord(digit) for digit in "0123456789"},
    " ": 0x20,
    ";": 0xBA,
    "=": 0xBB,
    ",": 0xBC,
    "-": 0xBD,
    ".": 0xBE,
    "/": 0xBF,
    "`": 0xC0,
    "[": 0xDB,
    "\\": 0xDC,
    "]": 0xDD,
    "'": 0xDE,
}
KEYED_CHARACTERS = {"\n": win32.VK_RETURN, "\t": win32.VK_TAB}


def resolve_key(name: str) -> PynputKey:
    return resolve_pynput_key(name, keyboard.Key.__members__, keyboard.KeyCode, US_KEYS)


def resolve_keys(names: Sequence[str]) -> list[PynputKey]:
    return resolve_chord(names, resolve_key)


def key_input(vk: int, scan: int, flags: int) -> win32.INPUT:
    event = win32.INPUT(type=win32.INPUT_KEYBOARD)
    event.union.ki = win32.KEYBDINPUT(vk, scan, flags, 0, INJECTED_MARKER)
    return event


def character_inputs(character: str) -> list[win32.INPUT]:
    vk = KEYED_CHARACTERS.get(character)
    if vk is not None:
        scan = win32.user32.MapVirtualKeyW(vk, win32.MAPVK_VK_TO_VSC)
        return [key_input(vk, scan, 0), key_input(vk, scan, win32.KEYEVENTF_KEYUP)]
    encoded = character.encode("utf-16-le", "surrogatepass")
    units = [int.from_bytes(encoded[at : at + 2], "little") for at in range(0, len(encoded), 2)]
    return [
        *(key_input(0, unit, win32.KEYEVENTF_UNICODE) for unit in units),
        *(key_input(0, unit, win32.KEYEVENTF_UNICODE | win32.KEYEVENTF_KEYUP) for unit in units),
    ]


class Keyboard(KeyboardInput[PynputKey]):
    resolve = staticmethod(resolve_keys)

    def __init__(
        self,
        controller: KeyboardController | None = None,
        send: Callable[[Sequence[win32.INPUT]], None] = win32.send_inputs,
    ) -> None:
        self.keys = KeyboardController() if controller is None else controller
        self.send = send
        self.chord = HeldKeys(self.keys)

    def type_text(self, text: str, stopped: Event) -> None:
        for index, character in enumerate(text_characters(text)):
            if stopped.is_set():
                return
            try:
                self.send(character_inputs(character))
            except OSError as error:
                raise OSError(
                    f"cannot type {character!r} at position {index}; the {index} characters before it were typed: {error}"
                ) from error
