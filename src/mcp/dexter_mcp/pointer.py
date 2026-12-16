"""Keep model input inside the requested view even when the server expands its crop."""

from dataclasses import dataclass

from vla_client.screen import MouseCommand, ScreenPoint
from vla_client.session import MouseOutput, PointerEnd, Refused
from vla_protocol import Rect

MAX_EVENTS = 8


@dataclass(frozen=True)
class PointerResult(PointerEnd):
    events: tuple[str, ...]


class UnreachedTarget(RuntimeError):
    """The model timed out or declared the instruction impossible."""

    def __init__(self, message: str, view: Rect | None) -> None:
        super().__init__(message)
        self.view = view


class OutsideView(Refused):
    def __init__(self, point: ScreenPoint, view: Rect) -> None:
        super().__init__(f"Blocked model input at screen point ({point.x}, {point.y}) outside view {view}")
        self.view = view


def inside_view(point: ScreenPoint, view: Rect) -> bool:
    return view.x <= point.x < view.x + view.w and view.y <= point.y < view.y + view.h


class ViewGuard:
    def __init__(self, view: Rect, output: MouseOutput, events: list[str]) -> None:
        self.view = view
        self.output = output
        self.events = events
        self.left = self.right = False

    def position(self) -> ScreenPoint:
        return self.output.position()

    def apply(self, command: MouseCommand) -> None:
        point = command.position
        if (command.left_down or command.right_down or command.scroll_ticks) and not inside_view(point, self.view):
            raise OutsideView(point, self.view)
        self.output.apply(command)
        if len(self.events) < MAX_EVENTS:
            pressed = []
            if command.left_down and not self.left:
                pressed.append("left")
            if command.right_down and not self.right:
                pressed.append("right")
            if command.scroll_ticks:
                pressed.append(f"scroll {command.scroll_ticks}")
            if pressed:
                self.events.append(f"{'+'.join(pressed)} at screen point ({point.x}, {point.y})")
        self.left, self.right = command.left_down, command.right_down
