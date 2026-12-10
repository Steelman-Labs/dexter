from typing import Literal, Protocol

from vla_client.screen import ScreenPoint

ButtonName = Literal["left", "right"]


class RawMouse(Protocol):
    def move(self, to: ScreenPoint) -> None: ...

    def click(self, at: ScreenPoint, button: ButtonName, count: int) -> None: ...

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None: ...
