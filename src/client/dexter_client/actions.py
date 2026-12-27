import io
import threading
import time
from collections.abc import Sequence
from dataclasses import dataclass, field
from pathlib import Path
from typing import ClassVar

from PIL import Image, ImageChops

from dexter_client.config import (
    DEFAULT_POINTER_TIMEOUT_S,
    MAX_CLICK_COUNT,
    MAX_POINTER_TIMEOUT_S,
    MAX_WAIT_S,
    SCREEN_CHANGE_SHARE,
    SCREEN_NOISE,
    WAIT_POLL_S,
)
from dexter_client.errors import PointerFailed
from dexter_client.keyboard import validate_key_names
from dexter_client.mouse import ButtonName, require_click_count
from dexter_client.navigation import require_navigation, require_web_url
from vla_client.screen import InputSurface, ScreenPoint
from vla_client.session import EndRule, PointerEnd, PointerHow, Session, View, require_pointer_tries
from vla_client.trace import PointerTrace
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
    "OpenUrl",
    "Move",
    "Pointer",
    "Scroll",
    "Step",
    "Type",
    "Wait",
    "screen_changed",
]

BUTTONS = ("left", "right")


@dataclass(frozen=True)
class Controls:
    session: Session
    surface: InputSurface
    trace_dir: Path | None = None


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
    end: EndRule | None = None
    idle_s: float | None = field(default=None, kw_only=True)
    timeout_retries: int = field(default=0, kw_only=True)
    idle_replays: int = field(default=0, kw_only=True)
    needs_input: bool = field(default=True, kw_only=True)
    tool: ClassVar[str] = "pointer"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not isinstance(self.instruction, str) or not self.instruction.strip():
            raise ValueError("instruction must be a non-empty string")
        if isinstance(self.view, bool) or not isinstance(self.view, int | Rect):
            raise TypeError(f"view must be a window number or a Rect, got {self.view!r}")
        if not 0 < self.timeout_s <= MAX_POINTER_TIMEOUT_S:
            raise ValueError(f"timeout_s must be above 0 and at most {MAX_POINTER_TIMEOUT_S:g}")
        if self.end is not None and not isinstance(self.end, EndRule):
            raise TypeError(f"end must be an EndRule or None, got {self.end!r}")
        require_pointer_tries(self.timeout_s, self.idle_s, self.timeout_retries, self.idle_replays)
        if not isinstance(self.needs_input, bool):
            raise TypeError(f"needs_input must be a bool, got {self.needs_input!r}")
        if not self.needs_input and (self.idle_s is not None or self.timeout_retries or self.idle_replays):
            raise ValueError("a pointer with needs_input false takes no idle_s, timeout_retries or idle_replays")

    def run(self, controls: Controls, stopped: threading.Event) -> PointerEnd:
        end = controls.session.play_pointer(
            self.instruction,
            self.view,
            self.timeout_s,
            stopped,
            self.end,
            self.idle_s,
            self.timeout_retries,
            self.idle_replays,
            None if controls.trace_dir is None else PointerTrace(controls.trace_dir),
        )
        if self.missed(end):
            raise PointerFailed(end)
        return end

    def missed(self, end: PointerEnd) -> bool:
        if end.how is PointerHow.IMPOSSIBLE:
            return True
        if not self.needs_input:
            return False
        if end.how is PointerHow.COMPLETE:
            return not end.acted
        if end.how is PointerHow.TIMED_OUT:
            return self.end is EndRule.STATUS or bool(end.presses) or not end.scrolls
        return False


@dataclass(frozen=True)
class Key(Action):
    keys: Sequence[str]
    tool: ClassVar[str] = "key"

    def __post_init__(self) -> None:
        super().__post_init__()
        object.__setattr__(self, "keys", validate_key_names(self.keys))

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.session.send_keys(list(self.keys), stopped)


@dataclass(frozen=True)
class OpenUrl(Action):
    url: str
    tool: ClassVar[str] = "open_url"

    def __post_init__(self) -> None:
        super().__post_init__()
        require_web_url(self.url)

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        if not stopped.is_set():
            require_navigation(controls.surface).open_url(self.url, stopped)


@dataclass(frozen=True)
class Type(Action):
    text: str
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
        require_click_count(self.count)

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.surface.click(self.at, self.button, self.count, stopped)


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
        controls.surface.drag(self.start, self.end, stopped)


@dataclass(frozen=True)
class Move(Action):
    to: ScreenPoint
    tool: ClassVar[str] = "move"

    def __post_init__(self) -> None:
        super().__post_init__()
        require_point("to", self.to)

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        controls.surface.move(self.to, stopped)


@dataclass(frozen=True)
class Wait(Action):
    seconds: float
    still_s: float | None = field(default=None, kw_only=True)
    tool: ClassVar[str] = "wait"

    def __post_init__(self) -> None:
        super().__post_init__()
        if not 0 <= self.seconds <= MAX_WAIT_S:
            raise ValueError(f"seconds must be between 0 and {MAX_WAIT_S:g}")
        if self.still_s is None:
            return
        if isinstance(self.still_s, bool) or not isinstance(self.still_s, int | float):
            raise TypeError(f"still_s must be a number or None, got {self.still_s!r}")
        if not 0 < self.still_s <= self.seconds:
            raise ValueError("still_s must be above 0 and at most seconds")

    def run(self, controls: Controls, stopped: threading.Event) -> None:
        if self.still_s is None:
            stopped.wait(self.seconds)
            return
        deadline = time.monotonic() + self.seconds
        last = controls.session.frame(None)
        changed_at = None
        while not stopped.wait(min(WAIT_POLL_S, max(0.0, deadline - time.monotonic()))):
            now = time.monotonic()
            if now >= deadline:
                return
            frame = controls.session.frame(None)
            if screen_changed(last, frame):
                last, changed_at = frame, now
            elif changed_at is not None and now - changed_at >= self.still_s:
                return


def screen_changed(before: bytes, after: bytes) -> bool:
    if before == after:
        return False
    first = Image.open(io.BytesIO(before)).convert("L")
    second = Image.open(io.BytesIO(after)).convert("L")
    difference = ImageChops.difference(first, second)
    changed = sum(difference.histogram()[SCREEN_NOISE + 1 :])
    return changed > SCREEN_CHANGE_SHARE * difference.width * difference.height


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
