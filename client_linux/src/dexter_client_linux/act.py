"""The act tool: the shared dexter_base player wired to the KWin/Wayland stack.

The queue, the ids, the held batch and the frame fitting are the same code the macOS
client uses (dexter_base.player); this module supplies only the Linux half: a Screen over
the KWin bridge, a RawMouse over uinput, a Session over the ThinSession the Stack opens,
and the StepResults the harness has read from act since the linux branch.

Every act may pass watch: a window selector ("Dexter", "class:konsole", "{uuid}") or
{"rect": [x, y, w, h]} in screen coordinates; the frame and the click pixels refer to it.
"""
from __future__ import annotations

import logging
import re
import time
import traceback
from dataclasses import dataclass, field
from typing import Any, Callable, ClassVar

from dexter_base.config import MAX_POINTER_TIMEOUT_S, MAX_WAIT_S
from dexter_base.mouse import ButtonName
from dexter_base.player import (
    Action,
    Change,
    Click,
    Drag,
    FramePlace,
    Key,
    Move,
    Player as BasePlayer,
    Pointer,
    Scroll,
    Step,
    Type,
    Wait,
)
from vla_client.screen import ScreenPoint, WindowInfo
from vla_client.session import ENDED_PHASES, EndRule, Phase, Refused, SessionState
from vla_protocol import Rect

log = logging.getLogger("dexter_client_linux.act")

DEFAULT_WAIT_S = 10.0
MAX_CLICK_COUNT = 3
ID_PATTERN = re.compile(r"^[A-Za-z0-9_.-]{1,64}$")
OPENING_TAKES_NO_ACTIONS = "the session is opening: act without actions first, then queue them"
NO_FRAME = "no frame yet: the first act returns one"
CLICK_SETTLE_S = 0.05
# No user-mouse watcher on this client, so the shared player must never take control.
TAKEOVER_S = 1e9


@dataclass
class StepResult:
    """One finished step, in the JSON shape the linux act has always returned."""

    id: str
    tool: str
    ok: bool
    seconds: float
    detail: dict[str, Any] = field(default_factory=dict)
    error: str = ""

    def as_dict(self) -> dict[str, Any]:
        out: dict[str, Any] = {"id": self.id, "tool": self.tool, "ok": self.ok,
                               "seconds": round(self.seconds, 3)}
        if self.detail:
            out.update(self.detail)
        if self.error:
            out["error"] = self.error
        return out


class KwinScreen:
    """dexter_base.Screen: the captured view as display 0, and the KWin window list."""

    def __init__(self, host: LinuxHost) -> None:
        self.host = host

    def displays(self) -> tuple[Rect, ...]:
        stack = self.host.stack
        if stack is not None and stack.session is not None and stack.session.display is not None:
            return (stack.session.display,)
        virtual = self.host.bridge().outputs().get("virtual") or {}
        return (Rect(x=0, y=0, w=int(virtual.get("w") or 1920),
                     h=int(virtual.get("h") or 1080)),)

    def windows(self) -> tuple[WindowInfo, ...]:
        stack = self.host.stack
        if stack is not None and stack.desktop is not None:
            return stack.desktop.list_windows()
        return _windows_from_bridge(self.host.bridge())


def _windows_from_bridge(bridge) -> tuple[WindowInfo, ...]:
    """The window list before (or without) a Stack; ids match DshcuDesktop.list_windows."""
    windows: list[WindowInfo] = []
    for window in bridge.call("list").get("windows", []):
        if not window.get("normal"):
            continue
        windows.append(WindowInfo(id=abs(hash(window.get("uuid"))) % (10 ** 9),
                                  owner=window.get("cls") or "",
                                  title=window.get("title") or "",
                                  rect=Rect(x=window["x"], y=window["y"],
                                            w=window["w"], h=window["h"])))
    return tuple(windows)


