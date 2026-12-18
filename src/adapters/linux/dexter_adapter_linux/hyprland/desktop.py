from collections.abc import Sequence
from threading import Event

from dexter_adapter_linux.hyprland import config, ipc
from dexter_adapter_linux.hyprland.keys import resolve_keys
from dexter_adapter_linux.hyprland.link import Link
from dexter_client.mouse import drag_path
from vla_client.screen import ButtonName, MouseCommand, ScreenPoint, WindowInfo, sizeable
from vla_protocol import Rect


def window_info(client: dict) -> WindowInfo:
    identifier = int(client.get("stableId") or client["address"], 16)
    return WindowInfo(identifier, client["class"], client["title"], Rect(*client["at"], *client["size"]))


def shown_workspaces(monitors: list[dict]) -> set[int]:
    shown = set()
    for monitor in monitors:
        for key in ("activeWorkspace", "specialWorkspace"):
            workspace = monitor.get(key) or {}
            if workspace.get("id"):
                shown.add(workspace["id"])
    return shown


def is_shown(client: dict, shown: set[int] | None) -> bool:
    if not client["mapped"] or client["hidden"]:
        return False
    if "visible" in client:
        return bool(client["visible"])
    # Hyprland before 0.54 reports no visibility: a window shows on a shown workspace or pinned.
    return bool(client.get("pinned")) or (shown is not None and client.get("workspace", {}).get("id") in shown)


class HyprlandDesktop:
    def __init__(self, link: Link) -> None:
        self.link = link
        self.held: set[int] = set()

    def display_rects(self) -> tuple[Rect, ...]:
        return ipc.monitor_rects()

    def list_windows(self) -> tuple[WindowInfo, ...]:
        clients = ipc.query("clients")
        shown = None if all("visible" in c for c in clients) else shown_workspaces(ipc.query("monitors"))
        return sizeable([window_info(c) for c in clients if is_shown(c, shown)])

    def position(self) -> ScreenPoint:
        return self.link.position()

    def set_button(self, button: ButtonName, *, down: bool, stopped: Event | None = None) -> None:
        code = config.BUTTON_CODES[button]
        with self.link.lock:
            if down == (code in self.held):
                return
            self.link.require_open()
            if down and stopped is not None and stopped.is_set():
                return
            if down:
                # Held before it is sent: a press that fails halfway still gets its release.
                self.held.add(code)
                self.link.input.button(code, down=True)
                return
            try:
                self.link.input.button(code, down=False)
            finally:
                self.held.discard(code)

    def apply(self, command: MouseCommand) -> None:
        # One lock for the whole command: the watch cannot report a takeover between its move and its press.
        with self.link.lock:
            self.link.move(command.position)
            self.set_button("left", down=command.left_down)
            self.set_button("right", down=command.right_down)
            if command.scroll_ticks:
                self.link.require_open()
                self.link.input.scroll(command.scroll_ticks)

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        self.link.move(to, stopped)

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        if not 1 <= count <= config.MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {config.MAX_CLICK_COUNT}")
        self.move(at, stopped)
        for index in range(count):
            if stopped.is_set():
                return
            self.set_button(button, down=True, stopped=stopped)
            try:
                stopped.wait(config.CLICK_HOLD_S)
            finally:
                self.set_button(button, down=False)
            if index + 1 < count:
                stopped.wait(config.CLICK_GAP_S)

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> None:
        self.move(start, stopped)
        if stopped.is_set():
            return
        self.set_button("left", down=True, stopped=stopped)
        try:
            stopped.wait(config.DRAG_HOLD_S)
            for point in drag_path(start, end):
                if stopped.is_set():
                    return
                self.link.move(point, stopped)
                stopped.wait(config.DRAG_STEP_S)
        finally:
            self.set_button("left", down=False)

    def release_all(self) -> None:
        with self.link.lock:
            if self.link.closed:
                self.held.clear()
                return
            # Every release is tried, so one failure leaves no other button held.
            failure: BaseException | None = None
            for code in sorted(self.held):
                try:
                    self.link.input.button(code, down=False)
                except BaseException as error:  # noqa: BLE001
                    failure = failure or error
                self.held.discard(code)
        if failure is not None:
            raise failure

    def type_text(self, text: str, stopped: Event) -> None:
        # wtype maps each character to a keysym of its own keymap, so any Unicode text types.
        self.link.require_open()
        ipc.type_text(text, stopped)

    def require_keys(self, keys: Sequence[str]) -> None:
        if not keys:
            raise ValueError("no keys given")
        resolve_keys(keys)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.require_keys(keys)
        # Not wtype: Hyprland would match its binds against the wrong keycodes.
        with self.link.lock:
            self.link.require_open()
            # Checked under the lock: a cursor poll can hold it while the action is stopped.
            if stopped.is_set():
                return
            self.link.input.press_keys(keys)
