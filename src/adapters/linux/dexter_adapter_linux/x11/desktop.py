import threading
import time
from collections.abc import Iterable, Sequence
from contextlib import ExitStack, closing
from dataclasses import dataclass

from Xlib import X, error
from Xlib.ext import xtest

from dexter_adapter_linux.x11 import windows
from dexter_adapter_linux.x11.capture import monitor_rects
from dexter_adapter_linux.x11.display import XTEST_EXTENSION, has_xtest, open_display
from dexter_adapter_linux.x11.keys import SHIFT_KEYSYM, KeyMap, cannot_type, character_keysym, resolve_keys
from dexter_client.mouse import ButtonName, paced_drag
from vla_client.screen import MouseCommand, ScreenPoint, WindowInfo
from vla_protocol import Rect

MAX_CLICK_COUNT = 3
CLICK_GAP_S = 0.05
DRAG_HOLD_S = 0.1
DRAG_STEP_S = 0.01
VANISHED_WINDOW_ERRORS = (error.BadWindow, error.BadDrawable)
BUTTONS = {"left": 1, "right": 3}
SCROLL_UP_BUTTON = 4
SCROLL_DOWN_BUTTON = 5
KEYMAP_IDLE_S = 0.1


class KeyUnavailable(Exception):
    pass


class MustWait(Exception):
    def __init__(self, seconds: float) -> None:
        super().__init__(seconds)
        self.seconds = seconds


@dataclass
class Rebinding:
    original: tuple[int, ...]
    last_used: float