class UinputMouse:
    """dexter_base.RawMouse over the uinput pointer (points are compositor coordinates)."""

    def __init__(self, device: Callable[[], Any]) -> None:
        self._device = device

    def move(self, to: ScreenPoint) -> None:
        self._device().move(to.x, to.y)

    def click(self, at: ScreenPoint, button: ButtonName = "left", count: int = 1) -> None:
        device = self._device()
        device.move(at.x, at.y)
        time.sleep(CLICK_SETTLE_S)
        device.click(3 if button == "right" else 1, max(1, count))

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None:
        self._device().drag((start.x, start.y), (end.x, end.y))

    def down(self, at: ScreenPoint, button: ButtonName = "left") -> None:
        device = self._device()
        device.move(at.x, at.y)
        time.sleep(CLICK_SETTLE_S)
        device.button(3 if button == "right" else 1, True)

    def up(self, at: ScreenPoint, button: ButtonName = "left") -> None:
        device = self._device()
        device.move(at.x, at.y)
        device.button(3 if button == "right" else 1, False)

    def scroll(self, at: ScreenPoint, notches: int) -> None:
        device = self._device()
        device.move(at.x, at.y)
        time.sleep(CLICK_SETTLE_S)
        device.scroll(0, notches)


class LinuxSession:
    """dexter_base.Session over the Stack's ThinSession, plus the Linux terminal paste."""

    def __init__(self, host: LinuxHost) -> None:
        self.host = host

    def _session(self):
        stack = self.host.stack
        if stack is None or stack.session is None:
            raise Refused(NO_FRAME)
        return stack.session

    def state(self) -> SessionState:
        stack = self.host.stack
        if stack is None or stack.session is None:
            return SessionState(Phase.CLOSED)
        return stack.session.state()

    def capture_restarts(self):
        stack = self.host.stack
        if stack is None or stack.session is None:
            return ()
        return stack.session.capture_restarts()

    def play_pointer(self, instruction, view, timeout_s, stopped, end_rule=EndRule.RELEASE):
        return self._session().play_pointer(instruction, view, timeout_s, stopped, end_rule)

    def send_keys(self, keys: list[str]) -> None:
        self._session().send_keys(keys)

    def type_text(self, text: str) -> None:
        self._session().type_text(text)

    def scroll(self, x: float, y: float, notches: int) -> None:
        self._session().scroll(x, y, notches)

    def frame(self, view) -> bytes:
        return self._session().frame(view)

    def keepalive(self) -> None:
        stack = self.host.stack
        if stack is not None and stack.session is not None:
            stack.session.keepalive()

    def paste_text(self, text: str, paste: str = "app") -> bool:
        """type's Linux extra: the Stack keyboard pastes ctrl+v, or ctrl+shift+v in a terminal."""
        chord = ("ctrl", "shift", "v") if paste == "terminal" else ("ctrl", "v")
        return bool(self.host.keyboard().type_text(text, paste=chord))


@dataclass(frozen=True)
class LinuxType(Type):
    """Type, with the terminal paste mode the Linux keyboard exposes."""

    paste: str = "app"
    tool: ClassVar[str] = "type"

    def run(self, session, mouse, stopped) -> str:
        if self.paste == "terminal":
            session.paste_text(self.text, "terminal")
            return f"typed {self.text!r} into the terminal"
        return super().run(session, mouse, stopped)


def _detail(action: Action) -> dict[str, Any]:
    """The structured fields the linux act has always put next to a successful step."""
    if isinstance(action, Click):
        return {"screen": [action.at.x, action.at.y],
                "button": 3 if action.button == "right" else 1,
                "count": action.count}
    if isinstance(action, Scroll):
        return {"screen": [action.at.x, action.at.y], "notches": action.notches}
    if isinstance(action, Move):
        return {"screen": [action.to.x, action.to.y]}
    if isinstance(action, Drag):
        return {"from": [action.start.x, action.start.y],
                "to": [action.end.x, action.end.y]}
    if isinstance(action, Type):
        return {"chars": len(action.text), "paste": getattr(action, "paste", "app")}
    if isinstance(action, Key):
        return {"keys": list(action.keys)}
    if isinstance(action, Wait):
        return {"seconds": action.seconds}
    return {}


