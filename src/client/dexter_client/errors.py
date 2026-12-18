from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING

from vla_client.screen import ScreenPoint
from vla_client.session import KeyRefused as ServerKeyRefused
from vla_client.session import PointerEnd, SessionState

if TYPE_CHECKING:
    from dexter_client.adapter import Holder
    from dexter_client.frame import Frame
    from dexter_client.permissions import Permission

__all__ = [
    "BatchEnded",
    "BatchHeld",
    "Cancelled",
    "KeyRefused",
    "NotReady",
    "PermissionMissing",
    "PointerFailed",
    "ScreenBusy",
    "SessionBusy",
    "SessionEnded",
    "SessionError",
    "StaleFrame",
    "TakeoverLost",
    "UserTookControl",
]


class SessionError(Exception):
    pass


class KeyRefused(ServerKeyRefused, SessionError):
    pass


def key_refused(error: ServerKeyRefused) -> KeyRefused:
    if isinstance(error, KeyRefused):
        return error
    return KeyRefused(str(error), error.status_code)


class ScreenBusy(SessionError):

    def __init__(self, holder: "Holder | None") -> None:
        self.holder = holder
        if holder is None:
            super().__init__("Another VLA session holds the screen. Its holder did not write its process id yet.")
        else:
            super().__init__(
                f"Another VLA session holds the screen: process {holder.pid}, started {holder.started_at}. "
                "Close that session first."
            )


class PermissionMissing(SessionError):

    def __init__(self, missing: "Sequence[Permission]", recovery: str) -> None:
        if not missing:
            raise ValueError("PermissionMissing needs at least one missing permission")
        self.missing = tuple(missing)
        self.recovery = recovery
        names = " and ".join(permission.value for permission in self.missing)
        super().__init__(f"{names} {'is' if len(self.missing) == 1 else 'are'} missing. {recovery}")


class SessionBusy(SessionError):

    def __init__(self, detail: str = "a batch is running or held") -> None:
        super().__init__(f"The session is busy: {detail}. Wait for the batch, edit it or stop it first.")


class BatchEnded(SessionError):

    def __init__(self) -> None:
        super().__init__("The batch has ended. Submit a new batch.")


class BatchHeld(SessionError):

    def __init__(self, step_id: str) -> None:
        self.step_id = step_id
        super().__init__(f"The batch is held at {step_id}. The edit did not change it.")


class Cancelled(SessionError):

    def __init__(self) -> None:
        super().__init__("The action was stopped before it ran.")


class StaleFrame(SessionError):

    def __init__(self) -> None:
        super().__init__("This frame is from an earlier session. Ask the current session for a new frame.")


class NotReady(SessionError):

    def __init__(self, state: SessionState, waited_s: float) -> None:
        self.state = state
        super().__init__(f"The session was not ready within {waited_s:g} s: {state.shown()}")


class SessionEnded(SessionError):

    def __init__(self, state: SessionState) -> None:
        self.state = state
        super().__init__(f"The session ended: {state.shown()}")


class UserTookControl(SessionEnded):
    pass


def screen_place(point: ScreenPoint) -> str:
    return f"screen point ({point.x}, {point.y})"


def frame_place(frame: "Frame | None") -> Callable[[ScreenPoint], str]:
    def place(point: ScreenPoint) -> str:
        if frame is None:
            return screen_place(point)
        if not frame.covers(point):
            return f"{screen_place(point)}, outside this frame"
        x, y = frame.pixel(point)
        return f"pixel ({x}, {y}) of this frame"

    return place


def pointer_input(end: PointerEnd, place: Callable[[ScreenPoint], str] = screen_place) -> str:
    if not end.acted:
        return "no press and no scroll"
    parts = [f"{press.button.value} press at {place(press.point)}" for press in end.presses]
    if end.scrolls:
        net = sum(turn.ticks for turn in end.scrolls)
        where = place(end.scrolls[0].point)
        if net == 0:
            parts.append(f"scrolls up and down that cancel out at {where}")
        else:
            parts.append(f"{abs(net)} scroll ticks {'down' if net < 0 else 'up'} at {where}")
    return ", ".join(parts)


def pointer_outcome(end: PointerEnd, place: Callable[[ScreenPoint], str] = screen_place) -> str:
    tries = "" if end.tries == 1 else f" over {end.tries} tries"
    return f"{end.how.value} after {end.seconds:g} s{tries}, {pointer_input(end, place)}"


class PointerFailed(SessionError):

    def __init__(self, end: PointerEnd) -> None:
        self.end = end
        super().__init__(f"the pointer did not do its job: {pointer_outcome(end)}")


class TakeoverLost(SessionError):

    def __init__(self, cause: Exception) -> None:
        self.cause = cause
        super().__init__(f"Dexter can no longer see the user's mouse, so it stopped: {cause}")
