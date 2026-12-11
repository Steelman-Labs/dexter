import ctypes
import logging
import threading
import time
from collections.abc import Iterator, Sequence
from contextlib import contextmanager
from ctypes import wintypes
from pathlib import Path

import mss
import numpy as np
from pynput import keyboard
from pynput.keyboard import Controller as KeyboardController

from vla_client.screen import (
    JPEG_QUALITY,
    CaptureLost,
    CaptureRestart,
    MouseCommand,
    PixelFrameSource,
    ScreenPoint,
    ScreenStream,
    StreamFrame,
    WindowInfo,
    sizeable,
)
from vla_protocol import Rect

log = logging.getLogger(__name__)

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
dwmapi = ctypes.WinDLL("dwmapi", use_last_error=True)

user32.CallNextHookEx.restype = ctypes.c_ssize_t
user32.CallNextHookEx.argtypes = (wintypes.HHOOK, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_WHEEL = 0x0800
WHEEL_DELTA = 120

GWL_EXSTYLE = -20
WS_EX_TOOLWINDOW = 0x00000080
DWMWA_EXTENDED_FRAME_BOUNDS = 9
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

WH_MOUSE_LL = 14
WM_QUIT = 0x0012
LLMHF_INJECTED = 0x00000001


class MOUSEINPUT(ctypes.Structure):
    _fields_ = (
        ("dx", wintypes.LONG),
        ("dy", wintypes.LONG),
        ("mouseData", wintypes.DWORD),
        ("dwFlags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


class _InputUnion(ctypes.Union):
    _fields_ = (("mi", MOUSEINPUT),)


class INPUT(ctypes.Structure):
    _anonymous_ = ("u",)
    _fields_ = (("type", wintypes.DWORD), ("u", _InputUnion))


class MSLLHOOKSTRUCT(ctypes.Structure):
    _fields_ = (
        ("pt", wintypes.POINT),
        ("mouseData", wintypes.DWORD),
        ("flags", wintypes.DWORD),
        ("time", wintypes.DWORD),
        ("dwExtraInfo", ctypes.c_size_t),
    )


HOOKPROC = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, ctypes.c_int, wintypes.WPARAM, wintypes.LPARAM)
WNDENUMPROC = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)


def enable_dpi_awareness() -> None:
    try:
        if user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4)):
            return
    except (AttributeError, OSError):
        pass
    try:
        user32.SetProcessDPIAware()
    except (AttributeError, OSError):
        pass


def send_mouse(flags: int, dx: int = 0, dy: int = 0, data: int = 0) -> None:
    item = INPUT(type=INPUT_MOUSE)
    item.mi = MOUSEINPUT(dx, dy, data, flags, 0, 0)
    sent = user32.SendInput(1, ctypes.byref(item), ctypes.sizeof(INPUT))
    if sent != 1:
        raise ctypes.WinError(ctypes.get_last_error())


def set_cursor(point: ScreenPoint) -> None:
    if not user32.SetCursorPos(int(point.x), int(point.y)):
        raise ctypes.WinError(ctypes.get_last_error())


def cursor_position() -> ScreenPoint:
    point = wintypes.POINT()
    if not user32.GetCursorPos(ctypes.byref(point)):
        raise ctypes.WinError(ctypes.get_last_error())
    return ScreenPoint(point.x, point.y)


def window_title(hwnd: int) -> str:
    length = user32.GetWindowTextLengthW(hwnd)
    if length <= 0:
        return ""
    buffer = ctypes.create_unicode_buffer(length + 1)
    user32.GetWindowTextW(hwnd, buffer, length + 1)
    return buffer.value


def window_owner(hwnd: int) -> str:
    pid = wintypes.DWORD()
    user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid.value)
    if not handle:
        return ""
    try:
        size = wintypes.DWORD(32768)
        buffer = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size)):
            return Path(buffer.value).stem
        return ""
    finally:
        kernel32.CloseHandle(handle)


