"""Map KWin's logical workspace onto the displays covered by this session."""

import re
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass, field

from dexter_adapter_linux.kde.bridge import KWin
from vla_client.screen import ScreenPoint, WindowInfo
from vla_protocol import Rect

ACTIVATE_WAIT_S = 1.0
POLL_S = 0.025


def bounds(displays: tuple[Rect, ...]) -> Rect:
    left = min(rect.x for rect in displays)
    top = min(rect.y for rect in displays)
    right = max(rect.x + rect.w for rect in displays)
    bottom = max(rect.y + rect.h for rect in displays)
    return Rect(left, top, right - left, bottom - top)


def inside(inner: Rect, outer: Rect) -> bool:
    return (
        outer.x <= inner.x
        and outer.y <= inner.y
        and inner.x + inner.w <= outer.x + outer.w
        and inner.y + inner.h <= outer.y + outer.h
    )


@dataclass
class Workspace:
    bridge: KWin
    outputs: list[dict] = field(init=False)
    monitors: tuple[Rect, ...] = field(init=False)
    available: tuple[Rect, ...] = ()
    selected: tuple[str, Rect] | None = None
    ids: dict[str, int] = field(default_factory=dict)
    lock: threading.RLock = field(default_factory=threading.RLock)

    def __post_init__(self) -> None:
        self.outputs = self.bridge.call("outputs")["outputs"]
        self.monitors = tuple(dict.fromkeys(Rect.from_map(output) for output in self.outputs))
        if not self.monitors:
            raise RuntimeError("KWin reported no monitors")

    def bind(self, displays: tuple[Rect, ...]) -> None:
        # KDE can send the whole workspace as one PipeWire stream. Keep the
        # stream rectangle for capture, but only allow input on real outputs.
        if displays == (bounds(self.monitors),) and displays[0] not in self.monitors:
            self.available = self.monitors
            return
        if not displays or not set(displays).issubset(self.monitors):
            raise ValueError(f"shared displays {displays} do not match KWin monitors {self.monitors}")
        self.available = displays

    def monitor(self, display: Rect, *, position_known: bool) -> Rect:
        if position_known:
            return display
        matches = [r for r in self.monitors if (r.w, r.h) == (display.w, display.h)]
        if not matches:
            desktop = bounds(self.monitors)
            if (display.w, display.h) == (desktop.w, desktop.h):
                return desktop
        if len(matches) != 1:
            raise ValueError(f"portal omitted the position of a {display.w}x{display.h} monitor with no unique match")
        return matches[0]

    def covers(self, rect: Rect) -> bool:
        # Windows spanning monitors are usable when the entire desktop is shared.
        return any(inside(rect, d) for d in self.available) or (
            set(self.available) == set(self.monitors) and inside(rect, bounds(self.monitors))
        )

    def cursor(self) -> ScreenPoint:
        return ScreenPoint(**self.bridge.call("cursor"))

    def check(
        self,
        point: ScreenPoint | None = None,
        *,
        cursor: bool = False,
        motion: bool = False,
        x11_hit: Callable[[ScreenPoint], int] | None = None,
    ) -> None:
        # With no pinned window, the compositor still has a global keyboard
        # focus. Never type on an unshared monitor or click beyond the grant.
        if self.selected is None and len(self.available) < len(self.monitors):
            if cursor:
                point = self.cursor()
            elif point is None:
                windows = self.bridge.call("windows")["windows"]
                if not any(w["active"] and w["visible"] and self.covers(Rect.from_map(w["client"])) for w in windows):
                    raise ValueError("the active window is outside the shared displays")
        if point and not any(inside(Rect(point.x, point.y, 1, 1), d) for d in self.available):
            raise ValueError(f"{point} is outside the available monitors")
        selected = self.selected
        if selected is not None:
            uuid, rect = selected
            # Smooth movement may approach a target from outside its bounds. A
            # button press, scroll or drag always checks the actual hit target.
            at = {"x": point.x, "y": point.y} if point and not motion else None
            xid = x11_hit(point) if at and x11_hit else None
            self.bridge.call("check", uuid=uuid, rect=rect.to_map(), point=at, cursor=cursor, xid=xid)