class X11Desktop:

    def __init__(self) -> None:
        display = open_display()
        if not has_xtest(display):
            display.close()
            raise RuntimeError(f"the X server has no {XTEST_EXTENSION} extension, so Dexter cannot send input")
        self.display = display
        self.root = display.screen().root
        self.lock = threading.RLock()
        self.pressed_buttons: set[ButtonName] = set()
        self.held_keys: list[int] = []
        self.held_keys_lock = threading.Lock()
        self.rebound: dict[int, Rebinding] = {}
        self.restorer: threading.Timer | None = None

    def display_rects(self) -> tuple[Rect, ...]:
        return monitor_rects()

    def list_windows(self) -> tuple[WindowInfo, ...]:
        with closing(open_display()) as display:
            return windows.list_windows(display, VANISHED_WINDOW_ERRORS)

    def position(self) -> ScreenPoint:
        with self.lock:
            pointer = self.root.query_pointer()
        return ScreenPoint(pointer.root_x, pointer.root_y)

    def apply(self, command: MouseCommand) -> None:
        self.apply_cancellable(command, None)

    def apply_cancellable(self, command: MouseCommand, stopped: threading.Event | None) -> None:
        self.go_to(command.position)
        self.set_button("left", down=command.left_down)
        self.set_button("right", down=command.right_down)
        if command.scroll_ticks:
            self.scroll(command.scroll_ticks, stopped)

    def move(self, to: ScreenPoint, stopped: threading.Event) -> None:
        if stopped.is_set():
            return
        self.go_to(to)

    def click(self, at: ScreenPoint, button: ButtonName, count: int, stopped: threading.Event) -> None:
        if not 1 <= count <= MAX_CLICK_COUNT:
            raise ValueError(f"count must be between 1 and {MAX_CLICK_COUNT}, got {count}")
        pressed = self.button(button)
        self.move(at, stopped)
        for index in range(count):
            if stopped.is_set() or (index > 0 and stopped.wait(CLICK_GAP_S)):
                return
            self.tap_button(pressed)

    def drag(self, start: ScreenPoint, end: ScreenPoint, stopped: threading.Event) -> None:
        self.drag_with_path(start, paced_drag(start, end, stopped, DRAG_STEP_S), stopped)

    def drag_with_path(self, start: ScreenPoint, path: Iterable[ScreenPoint], stopped: threading.Event) -> None:
        self.move(start, stopped)
        if stopped.is_set():
            return
        self.set_button("left", down=True)
        try:
            if stopped.wait(DRAG_HOLD_S):
                return
            for point in path:
                if stopped.is_set():
                    return
                self.go_to(point)
        finally:
            self.set_button("left", down=False)

    def release_all(self) -> None:
        for name in list(self.pressed_buttons):
            self.set_button(name, down=False)
        with self.held_keys_lock:
            held = list(self.held_keys)
        self.release_keys(held)
        self.restore_all()

    def type_text(self, text: str, stopped: threading.Event) -> None:
        for index, character in enumerate(text):
            if stopped.is_set():
                return
            keysym = character_keysym(character, index)
            try:
                self.press_keysyms([keysym])
            except KeyUnavailable as failure:
                raise cannot_type(character, index) from failure

    def require_keys(self, keys: Sequence[str]) -> None:
        resolve_keys(keys)

    def press_keys(self, keys: Sequence[str], stopped: threading.Event) -> None:
        keysyms = resolve_keys(keys)
        if stopped.is_set():
            return
        try:
            self.press_keysyms(keysyms)
        except KeyUnavailable as failure:
            raise ValueError(f"cannot press {list(keys)!r}: {failure}") from failure

    def press_keysyms(self, keysyms: list[int]) -> None:
        while True:
            with self.lock:
                try:
                    keycodes = [keycode for keysym in keysyms for keycode in self.keycodes_for(keysym)]
                except MustWait as wait:
                    pause = wait.seconds
                else:
                    self.press_keycodes(keycodes)
                    return
            time.sleep(pause)

    def press_keycodes(self, keycodes: list[int]) -> None:
        pressed: list[int] = []
        try:
            for keycode in keycodes:
                self.send(X.KeyPress, keycode)
                with self.held_keys_lock:
                    self.held_keys.append(keycode)
                pressed.append(keycode)
        finally:
            self.release_keys(pressed)

    def keycodes_for(self, keysym: int) -> list[int]:
        keymap = self.read_keymap()
        binding = keymap.find(keysym)
        if binding is None:
            return [self.bind_spare(keymap, keysym)]
        if binding.keycode in self.rebound:
            self.rebound[binding.keycode].last_used = time.monotonic()
        if not binding.shifted:
            return [binding.keycode]
        shift = keymap.find(SHIFT_KEYSYM)
        if shift is None:
            raise KeyUnavailable(f"the keyboard has no shift key for keysym {keysym:#x}")
        return [shift.keycode, binding.keycode]

    def read_keymap(self) -> KeyMap:
        with self.lock:
            info = self.display.display.info
            first = info.min_keycode
            return KeyMap(first, self.display.get_keyboard_mapping(first, info.max_keycode - first + 1))

    def bind_spare(self, keymap: KeyMap, keysym: int) -> int:
        keycode = keymap.spare_keycode()
        if keycode is None:
            keycode = self.free_oldest_rebinding(keysym)
            keymap = self.read_keymap()
        original = keymap.row(keycode)
        catcher = error.CatchError()
        self.display.change_keyboard_mapping(keycode, [(keysym,) * len(original)], onerror=catcher)
        self.display.sync()
        self.raise_failure(catcher, "the keyboard mapping change")
        self.rebound[keycode] = Rebinding(original, time.monotonic())
        self.schedule_restore(KEYMAP_IDLE_S)
        return keycode

    def free_oldest_rebinding(self, keysym: int) -> int:
        if not self.rebound:
            raise KeyUnavailable(f"the keyboard has no free keycode for keysym {keysym:#x}")
        keycode = min(self.rebound, key=lambda candidate: self.rebound[candidate].last_used)
        remaining = self.rebound[keycode].last_used + KEYMAP_IDLE_S - time.monotonic()
        if remaining > 0:
            raise MustWait(remaining)
        self.restore(keycode)
        return keycode

    def schedule_restore(self, delay: float) -> None:
        if self.restorer is None:
            self.restorer = threading.Timer(delay, self.restore_idle)
            self.restorer.daemon = True
            self.restorer.start()

    def restore_idle(self) -> None:
        with self.lock:
            self.restorer = None
            now = time.monotonic()
            for keycode in list(self.rebound):
                if now - self.rebound[keycode].last_used >= KEYMAP_IDLE_S:
                    self.restore(keycode)
            if self.rebound:
                oldest = min(rebinding.last_used for rebinding in self.rebound.values())
                self.schedule_restore(max(0.0, oldest + KEYMAP_IDLE_S - time.monotonic()))

    def restore_all(self) -> None:
        while True:
            with self.lock:
                if not self.rebound:
                    if self.restorer is not None:
                        self.restorer.cancel()
                        self.restorer = None
                    return
                keycode = min(self.rebound, key=lambda candidate: self.rebound[candidate].last_used)
                remaining = self.rebound[keycode].last_used + KEYMAP_IDLE_S - time.monotonic()
                if remaining <= 0:
                    self.restore(keycode)
                    continue
            time.sleep(remaining)

    def restore(self, keycode: int) -> None:
        original = self.rebound.pop(keycode).original
        self.display.sync()
        catcher = error.CatchError()
        self.display.change_keyboard_mapping(keycode, [original], onerror=catcher)
        self.display.sync()
        self.raise_failure(catcher, "the keyboard mapping restore")

    def send(self, kind: int, detail: int = 0, x: int = 0, y: int = 0) -> None:
        with self.lock:
            catcher = error.CatchError()
            xtest.FakeInput(
                display=self.display.display,
                onerror=catcher,
                opcode=self.display.display.get_extension_major(xtest.extname),
                event_type=kind,
                detail=detail,
                time=X.CurrentTime,
                root=X.NONE,
                x=x,
                y=y,
            )
            self.display.sync()
            self.raise_failure(catcher, "the input event")

    def raise_failure(self, catcher: error.CatchError, what: str) -> None:
        failure = catcher.get_error()
        if failure is not None:
            raise RuntimeError(f"the X server refused {what}: {failure}")

    def go_to(self, point: ScreenPoint) -> None:
        self.send(X.MotionNotify, x=point.x, y=point.y)

    def button(self, name: ButtonName) -> int:
        if name not in BUTTONS:
            raise ValueError(f"unknown button {name!r}; use left or right")
        return BUTTONS[name]

    def press_button(self, number: int) -> None:
        self.send(X.ButtonPress, number)

    def release_button(self, number: int) -> None:
        self.send(X.ButtonRelease, number)

    def tap_button(self, number: int) -> None:
        with self.lock:
            self.press_button(number)
            self.release_button(number)

    def scroll(self, ticks: int, stopped: threading.Event | None = None) -> None:
        number = SCROLL_UP_BUTTON if ticks > 0 else SCROLL_DOWN_BUTTON
        for _ in range(abs(ticks)):
            if stopped is not None and stopped.is_set():
                return
            self.tap_button(number)

    def set_button(self, name: ButtonName, *, down: bool) -> None:
        if down == (name in self.pressed_buttons):
            return
        if down:
            self.press_button(BUTTONS[name])
            self.pressed_buttons.add(name)
        else:
            self.release_button(BUTTONS[name])
            self.pressed_buttons.discard(name)

    def release_keys(self, keycodes: list[int]) -> None:
        with ExitStack() as releases:
            for keycode in keycodes:
                releases.callback(self.release_key, keycode)

    def release_key(self, keycode: int) -> None:
        try:
            self.send(X.KeyRelease, keycode)
        finally:
            with self.held_keys_lock:
                if keycode in self.held_keys:
                    self.held_keys.remove(keycode)
