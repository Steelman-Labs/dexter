"""MCP mouse policy. A held pointer is the only source of a correction."""

from enum import StrEnum

from dexter_client import Action, Click, DexterSession, Drag, Move, Pointer, Scroll, StepResult
from dexter_mcp.pointer import OutsideView, UnreachedTarget, inside_view
from vla_client.session import Refused

DIRECT = (Click, Drag, Move, Scroll)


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
        if (
            held is None
            or action.id != held.id
            or not isinstance(held.step.action, Pointer)
            or not isinstance(held.error, (UnreachedTarget, OutsideView))
        ):
            raise Refused(self.guidance)
        view = held.error.view
        if view is None or session.view_rect(held.step.action.view) != view:
            raise Refused("vla-first: the original view is unavailable or changed. Retry with pointer.")
        if isinstance(action, Drag):
            points = (action.start, action.end)
        elif isinstance(action, Move):
            points = (action.to,)
        else:
            points = (action.at,)
        if not all(inside_view(point, view) for point in points):
            raise Refused(f"vla-first: the correction must stay inside the failed pointer view {view}.")