class LinuxPlayer(BasePlayer):
    """The shared player, recording the StepResult rows the linux report has always shown."""

    def __init__(self, *args, **kwargs) -> None:
        self._results: list[StepResult] = []
        super().__init__(*args, **kwargs)

    def finish(self, step: Step, result: str, *, failed: bool) -> None:
        seconds = time.monotonic() - self.started if self.started else 0.0
        row = StepResult(step.id, step.action.tool, not failed, seconds,
                         {} if failed else _detail(step.action),
                         result if failed else "")
        with self.cond:
            self._results.append(row)
        super().finish(step, result, failed=failed)

    def results(self) -> list[StepResult]:
        with self.cond:
            return list(self._results)

    def queue_view(self) -> list[dict[str, str]]:
        with self.cond:
            return [{"id": step.id, "tool": step.action.tool} for step in self.queue]

    def known_ids(self) -> set[str]:
        with self.cond:
            known = {step.id for step in (*self.queue, *self.ended)}
            return known if self.playing is None else known | {self.playing.id}


def _point(place: FramePlace | None, args: dict, x_key: str, y_key: str) -> ScreenPoint:
    if place is None:
        raise Refused(NO_FRAME)
    try:
        return place.point(int(args[x_key]), int(args[y_key]))
    except ValueError as error:
        raise Refused(str(error)) from error


def parse_steps(specs: list[dict], place: FramePlace | None) -> list[Step]:
    """Validate the action specs the agent sent, exactly as the linux act always has."""
    steps: list[Step] = []
    seen: set[str] = set()
    for spec in specs:
        if not isinstance(spec, dict):
            raise Refused("each action must be an object")
        step_id = str(spec.get("id") or "")
        if not ID_PATTERN.match(step_id):
            raise Refused(f"an action id must match {ID_PATTERN.pattern}, got {step_id!r}")
        if step_id in seen:
            raise Refused(f"the id {step_id!r} is used twice in one call")
        seen.add(step_id)
        tool = str(spec.get("tool") or "")
        args = {k: v for k, v in spec.items() if k not in ("id", "tool")}
        action: Action
        if tool == "pointer":
            timeout = float(args.get("timeout_s", 15.0))
            if not 0 < timeout <= MAX_POINTER_TIMEOUT_S:
                raise Refused(f"timeout_s must be within 0..{MAX_POINTER_TIMEOUT_S:g}")
            if args.get("end", "release") not in ("release", "status"):
                raise Refused('end must be "release" or "status"')
            instruction = str(args.get("instruction") or "").strip()
            if not instruction:
                raise Refused("pointer needs an instruction")
            rule = EndRule.STATUS if args.get("end") == "status" else EndRule.RELEASE
            action = Pointer(instruction, None, timeout, rule)
        elif tool in ("click", "drag", "move", "scroll"):
            if place is None:
                raise Refused(NO_FRAME)
            for key in ("x", "y") if tool != "drag" else ("x", "y", "to_x", "to_y"):
                if not isinstance(args.get(key), int):
                    raise Refused(f"{tool} needs an integer {key}")
            if tool == "click":
                count = int(args.get("count", 1))
                if not 1 <= count <= MAX_CLICK_COUNT:
                    raise Refused(f"count must be within 1..{MAX_CLICK_COUNT}")
                if args.get("button", "left") not in ("left", "right"):
                    raise Refused('button must be "left" or "right"')
                button: ButtonName = "right" if args.get("button") == "right" else "left"
                action = Click(_point(place, args, "x", "y"), button, count)
            elif tool == "scroll":
                if not isinstance(args.get("notches"), int):
                    raise Refused("scroll needs integer notches")
                action = Scroll(_point(place, args, "x", "y"), int(args["notches"]))
            elif tool == "move":
                action = Move(_point(place, args, "x", "y"))
            else:
                action = Drag(_point(place, args, "x", "y"), _point(place, args, "to_x", "to_y"))
        elif tool == "type":
            if not isinstance(args.get("text"), str):
                raise Refused("type needs text")
            action = LinuxType(str(args["text"]), str(args.get("paste") or "app"))
        elif tool == "key":
            keys = args.get("keys")
            if not isinstance(keys, list) or not keys or not all(isinstance(k, str) for k in keys):
                raise Refused("key needs a non-empty list of key names")
            action = Key([str(key) for key in keys])
        elif tool == "wait":
            seconds = float(args.get("seconds", 1.0))
            if not 0 <= seconds <= MAX_WAIT_S:
                raise Refused(f"wait seconds must be within 0..{MAX_WAIT_S:g}")
            action = Wait(seconds)
        else:
            raise Refused(f"unknown tool {tool!r}: pointer, click, drag, move, scroll, type, key, wait")
        steps.append(Step(step_id, action))
    return steps


