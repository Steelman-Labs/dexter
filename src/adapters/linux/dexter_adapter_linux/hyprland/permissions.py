from collections.abc import Callable

from dexter_adapter_linux.hyprland.ipc import session_problem
from dexter_client.permissions import Permission, PermissionMissing


class HyprlandPermissions:
    """Hyprland asks for no consent: Dexter needs only its session and the tools."""

    def __init__(self, problem: Callable[[], str | None] = session_problem) -> None:
        self.problem = problem

    def missing(self) -> list[Permission]:
        return [] if self.problem() is None else [Permission.DISPLAY_ACCESS]

    def request(self, permission: Permission) -> None:
        if permission is not Permission.DISPLAY_ACCESS:
            raise ValueError(f"{permission.value} is not a permission on Hyprland")
        raise PermissionMissing([permission], self.problem() or "Open the session again.")
