from collections.abc import Callable, Sequence
from contextlib import ExitStack
from threading import Event, RLock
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


def require_key_names(names: Sequence[str]) -> None:
    if isinstance(names, str):
        raise TypeError("keys must be a list of key names, not one string")
    if not names:
        raise ValueError("no keys given")
    if not all(isinstance(name, str) and name for name in names):
        raise ValueError("keys must be a non-empty list of non-empty key names")


def resolve_chord(names: Sequence[str], resolve: Callable[[str], K]) -> list[K]:
    require_key_names(names)
    return [resolve(name) for name in names]


class HeldKeys(Generic[K]):
    def __init__(self, sender: KeySender[K]):
        self.sender = sender
        self.held: list[K] = []
        self.lock = RLock()

    def play(self, keys: Sequence[K], stopped: Event) -> None:
        with self.lock, ExitStack() as cleanup:
            for key in keys:
                if stopped.is_set():
                    break
                self.sender.press(key)
                self.held.append(key)
                cleanup.callback(self._release, key)

    def release_all(self) -> None:
        with self.lock, ExitStack() as cleanup:
            for key in self.held:
                cleanup.callback(self._release, key)

    def _release(self, key: K) -> None:
        self.sender.release(key)
        self.held.remove(key)