def window_rect(hwnd: int) -> Rect | None:
    rect = wintypes.RECT()
    result = dwmapi.DwmGetWindowAttribute(
        hwnd, DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(rect), ctypes.sizeof(rect)
    )
    if result != 0:
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return None
    width, height = rect.right - rect.left, rect.bottom - rect.top
    if width <= 0 or height <= 0:
        return None
    return Rect(rect.left, rect.top, width, height)


def window_info(hwnd: int) -> WindowInfo | None:
    if not user32.IsWindowVisible(hwnd):
        return None
    if user32.GetWindowLongW(hwnd, GWL_EXSTYLE) & WS_EX_TOOLWINDOW:
        return None
    owner = window_owner(hwnd)
    if not owner:
        return None
    rect = window_rect(hwnd)
    if rect is None:
        return None
    return WindowInfo(int(hwnd), owner, window_title(hwnd), rect)


def resolve_key(name: str) -> "keyboard.Key | keyboard.KeyCode":
    if name in keyboard.Key.__members__:
        return keyboard.Key[name]
    if len(name) == 1:
        return keyboard.KeyCode.from_char(name)
    raise ValueError(f"unknown key {name!r}; use a pynput Key name or one character")


def resolve_keys(names: Sequence[str]) -> list["keyboard.Key | keyboard.KeyCode"]:
    if not names:
        raise ValueError("no keys given")
    return [resolve_key(name) for name in names]


class WinDesktop:
    def __init__(self) -> None:
        enable_dpi_awareness()
        self.keys = KeyboardController()
        self.held_keys: list = []
        self.held_keys_lock = threading.Lock()
        self.left_down = False
        self.right_down = False
        self.last_commanded_point: ScreenPoint | None = None

    def display_rects(self) -> tuple[Rect, ...]:
        with mss.mss() as source:
            return tuple(
                Rect(monitor["left"], monitor["top"], monitor["width"], monitor["height"])
                for monitor in source.monitors[1:]
            )

    def list_windows(self) -> tuple[WindowInfo, ...]:
        windows: list[WindowInfo] = []

        def callback(hwnd, _lparam):
            info = window_info(hwnd)
            if info is not None:
                windows.append(info)
            return True

        user32.EnumWindows(WNDENUMPROC(callback), 0)
        return sizeable(windows)

    def position(self) -> ScreenPoint:
        return cursor_position()

    def apply(self, command: MouseCommand) -> None:
        self.move_pointer(command.position)
        if command.left_down != self.left_down:
            send_mouse(MOUSEEVENTF_LEFTDOWN if command.left_down else MOUSEEVENTF_LEFTUP)
            self.left_down = command.left_down
        if command.right_down != self.right_down:
            send_mouse(MOUSEEVENTF_RIGHTDOWN if command.right_down else MOUSEEVENTF_RIGHTUP)
            self.right_down = command.right_down
        if command.scroll_ticks:
            send_mouse(MOUSEEVENTF_WHEEL, data=command.scroll_ticks * WHEEL_DELTA)

    def move_pointer(self, point: ScreenPoint) -> None:
        self.last_commanded_point = point
        set_cursor(point)

    def release_all(self) -> None:
        if self.left_down:
            send_mouse(MOUSEEVENTF_LEFTUP)
            self.left_down = False
        if self.right_down:
            send_mouse(MOUSEEVENTF_RIGHTUP)
            self.right_down = False
        with self.held_keys_lock:
            held = list(self.held_keys)
        self.release_keys(held)

    def type_text(self, text: str) -> None:
        try:
            self.keys.type(text)
        except KeyboardController.InvalidCharacterException as error:
            index, character = error.args
            raise ValueError(
                f"cannot type {character!r} at position {index}; the {index} characters before it were typed"
            ) from error

    def press_keys(self, keys: Sequence[str]) -> None:
        with self.pressed(keys):
            pass

    @contextmanager
    def pressed(self, keys: Sequence[str]) -> Iterator[None]:
        pressed = []
        try:
            for key in resolve_keys(keys):
                self.keys.press(key)
                with self.held_keys_lock:
                    self.held_keys.append(key)
                pressed.append(key)
            yield
        finally:
            self.release_keys(pressed)

    def release_keys(self, keys: list) -> None:
        for key in keys:
            self.release_key(key)

    def release_key(self, key) -> None:
        self.keys.release(key)
        with self.held_keys_lock:
            if key in self.held_keys:
                self.held_keys.remove(key)