class WindowControls:
    """Shared by the adapter and the desktop used by Dexter's action player."""

    _workspace: Workspace | None = None

    @property
    def workspace(self) -> Workspace:
        if self._workspace is None:
            raise RuntimeError("KWin access requires an open adapter.permissions() context")
        return self._workspace

    def output_details(self) -> list[dict]:
        ws = self.workspace
        return [{**o, "available": Rect.from_map(o) in ws.available} for o in ws.outputs]

    def display_rects(self) -> tuple[Rect, ...]:
        available = self.workspace.available
        # ThinSession streams its first rect. Include the virtual desktop first
        # so view resolution can address every shared output in global points.
        if len(available) > 1:
            return (bounds(available), *available)
        return available

    def window_details(self) -> list[dict]:
        ws = self.workspace
        with ws.lock:
            windows = ws.bridge.call("windows")["windows"]
            for w in windows:
                w["id"] = ws.ids.setdefault(w["uuid"], len(ws.ids) + 1)
                w["available"] = ws.covers(Rect.from_map(w["client"]))
            return list(reversed(windows))

    def list_windows(self) -> tuple[WindowInfo, ...]:
        return tuple(
            WindowInfo(w["id"], w["cls"], w["title"], Rect.from_map(w["client"]))
            for w in self.window_details()
            if w["visible"] and w["available"]
        )

    def resolve_window(self, target: str | int) -> dict:
        windows = self.window_details()
        if type(target) is int:
            matches = [w for w in windows if w["id"] == target]
        elif isinstance(target, str) and target.strip():
            key = target.strip().casefold()
            exact = [w for w in windows if w["uuid"].casefold().strip("{}") == key.strip("{}")]
            if exact or key.startswith("{") or re.fullmatch(r"[a-f0-9]{8}(?:-[a-f0-9]{4}){3}-[a-f0-9]{12}", key):
                matches = exact
            else:
                cls = key.startswith("class:")
                term = key[6:].strip() if cls else key
                matches = [w for w in windows if term and term in w["cls" if cls else "title"].casefold()]
        else:
            raise ValueError("specify a window id, UUID, title or class:name")
        if not matches:
            raise ValueError(f"no KWin window matches {target!r}")
        return matches[0]

    def select_window(self, target: str | int | None) -> dict | None:
        ws = self.workspace
        with ws.lock:
            if target is None:
                ws.selected = None
                return None
            window = self.resolve_window(target)
            if not (window["active"] and window["visible"] and window["available"]):
                raise ValueError(f"target window {target!r} is inactive or outside the shared displays")
            ws.selected = (window["uuid"], Rect.from_map(window["client"]))
            return window

    def focus_window(self, target: str | int) -> dict:
        with self.workspace.lock:
            window = self.resolve_window(target)
            if not window["available"]:
                raise ValueError(f"target window {target!r} is outside the shared displays")
            uuid = window["uuid"]
            self.workspace.bridge.call("focus", uuid=uuid)
            deadline = time.monotonic() + ACTIVATE_WAIT_S
            while time.monotonic() < deadline:
                current = self.resolve_window(uuid)
                if current["active"] and current["visible"]:
                    return self.select_window(uuid)
                time.sleep(POLL_S)
            raise ValueError(f"could not activate window {uuid}")

    def check_window(self) -> None:
        self.workspace.check()

    def move_window(self, target: str | int, rect: Rect) -> dict:
        ws = self.workspace
        if rect.w <= 0 or rect.h <= 0 or not ws.covers(rect):
            raise ValueError(f"requested frame geometry {rect} is outside the shared displays")
        with ws.lock:
            window = self.resolve_window(target)
            uuid = window["uuid"]
            ws.bridge.call("move", uuid=uuid, rect=rect.to_map())
            # On Wayland a client commits its new size asynchronously.
            deadline = time.monotonic() + ACTIVATE_WAIT_S
            while time.monotonic() < deadline:
                time.sleep(POLL_S)
                current = self.resolve_window(uuid)
                if current["frame"] != window["frame"] or current["frame"] == rect.to_map():
                    break
            else:
                raise ValueError(f"KWin did not change the geometry of {uuid}")
            if ws.selected is not None and ws.selected[0] == uuid:
                return self.select_window(uuid)
            return self.resolve_window(uuid)

    def minimize_window(self, target: str | int, *, restore: bool = False) -> dict:
        with self.workspace.lock:
            uuid = self.resolve_window(target)["uuid"]
            self.workspace.bridge.call("minimize", uuid=uuid, value=not restore)
            current = self.resolve_window(uuid)
            if current["minimized"] == restore:
                raise ValueError(f"KWin did not change the minimized state of {uuid}")
            return current
