import threading
from collections.abc import Sequence
from dataclasses import dataclass, field
from typing import ClassVar

from dexter_client.config import (
    DEFAULT_POINTER_TIMEOUT_S,
    MAX_CLICK_COUNT,
    MAX_POINTER_TIMEOUT_S,
    MAX_WAIT_S,
)
from dexter_client.mouse import ButtonName
from vla_client.screen import Desktop, ScreenPoint
from vla_client.session import EndRule, PointerEnd, Session, View
from vla_protocol import Rect

__all__ = [
    "DEFAULT_POINTER_TIMEOUT_S",
    "MAX_CLICK_COUNT",
    "MAX_POINTER_TIMEOUT_S",
    "MAX_WAIT_S",
    "Action",
    "Change",
    "Click",
    "Controls",
    "Drag",
    "Key",
    "Move",
    "Pointer",
    "Scroll",
    "Step",
    "Type",
    "Wait",
]

BUTTONS = ("left", "right")


@dataclass(frozen=True)
class Controls:
    session: Session
    desktop: Desktop


def require_point(name: str, value: object) -> None:
    if not isinstance(value, ScreenPoint):
        raise TypeError(f"{name} must be a ScreenPoint, got {value!r}")


def require_id(value: object) -> None:
    if value is None:
        return
    if not isinstance(value, str):
        raise TypeError(f"id must be a string, got {value!r}")
    if not value:
        raise ValueError("id must not be empty")


@dataclass(frozen=True)
class Action:

    id: str | None = field(default=None, kw_only=True)
    tool: ClassVar[str]

    def __post_init__(self) -> None:
        require_id(self.id)

    def run(self, controls: Controls, stopped: threading.Event) -> object:
        raise NotImplementedError


@dataclass(frozen=True)
class Pointer(Action):
    instruction: str
    view: View
    timeout_s: float = DEFAULT_POINTER_TIMEOUT_S
    end: EndRule = EndRule.RELEASE
    tool: ClassVar[str] = "pointer"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.instruction, str) or not self.instruction.strip():
            raise ValueError("instruction must be a non-empty string")
        if isinstance(self.view, bool) or not isinstance(self.view, int | Rect):
            raise TypeError(f"view must be a window number or a Rect, got {self.view!r}")
        if not 0 < self.timeout_s <= MAX_POINTER_TIMEOUT_S:
            raise ValueError(f"timeout_s must be above 0 and at most {MAX_POINTER_TIMEOUT_S:g}")
        if not isinstance(self.end, EndRule):
            raise TypeError(f"end must be an EndRule, got {self.end!r}")

    def run(self, controls: Controls, stopped: threading.Event) -> PointerEnd:
        return controls.session.play_pointer(self.instruction, self.view, self.timeout_s, stopped, self.end)


@dataclass(frozen=True)
class Key(Action):
    keys: Sequence[str]
    tool: ClassVar[str] = "key"

    def __post_init__(self) -> None:
        super().__post_init__()
        if isinstance(self.keys, str):
            raise TypeError("keys must be a list of key names, not one string")
        keys = tuple(self.keys)
        if not keys or not all(isinstance(key, str) and key for key in keys):
            raise ValueError("keys must be a non-empty list of non-empty key names")
        object.__setattr__(self, "keys", keys)

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.session.send_keys(list(self.keys), stopped)


@dataclass(frozen=True)
class Type(Action):
    text: str = field(repr=False)
    sensitive: bool = field(default=False, kw_only=True)
    tool: ClassVar[str] = "type"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.text, str):
            raise TypeError(f"text must be a string, got {self.text!r}")

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.session.type_text(self.text, stopped)


@dataclass(frozen=True)
class Scroll(Action):
    at: ScreenPoint
    notches: int
    tool: ClassVar[str] = "scroll"

    def __post_init__(self) -> None:
        super().__post_init__()
        require_point("at", self.at)
        if isinstance(self.notches, bool) or not isinstance(self.notches, int):
            raise TypeError(f"notches must be an integer, got {self.notches!r}")

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.session.scroll(self.at.x, self.at.y, self.notches, stopped)


@dataclass(frozen=True)
class Click(Action):
    at: ScreenPoint
    button: ButtonName = "left"
    count: int = 1
    tool: ClassVar[str] = "click"

    def __post_init__(self) -> None:
        super().__post_init__()
        require_point("at", self.at)
        if self.button not in BUTTONS:
            raise ValueError(f"button must be one of {', '.join(BUTTONS)}")
        if isinstance(self.count, bool) or not isinstance(self.count, int) or not 1 <= self.count <= MAX_CLICK_COUNT:
            raise ValueError(f"count must be an integer between 1 and {MAX_CLICK_COUNT}")

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.desktop.click(self.at, self.button, self.count, stopped)


@dataclass(frozen=True)
class Drag(Action):
    start: ScreenPoint
    end: ScreenPoint
    tool: ClassVar[str] = "drag"

    def __post_init__(self) -> None:
        super().__post_init__()
        require_point("start", self.start)
        require_point("end", self.end)

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.desktop.drag(self.start, self.end, stopped)


@dataclass(frozen=True)
class Move(Action):
    to: ScreenPoint
    tool: ClassVar[str] = "move"

    def __post_init__(self) -> None:
        super().__post_init__()
        require_point("to", self.to)

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.desktop.move(self.to, stopped)


@dataclass(frozen=True)
class Wait(Action):
    seconds: float
    tool: ClassVar[str] = "wait"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not 0 <= self.seconds <= MAX_WAIT_S:
            raise ValueError(f"seconds must be between 0 and {MAX_WAIT_S:g}")

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        stopped.wait(self.seconds)


@dataclass(frozen=True)
class Step:
    id: str
    action: Action


@dataclass(frozen=True)
class Change:
    set: tuple[Action, ...] = ()
    remove: tuple[str, ...] = ()

    def __post_init__(self) -> None:
        actions, removed = tuple(self.set), tuple(self.remove)
        for action in actions:
            if not isinstance(action, Action):
                raise TypeError(f"set must hold Action objects, got {action!r}")
            if action.id is None:
                raise ValueError(f"every action of a change needs an id, but {action} has none")
        ids = [action.id for action in actions]
        if len(ids) != len(set(ids)):
            raise ValueError("two actions of one change have the same id")
        object.__setattr__(self, "set", actions)
        object.__setattr__(self, "remove", removed)

    def __bool__(self) -> bool:
        return bool(self.set or self.remove)

    def steps(self) -> tuple[Step, ...]:
        return tuple(Step(action.id, action) for action in self.set)
