"""Translate MCP selectors and image pixels into session-local desktop targets."""

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

from dexter_client import DexterSession, Frame
from dexter_mcp.config import NO_FRAME
from vla_client.session import Refused, View
from vla_protocol import Rect

Selector = int | str


class Area(BaseModel):
    x: int = Field(description="Left edge in screen points, or pixels with relative_to=frame.")
    y: int = Field(description="Top edge in the same units as x.")
    w: int = Field(gt=0, description="Width.")
    h: int = Field(gt=0, description="Height.")
    relative_to: Literal["screen", "frame"] = "screen"

    def rect(self, frame: Frame | None = None) -> Rect:
        if self.relative_to == "screen":
            return Rect(self.x, self.y, self.w, self.h)
        if frame is None:
            raise Refused(NO_FRAME)
        point = frame.point(self.x, self.y)
        if self.x + self.w > frame.width or self.y + self.h > frame.height:
            raise Refused(f"area is outside the last {frame.width}x{frame.height} frame")
        right = frame.rect.x + round((self.x + self.w) * frame.rect.w / frame.width)
        bottom = frame.rect.y + round((self.y + self.h) * frame.rect.h / frame.height)
        return Rect(point.x, point.y, max(1, right - point.x), max(1, bottom - point.y))


class WindowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    op: Literal["activate", "move", "minimize", "restore", "release"]
    target: Selector | None = Field(default=None, description="Window number, UUID, title or class:substring.")
    rect: Area | None = Field(default=None, description="New outer window bounds in screen points for move.")

    @classmethod
    def for_target(cls, value: "Selector | WindowRequest") -> "WindowRequest":
        return value if isinstance(value, cls) else cls(op="activate", target=value)

    def label(self) -> str:
        if self.op == "release":
            return "Release selection"
        target = f"#{self.target}" if isinstance(self.target, int) else self.target
        label = f"{self.op.capitalize()} {target}"
        if self.rect is not None:
            r = self.rect
            label += f" → ({r.x}, {r.y}) · {r.w}×{r.h}"
        return label

    @model_validator(mode="after")
    def check_arguments(self):
        if self.op == "release":
            if self.target is not None:
                raise ValueError("release takes no target")
        elif self.target is None:
            raise ValueError(f"{self.op} requires a target")
        if self.op == "move":
            if self.rect is None or self.rect.relative_to != "screen":
                raise ValueError("move needs rect in screen points")
        elif self.rect is not None:
            raise ValueError("rect only applies to move")
        return self


def window_id(session: DexterSession, target: Selector) -> int:
    if isinstance(target, int):
        return target
    resolve = getattr(session.adapter, "resolve_window", None)
    if resolve is None:
        raise Refused("This desktop requires a numeric window ID or screen rectangle.")
    return resolve(target)["id"]


def resolve_view(value: Selector | Area | None, session: DexterSession, frame: Frame | None) -> View | None:
    if isinstance(value, Area):
        return value.rect(frame)
    return window_id(session, value) if value is not None else None


def manage_window(session: DexterSession, request: WindowRequest, selected: int | None) -> int | None:
    adapter = session.adapter
    if not hasattr(adapter, "focus_window"):
        raise Refused("Window management requires the KDE adapter.")
    if request.op == "release":
        adapter.select_window(None)
        return None
    target = window_id(session, request.target)
    if request.op == "move":
        adapter.move_window(target, request.rect.rect())
    elif request.op == "activate":
        return adapter.focus_window(target)["id"]
    else:
        adapter.minimize_window(target, restore=request.op == "restore")
        if request.op == "minimize" and target == selected:
            adapter.select_window(None)
            return None
    return selected


def target_details(session: DexterSession) -> str:
    adapter = session.adapter
    if not hasattr(adapter, "window_details"):
        return ""
    lines = []
    position = session.desktop.position()
    lines.append(f"cursor at screen point ({position.x}, {position.y})")
    for output in adapter.output_details():
        lines.append(
            f"output {output['name']}: {output['w']}x{output['h']} at ({output['x']}, {output['y']}) "
            f"scale={output.get('scale', 1)} available={output['available']}"
        )
    for window in adapter.window_details():
        rect = window["client"]
        outer = window.get("frame", rect)
        lines.append(
            f"window {window['id']}: {window['uuid']} [{window['cls']}] {window['title']!r} "
            f"{rect['w']}x{rect['h']} at ({rect['x']}, {rect['y']}) "
            f"outer={outer['w']}x{outer['h']} at ({outer['x']}, {outer['y']}) "
            f"output={window.get('output')} active={window['active']} minimized={window['minimized']} available={window['available']}"
        )
    return "\n".join(lines)