def change_for(specs: list[dict], place: FramePlace | None, remove: list[str],
               known: set[str]) -> Change:
    """The shared Change, with the old linux habit of ignoring unknown remove ids."""
    kept = tuple(step_id for step_id in remove if step_id in known)
    return Change(tuple(parse_steps(specs, place)), kept)


class LinuxHost:
    """Opens one Stack and one shared Player, and reports like the linux act always has."""

    def __init__(self, stack_factory: Callable[[], Any], mouse: Callable[[], Any],
                 keyboard: Callable[[], Any], window: Callable[[], str | None],
                 bridge: Callable[[], Any]) -> None:
        self._stack_factory = stack_factory
        self._mouse_device = mouse
        self._keyboard = keyboard
        self._window = window
        self._bridge = bridge
        self.stack: Any = None
        self.player: LinuxPlayer | None = None
        self.session = LinuxSession(self)
        self.screen = KwinScreen(self)
        self.mouse = UinputMouse(mouse)
        self.ended_state: SessionState | None = None

    def bridge(self):
        return self._bridge()

    def keyboard(self):
        return self._keyboard()

    def is_open(self) -> bool:
        stack = self.stack
        if stack is None or stack.session is None:
            return False
        return stack.session.state().phase not in ENDED_PHASES

    def ensure_open(self) -> tuple[bool, dict[str, Any]]:
        """Open the session when none is held. Returns (opened_now, timing)."""
        if self.is_open():
            return False, {}
        if self.stack is not None:
            self._discard()
        started = time.monotonic()
        stack = self._stack_factory()
        stack.open(window_title=self._window())
        self.stack = stack
        self.ended_state = None
        self.player = LinuxPlayer(self.session, self.mouse, self.screen,
                                  self._on_ended, TAKEOVER_S)
        return True, {"open_s": round(time.monotonic() - started, 2),
                      "timings": {k: round(v, 3) for k, v in getattr(stack, "timings", {}).items()}}

    def _on_ended(self, state: SessionState) -> None:
        log.info("the session ended: %s", state.shown())
        self.ended_state = state

    def close(self) -> dict[str, Any]:
        out: dict[str, Any] = {"closed": self.stack is not None}
        ended = self.ended_state
        self._discard()
        if ended is not None:
            out["ended"] = ended.shown()
        return out

    def _discard(self) -> None:
        player, stack = self.player, self.stack
        self.player = None
        self.stack = None
        if player is not None:
            try:
                player.shutdown()
            except RuntimeError as error:
                log.warning("player shutdown: %s", error)
        if stack is not None:
            try:
                stack.close()
            except Exception:  # noqa: BLE001
                log.warning("stack close failed\n%s", traceback.format_exc())


def screen_rect(value: Any) -> Rect:
    """Resolve the act watch argument to the screen rect the frame must show."""
    if isinstance(value, dict):
        rect = value.get("rect")
        if not isinstance(rect, (list, tuple)) or len(rect) != 4:
            raise Refused('watch.rect must be [x, y, w, h]')
        try:
            x, y, w, h = (int(item) for item in rect)
        except (TypeError, ValueError) as error:
            raise Refused(f'watch.rect must be four integers: {error}') from error
        if w < 1 or h < 1:
            raise Refused("watch.rect must have a positive width and height")
        return Rect(x=x, y=y, w=w, h=h)
    raise Refused('watch must be a window selector or {"rect": [x, y, w, h]}')