class MssStream(ScreenStream):
    def __init__(self) -> None:
        enable_dpi_awareness()
        self.lock = threading.Lock()
        self.source = None
        self.display: Rect | None = None
        self.number = 0
        self.restart_notes: list[CaptureRestart] = []

    def start(self, display: Rect) -> None:
        with self.lock:
            if self.source is not None:
                raise RuntimeError("screen capture is already started")
            self.restart_notes = []
            self.source = mss.mss()
            self.display = display

    def latest(self) -> StreamFrame:
        with self.lock:
            if self.source is None or self.display is None:
                raise RuntimeError("screen capture is not started")
            try:
                return self.grab()
            except Exception as error:  # noqa: BLE001
                self.restart(error)
            try:
                return self.grab()
            except Exception as error:  # noqa: BLE001
                raise CaptureLost(f"screen capture lost: {type(error).__name__}: {error}") from error

    def grab(self) -> StreamFrame:
        shot = self.source.grab(
            {
                "left": self.display.x,
                "top": self.display.y,
                "width": self.display.w,
                "height": self.display.h,
            }
        )
        pixels = np.asarray(shot, dtype=np.uint8)
        self.number += 1
        return StreamFrame(pixels, time.monotonic(), self.number, self.display)

    def restart(self, error: BaseException) -> None:
        began = time.monotonic()
        try:
            self.source.close()
        except Exception:  # noqa: BLE001
            pass
        self.source = mss.mss()
        note = CaptureRestart(
            f"{type(error).__name__}: {error}", time.monotonic() - began, False
        )
        self.restart_notes.append(note)
        log.warning("%s", note.shown())

    def restarts(self) -> tuple[CaptureRestart, ...]:
        with self.lock:
            return tuple(self.restart_notes)

    def stop(self) -> None:
        with self.lock:
            if self.source is not None:
                self.source.close()
                self.source = None
                self.display = None


class WinFrameSource(PixelFrameSource):
    def __init__(self, quality: int = JPEG_QUALITY) -> None:
        super().__init__(MssStream(), quality)


class WinUserMouse:
    def __init__(self, on_user_mouse) -> None:
        self.on_user_mouse = on_user_mouse
        self.ready = threading.Event()
        self.lock = threading.Lock()
        self.thread_id: int | None = None
        self.hook = None
        self.stopped = False
        self.callback = HOOKPROC(self.seen)
        self.thread = threading.Thread(target=self.run, name="user-mouse", daemon=True)

    def start(self) -> None:
        self.thread.start()
        if not self.ready.wait(5.0):
            raise RuntimeError("the mouse watch did not start within 5 s")

    def run(self) -> None:
        self.thread_id = kernel32.GetCurrentThreadId()
        self.hook = user32.SetWindowsHookExW(WH_MOUSE_LL, self.callback, None, 0)
        self.ready.set()
        if not self.hook:
            return
        message = wintypes.MSG()
        while user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
            user32.TranslateMessage(ctypes.byref(message))
            user32.DispatchMessageW(ctypes.byref(message))

    def seen(self, code: int, wparam: int, lparam: int) -> int:
        if code >= 0 and not self.stopped:
            info = ctypes.cast(lparam, ctypes.POINTER(MSLLHOOKSTRUCT)).contents
            if not info.flags & LLMHF_INJECTED:
                self.on_user_mouse(time.monotonic())
        return user32.CallNextHookEx(None, code, wparam, lparam)

    def stop(self) -> None:
        with self.lock:
            if self.stopped:
                return
            self.stopped = True
            hook, thread_id = self.hook, self.thread_id
            self.hook = None
        if hook:
            user32.UnhookWindowsHookEx(hook)
        if thread_id:
            user32.PostThreadMessageW(thread_id, WM_QUIT, 0, 0)
        if self.thread.is_alive():
            self.thread.join(5.0)
            if self.thread.is_alive():
                raise RuntimeError("the mouse watch did not stop within 5 s")
