from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager, suppress
from threading import Event

from dexter_adapter_linux.hyprland import config, ipc
from dexter_adapter_linux.hyprland.keys import KEYMAP, resolve_keys, text_keymaps
from dexter_adapter_linux.hyprland.link import Link
from dexter_adapter_linux.hyprland.xwayland import focused_x11_keys, require_typeable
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
    def __init__(
        self, link: Link, x11_keys: Callable[[], dict[str, tuple[int, int]] | None] = focused_x11_keys
    ) -> None:
        self.link = link
        self.x11_keys = x11_keys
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
        # One lock for the whole command, and the watch reports a takeover under it too:
        # a takeover lands between commands, never between a move and its press.
        stopped = command.stopped
        with self.link.lock:
            self.link.move(command.position, stopped)
            # A stopped command still releases: set_button skips only presses.
            self.set_button("left", down=command.left_down, stopped=stopped)
            self.set_button("right", down=command.right_down, stopped=stopped)
            if command.scroll_ticks and not (stopped is not None and stopped.is_set()):
                self.link.require_open()
                self.link.input.scroll(command.scroll_ticks)

    @contextmanager
    def pressed(self, button: ButtonName, stopped: Event) -> Iterator[None]:
        """Hold a button for the body, and release it however the press or the body ends.

        The press is inside the try: one whose sync timed out may have reached the compositor.
        """
        try:
            self.set_button(button, down=True, stopped=stopped)
            yield
        except BaseException:
            # The release must not hide why the press or the body failed.
            with suppress(Exception):
                self.set_button(button, down=False)
            raise
        self.set_button(button, down=False)

    def move(self, to: ScreenPoint, stopped: Event) -> None:
        self.link.move(to, stopped)

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: Event) -> None:
        if not 1 <= count <= config.MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {config.MAX_CLICK_COUNT}")
        self.move(at, stopped)
        for index in range(count):
            if stopped.is_set():
                return
            with self.pressed(button, stopped):
                stopped.wait(config.CLICK_HOLD_S)
            if index + 1 < count:
                stopped.wait(config.CLICK_GAP_S)

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: Event) -> None:
        self.move(start, stopped)
        if stopped.is_set():
            return
        with self.pressed("left", stopped):
            stopped.wait(config.DRAG_HOLD_S)
            for point in drag_path(start, end):
                if stopped.is_set():
                    return
                self.link.move(point, stopped)
                stopped.wait(config.DRAG_STEP_S)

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
        """Type any Unicode text through a keymap of its own, then put the US keymap back.

        An X11 app never sees that keymap, so there the text goes through the keys of its own keymap.

        The lock is taken per character, so the mouse watch keeps polling during long text.
        """
        self.link.require_open()
        runs = self.text_runs(text)
        typed, tapping, uploaded, failed = 0, False, False, False

        def tap(*key: int) -> None:
            nonlocal tapping
            tapping = True
            self.link.input.tap(*key)
            tapping = False

        try:
            for run, keymap, keys in runs:
                if not self.under_lock(stopped, self.link.input.use_keymap, keymap):
                    return
                uploaded = True
                stopped.wait(config.TEXT_KEYMAP_SETTLE_S)
                for character in run:
                    if not self.under_lock(stopped, tap, *keys[character]):
                        return
                    typed += 1
                    stopped.wait(config.TYPE_KEY_GAP_S)
        except Exception as error:
            failed = True
            # A tap whose sync failed was sent, so the compositor may have typed it.
            maybe = " or one more" if tapping else ""
            raise RuntimeError(
                f"{error}. Typed {typed}{maybe} of {len(text)} characters, so check the field before typing again"
            ) from error
        finally:
            if uploaded:
                try:
                    self.under_lock(None, self.link.input.use_keymap, KEYMAP)
                except Exception as error:
                    if not failed:
                        raise RuntimeError(
                            f"cannot put the US keymap back after typing: {error}. Typed {typed} of {len(text)} "
                            "characters, so check the field before typing again"
                        ) from error

    def text_runs(self, text: str) -> list[tuple[str, str, dict[str, tuple[int, ...]]]]:
        """Split text into runs, each with the keymap to upload and the key of each character."""
        runs = text_keymaps(text)
        keys = self.x11_keys()
        if keys is None:
            return [(run, own.keymap, {char: (code,) for char, code in own.codes.items()}) for run, own in runs]
        require_typeable(text, keys)
        return [(text, KEYMAP, keys)] if text else []

    def under_lock(self, stopped: Event | None, send, *args) -> bool:
        """Send under the link's lock unless the action stopped; return whether it was sent."""
        with self.link.lock:
            self.link.require_open()
            if stopped is not None and stopped.is_set():
                return False
            send(*args)
            return True

    def require_keys(self, keys: Sequence[str]) -> None:
        if not keys:
            raise ValueError("no keys given")
        resolve_keys(keys)

    def press_keys(self, keys: Sequence[str], stopped: Event) -> None:
        self.require_keys(keys)
        with self.link.lock:
            self.link.require_open()
            # Checked under the lock: a cursor poll can hold it while the action is stopped.
            if stopped.is_set():
                return
            self.link.input.press_keys(keys, stopped)
