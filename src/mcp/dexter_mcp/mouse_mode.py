"""MCP mouse policy. A held pointer is the only source of a correction."""

from enum import StrEnum

from dexter_client import (
    Action,
    Click,
    DexterSession,
    Drag,
    Move,
    Pointer,
    PointerFailed,
    PointerHow,
    Rect,
    ScreenPoint,
    Scroll,
    StepResult,
)
from vla_client.session import OutsideView, Refused

DIRECT = (Click, Drag, Move, Scroll)


def inside_view(point: ScreenPoint, view: Rect) -> bool:
    return view.x <= point.x < view.x + view.w and view.y <= point.y < view.y + view.h


def failed_view(error: Exception | None, target: Rect | int) -> Rect | None:
    if isinstance(error, OutsideView):
        return error.view
    if isinstance(error, PointerFailed) and error.end.how in (PointerHow.IMPOSSIBLE, PointerHow.TIMED_OUT):
        # Window IDs resolve at playback. A correction needs the exact rectangle used then.
        return error.end.view or (target if isinstance(target, Rect) else None)
    return None


class MouseMode(StrEnum):
    AUTO = "auto"
    VLA_FIRST = "vla-first"
    VLA_ONLY = "vla-only"

    @property
    def guidance(self) -> str:
        if self is MouseMode.AUTO:
            return ""
        if self is MouseMode.VLA_ONLY:
            return (
                "vla-only: use pointer for every mouse gesture, including drawing. "
                "Direct mouse actions are disabled. Retry a miss with a tighter view. "
                "Use key for shortcuts, type for text and wait for delays."
            )
        return (
            "vla-first: use pointer first for each target. Only a pointer held after timeout, impossible "
            "or a blocked out-of-view input can be replaced by one direct action. "
            "Send the correction alone with the same id and keep all points inside the original view. "
            "After a released or completed miss use a new pointer id with a tighter view."
        )

    def check_local(self, *, local_only: bool | None) -> None:
        if local_only and self is not MouseMode.AUTO:
            raise Refused(f"{self}: local_only is disabled. Start the model and open act normally.")

    def check_change(
        self,
        actions: list[Action],
        held: StepResult | None,
        session: DexterSession,
        *,
        editing: bool,
    ) -> None:
        if self is MouseMode.AUTO or not any(isinstance(a, DIRECT) for a in actions):
            return
        if self is MouseMode.VLA_ONLY or editing or len(actions) != 1:
            raise Refused(self.guidance)
        action = actions[0]
        if held is None or action.id != held.id or not isinstance(held.step.action, Pointer):
            raise Refused(self.guidance)
        view = failed_view(held.error, held.step.action.view)
        if view is None:
            raise Refused(self.guidance)
        if session.view_rect(held.step.action.view) != view:
            raise Refused("vla-first: the original view is unavailable or changed. Retry with pointer.")
        if isinstance(action, Drag):
            points = (action.start, action.end)
        elif isinstance(action, Move):
            points = (action.to,)
        else:
            points = (action.at,)
        if not all(inside_view(point, view) for point in points):
            raise Refused(f"vla-first: the correction must stay inside the failed pointer view {view}.")
