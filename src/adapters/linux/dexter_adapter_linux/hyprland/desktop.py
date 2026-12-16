from collections.abc import Sequence
from threading import Event

from dexter_adapter_linux.hyprland import config, ipc
from dexter_adapter_linux.hyprland.link import Link
from dexter_adapter_linux.hyprland.virtual_keyboard import resolve_keys
from dexter_client.mouse import drag_path
from vla_client.screen import ButtonName, MouseCommand, ScreenPoint, WindowInfo, sizeable
from vla_protocol import Rect


def window_info(client: dict) -> WindowInfo:
    identifier = int(client.get("stableId") or client["address"], 16)
    return WindowInfo(identifier, client["class"], client["title"], Rect(*client["at"], *client["size"]))


class HyprlandDesktop:
    def __init__(self, link: Link) -> None:
        self.link = link
        self.held: set[int] = set()

    def display_rects(self) -> tuple[Rect, ...]:
        return ipc.monitor_rects()

    def list_windows(self) -> tuple[WindowInfo, ...]:
        clients = ipc.query("clients")
        return sizeable([window_info(c) for c in clients if c["mapped"] and not c["hidden"] and c["visible"]])

    def position(self) -> ScreenPoint:
        return self.link.position()

    def set_button(self, button: ButtonName, *, down: bool) -> None:
        code = config.BUTTON_CODES[button]
        with self.link.lock:
            if down == (code in self.held):
                return
            self.link.require_open()
            self.link.input.button(code, down=down)
            if down:
                self.held.add(code)
            else:
                self.held.discard(code)

    def apply(self, command: MouseCommand) -> None:
        self.link.move(command.position)
        self.set_button("left", down=command.left_down)
        self.set_button("right", down=command.right_down)
        if command.scroll_ticks:
            with self.link.lock:
                self.link.require_open()
                self.link.input.scroll(command.scroll_ticks)

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        if not stopped.is_set():
            self.link.move(to)

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        if not 1 <= count <= config.MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {config.MAX_CLICK_COUNT}")
        self.move(at, stopped)
        for index in range(count):
            if stopped.is_set():
                return
            self.set_button(button, down=True)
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
        self.set_button("left", down=True)
        try:
            stopped.wait(config.DRAG_HOLD_S)
            for point in drag_path(start, end):
                if stopped.is_set():
                    return
                self.link.move(point)
                stopped.wait(config.DRAG_STEP_S)
        finally:
            self.set_button("left", down=False)

    def release_all(self) -> None:
        with self.link.lock:
            if self.link.closed:
                self.held.clear()
                return
            for code in sorted(self.held):
                self.link.input.button(code, down=False)
                self.held.discard(code)

    def type_text(self, text: str, stopped: Event) -> None:
        # wtype maps each character to a keysym of its own keymap, so any Unicode text types.
        if stopped.is_set():
            return
        self.link.require_open()
        ipc.run_tool([*config.WTYPE, "-"], text.encode())

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        if not keys:
            raise ValueError("no keys given")
        resolve_keys(keys)
        if stopped.is_set():
            return
        # Not wtype: Hyprland would match its binds against the wrong keycodes.
        with self.link.lock:
            self.link.require_open()
            self.link.input.press_keys(keys)
