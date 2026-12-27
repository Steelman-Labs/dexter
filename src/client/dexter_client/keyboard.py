from collections.abc import Callable, Mapping, Sequence
from contextlib import ExitStack
from threading import Event, Lock
from typing import Generic, Protocol, TypeVar

NAMED_KEYS = (
    "enter",
    "esc",
    "tab",
    "backspace",
    "delete",
    "space",
    "up",
    "down",
    "left",
    "right",
    "cmd",
    "shift",
    "ctrl",
    "alt",
)

K = TypeVar("K")
KIn = TypeVar("KIn", contravariant=True)


class KeySender(Protocol[KIn]):
    def press(self, key: KIn) -> None: ...
    def release(self, key: KIn) -> None: ...


def validate_key_names(names: Sequence[str]) -> tuple[str, ...]:
    if isinstance(names, str):
        raise TypeError("keys must be a list of key names, not one string")
    names = tuple(names)
    if not names:
        raise ValueError("no keys given")
    if not all(isinstance(name, str) and name for name in names):
        raise ValueError("keys must be a non-empty list of non-empty key names")
    return names


class KeyCodes(Protocol[K]):
    def from_vk(self, code: int) -> K: ...
    def from_char(self, character: str) -> K: ...


def resolve_pynput_key(name: str, names: Mapping[str, K], factory: KeyCodes[K], codes: Mapping[str, int]) -> K:
    if len(name) == 1 and name.lower() in codes:
        return factory.from_vk(codes[name.lower()])
    if name in names:
        return names[name]
    if len(name) == 1:
        return factory.from_char(name)
    raise ValueError(f"unknown key {name!r}; use a pynput Key name or one character")


def resolve_chord(names: Sequence[str], resolve: Callable[[str], K]) -> list[K]:
    return [resolve(name) for name in validate_key_names(names)]


class HeldKeys(Generic[K]):
    def __init__(self, sender: KeySender[K]):
        self.sender = sender
        self.held: list[K] = []
        self.lock = Lock()
        self.generation = 0

    def play(self, keys: Sequence[K], stopped: Event) -> None:
        with self.lock:
            generation = self.generation
        try:
            for key in keys:
                with self.lock:
                    if stopped.is_set():
                        break
                    if generation != self.generation:
                        raise RuntimeError("Shortcut interrupted by input cleanup")
                try:
                    self.sender.press(key)
                finally:
                    with self.lock:
                        self.held.append(key)
        finally:
            self.release_all()

    def discard(self) -> None:
        with self.lock:
            self.generation += 1
            self.held.clear()

    def release_all(self) -> None:
        with self.lock:
            self.generation += 1
            held, self.held = self.held, []
        with ExitStack() as cleanup:
            for key in held:
                cleanup.callback(self._release, key)

    def _release(self, key: K) -> None:
        try:
            self.sender.release(key)
        except BaseException:
            with self.lock:
                self.held.insert(0, key)
            raise


class KeyboardInput(Generic[K]):
    chord: HeldKeys[K]
    resolve: Callable[[Sequence[str]], list[K]]

    def require_keys(self, keys: Sequence[str]) -> None:
        self.resolve(keys)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.chord.play(self.resolve(keys), stopped)

    def release_held(self) -> None:
        self.chord.release_all()


def text_characters(text: str) -> str:
    return text.replace("\r\n", "\n").replace("\r", "\n")
