import importlib
import os
import select
import shutil
import subprocess
import threading
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path

import pytest

X = pytest.importorskip("Xlib.X")
xdisplay = pytest.importorskip("Xlib.display")

REQUIRE_VARIABLE = "DEXTER_REQUIRE_X11"
SERVER_START_S = 15.0
SERVER_STOP_S = 5.0
WAIT_S = 5.0
POLL_S = 0.01
EVENT_POLL_S = 0.02
SETTLE_S = 0.4
RECORDER_MASK = (
    X.ButtonPressMask | X.ButtonReleaseMask | X.PointerMotionMask | X.KeyPressMask | X.KeyReleaseMask
)


def x11(module: str):
    return importlib.import_module(f"dexter_adapter_linux.x11.{module}")


def unavailable(reason: str):
    if os.environ.get(REQUIRE_VARIABLE):
        pytest.fail(f"{REQUIRE_VARIABLE} is set but {reason}")
    pytest.skip(reason)


def require_display() -> str:
    name = os.environ.get("DISPLAY")
    if not name:
        unavailable("DISPLAY is not set")
    return name


def wait_until(condition: Callable[[], bool], what: str, timeout_s: float = WAIT_S) -> None:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return
        time.sleep(POLL_S)
    raise AssertionError(f"timed out after {timeout_s} s waiting for {what}")


@contextmanager
def serve(binary: str, *arguments: str, environment: dict[str, str] | None = None) -> Iterator[str]:
    if shutil.which(binary) is None:
        unavailable(f"{binary} is not installed")
    read_end, write_end = os.pipe()
    process = subprocess.Popen(
        [binary, "-displayfd", str(write_end), *arguments],
        pass_fds=[write_end],
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    os.close(write_end)
    try:
        ready, _, _ = select.select([read_end], [], [], SERVER_START_S)
        if not ready:
            raise AssertionError(f"{binary} did not report a display within {SERVER_START_S} s")
        number = os.read(read_end, 32).decode().strip()
        yield f":{number}"
    finally:
        os.close(read_end)
        process.terminate()
        process.wait(SERVER_STOP_S)


class Recorder:

    def __init__(self, x: int, y: int, w: int, h: int, *, background: int = 0x202020) -> None:
        self.display = xdisplay.Display()
        screen = self.display.screen()
        self.window = screen.root.create_window(
            x,
            y,
            w,
            h,
            0,
            screen.root_depth,
            X.InputOutput,
            X.CopyFromParent,
            background_pixel=background,
            override_redirect=True,
            event_mask=RECORDER_MASK,
        )
        self.window.map()
        self.display.sync()
        self.events: list[tuple] = []
        self.guard = threading.Lock()
        self.running = True
        self.thread = threading.Thread(target=self.collect, name="recorder", daemon=True)
        self.thread.start()

    def collect(self) -> None:
        while self.running:
            ready, _, _ = select.select([self.display.fileno()], [], [], EVENT_POLL_S)
            if not ready:
                continue
            for _ in range(self.display.pending_events()):
                event = self.display.next_event()
                if event.type == X.MappingNotify:
                    self.display.refresh_keyboard_mapping(event)
                    continue
                with self.guard:
                    self.events.append(self.describe(event))

    def describe(self, event) -> tuple:
        if event.type in (X.KeyPress, X.KeyRelease):
            column = 1 if event.state & X.ShiftMask else 0
            keysym = self.display.keycode_to_keysym(event.detail, column)
            name = "key_down" if event.type == X.KeyPress else "key_up"
            return (name, keysym, event.time)
        names = {X.ButtonPress: "down", X.ButtonRelease: "up", X.MotionNotify: "motion"}
        return (names[event.type], event.root_x, event.root_y, event.detail, event.time)

    def focus(self) -> None:
        self.window.set_input_focus(X.RevertToParent, X.CurrentTime)
        self.display.sync()

    def snapshot(self) -> list[tuple]:
        with self.guard:
            return list(self.events)

    def of_kind(self, kind: str) -> list[tuple]:
        return [event for event in self.snapshot() if event[0] == kind]

    def close(self) -> None:
        self.running = False
        self.thread.join(SERVER_STOP_S)
        self.window.destroy()
        self.display.sync()
        self.display.close()


@contextmanager
def recorder(
    x: int = 100, y: int = 100, w: int = 400, h: int = 300, background: int = 0x202020
) -> Iterator[Recorder]:
    made = Recorder(x, y, w, h, background=background)
    try:
        yield made
    finally:
        made.close()


def pointer_mask() -> int:
    display = xdisplay.Display()
    try:
        return display.screen().root.query_pointer().mask
    finally:
        display.close()


def screen_size() -> tuple[int, int]:
    display = xdisplay.Display()
    try:
        screen = display.screen()
        return screen.width_in_pixels, screen.height_in_pixels
    finally:
        display.close()


BUTTON_MASK = X.Button1Mask | X.Button2Mask | X.Button3Mask | X.Button4Mask | X.Button5Mask


@dataclass(frozen=True)
class Nested:
    inner: str
    outer_origin: tuple[int, int]
    outer_desktop: object


@contextmanager
def nested_display() -> Iterator[Nested]:
    outer = require_display()
    desktop = x11("desktop").X11Desktop()
    with serve("Xephyr", "-screen", "800x600", "-ac") as inner:
        found: list = []

        def mapped() -> bool:
            found[:] = [window for window in desktop.list_windows() if window.owner == "Xephyr"]
            return bool(found)

        wait_until(mapped, f"the Xephyr window of {inner} on {outer}")
        yield Nested(inner, (found[0].rect.x, found[0].rect.y), desktop)


def xdotool(display_name: str, *arguments: str) -> str:
    if shutil.which("xdotool") is None:
        unavailable("xdotool is not installed")
    result = subprocess.run(
        ["xdotool", *arguments],
        env={**os.environ, "DISPLAY": display_name},
        capture_output=True,
        text=True,
        check=False,
    )
    return result.stdout.strip() if result.returncode == 0 else ""


@contextmanager
def line_reader(display_name: str, output: Path) -> Iterator[str]:
    if shutil.which("xterm") is None:
        unavailable("xterm is not installed")
    script = f'IFS= read -r line; printf %s "$line" > "{output}"'
    process = subprocess.Popen(
        ["xterm", "-display", display_name, "-geometry", "60x5+0+0", "-e", "sh", "-c", script],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        found: list[str] = []

        def mapped() -> bool:
            found[:] = xdotool(display_name, "search", "--onlyvisible", "--class", "xterm").split()
            return bool(found)

        wait_until(mapped, f"the xterm window on {display_name}", SERVER_START_S)
        yield found[0]
    finally:
        process.kill()
        process.wait(SERVER_STOP_S)
