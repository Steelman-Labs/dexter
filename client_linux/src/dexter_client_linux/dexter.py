"""Run Dexter-1 against the real Wayland/KDE desktop using the dshcu stack."""
from __future__ import annotations

import gzip
import os
import threading
import time

from vla_client.screen import PixelFrameSource, encode_jpeg, encode_pixels
from vla_client.session import EndRule, FixedEndpoint, ThinSession
from vla_protocol import Platform, Rect

from .capture import CaptureTarget, PortalStream, ScreenshotStream
from .desktop import DshcuDesktop
from .keyboard import Keyboard
from .eis import EI_DEVICE_CAP_BUTTON, EI_DEVICE_CAP_POINTER_ABSOLUTE, EI_DEVICE_CAP_SCROLL, EisInput
from .input import UinputInput
from .consent import Watcher
from .kwin import KwinBridge
from .portal import DEVICE_POINTER, Portal
from .store import Store
from .x11 import X11Stream

SERVER_URL = "ws://127.0.0.1:8765/ws"
PACKAGE_VERSION = "0.1.0"


def _tracer():
    """Progress logger for a long open(): on with DSHCU_TRACE=1, silent otherwise."""
    if os.environ.get("DSHCU_TRACE") != "1":
        return lambda message: None

    def log(message: str) -> None:
        print(f"[dshcu {time.time():.0f}] {message}", flush=True)

    return log


class Stack:
    """Everything one computer-use session needs: capture, input, windows, model link."""

    def __init__(self, url: str = SERVER_URL, max_fps: float = 30.0,
                 bridge: KwinBridge | None = None, input_device=None,
                 keyboard=None) -> None:
        self.url = url
        self.max_fps = max_fps
        # A long-lived harness (the MCP server) owns one bridge and one pointer for the
        # whole process: the D-Bus name and the uinput device cannot be shared by two.
        self._shared_bridge = bridge
        self._shared_input = input_device
        self._shared_keyboard = keyboard
        self.portal: Portal | None = None
        self.bridge: KwinBridge | None = None
        self.stream: PortalStream | None = None
        self.eis: EisInput | None = None
        self.desktop: DshcuDesktop | None = None
        self.session: ThinSession | None = None
        self.display: Rect | None = None
        self.input_session: str | None = None
        self.store = Store()
        self.timings: dict[str, float] = {}

    def open(self, window_title: str | None = None, window_rect: Rect | None = None) -> None:
        t0 = time.time()
        trace = _tracer()
        trace("open: portal")
        self.portal = Portal()
        self.portal.register_identity("io.dsh.ComputerUse")
        trace("open: bridge")
        if self._shared_bridge is not None:
            self.bridge = self._shared_bridge
        else:
            self.bridge = KwinBridge()
            self.bridge.load()
            if not self.bridge.wait_ready(10.0):
                raise RuntimeError("the KWin bridge did not come up")
        self.timings["bridge"] = time.time() - t0
        self.consent = (Watcher(self.bridge).start()
                        if os.environ.get("DSHCU_CONSENT") == "auto" else None)

        if window_title:
            uuid = self._find_window(window_title)
            if window_rect is not None:
                self.bridge.geometry(uuid, window_rect.x, window_rect.y,
                                     window_rect.w, window_rect.h)
            self.bridge.activate(uuid)
        self.timings["window"] = time.time() - t0
        trace(f"open: window done ({self.timings['window']:.2f}s)")

        trace("open: capture")
        backend = os.environ.get("DSHCU_CAPTURE", "auto")
        frame = window_rect
        if frame is None and window_title:
            frame = self._window_frame(window_title)
        if backend == "auto":
            # Wayland is the target: a native client has no X11 window at all.  The
            # screenshot portal needs no permission and sees every client, the X11 path is
            # kept for Xwayland clients because it is 20x faster and pixel exact.
            backend = "x11" if X11Stream.available(window_title or "") else "screenshot"
        trace(f"open: capture backend {backend}")
        if backend == "portal":
            # KWin's own stream: whole desktop or one output, but every session may
            # raise a consent dialog, so it is not the default on a workstation.
            self.stream = PortalStream(CaptureTarget(multiple=False), max_fps=self.max_fps)
            self.stream.start(Rect(x=0, y=0, w=5360, h=1762))
        elif backend == "portal-window":
            if frame is None:
                raise ValueError("portal window capture needs a window title")
            self.stream = PortalStream(CaptureTarget(multiple=False),
                                       max_fps=self.max_fps, crop=frame)
            self.stream.start(frame)
        elif backend == "screenshot":
            # ~1 frame/s, but silent: no consent dialog and no X11 window needed.
            if frame is None:
                raise ValueError("screenshot capture needs a window title or rect")
            self.stream = ScreenshotStream(frame, interval_s=0.8,
                                           cursor=self._cursor_provider)
            self.stream.start(frame)
        else:
            # XGetImage of the target window: no consent, ~40 ms, exact pixels.
            if not window_title:
                raise ValueError("X11 capture needs a window title")
            self.stream = X11Stream(window_title, fps=self.max_fps,
                                    cursor=self._cursor_provider)
            self.stream.start(window_rect or Rect(x=0, y=0, w=0, h=0))
        trace("open: capture started, waiting for the first frame")
        self.stream.slot.wait_for_first(30.0)
        self.display = self.stream.slot.display
        self.timings["capture"] = time.time() - t0
        trace(f"open: capture ready {self.display} ({self.timings['capture']:.2f}s)")

        self.eis = None
        if self._shared_input is not None:
            input_device = self._shared_input
        elif os.environ.get("DSHCU_INPUT", "uinput") == "portal":
            token = self.store.get("input:pointer")
            self.input_session = self.portal.open_remote_desktop(
                DEVICE_POINTER, clipboard=False, persist=True,
                restore_token=token, timeout_s=180.0)
            fd = self.portal.connect_to_eis(self.input_session)
            self.eis = EisInput(
                fd,
                bind_caps=(EI_DEVICE_CAP_POINTER_ABSOLUTE
                           | EI_DEVICE_CAP_BUTTON | EI_DEVICE_CAP_SCROLL),
            )
            if not self.eis.wait_ready(15.0):
                raise RuntimeError("EIS did not hand us a seat")
            input_device = self.eis
        else:
            # The absolute range must span the whole logical desktop, not the window:
            # a device created for 1512x1010 maps 0..1512 across 5360 px of screen.
            virtual = self.bridge.outputs().get("virtual") or {}
            desk_w = int(virtual.get("w") or self.display.w)
            desk_h = int(virtual.get("h") or self.display.h)
            input_device = UinputInput(self.bridge, desk_w, desk_h)
        # The model looks at one window, exactly like the reference client: a whole
        # 5360x1762 desktop puts a 60 px button below its usable resolution.
        # With X11 capture the streamed rect *is* the window and must win: KWin's
        # frameGeometry includes shadows and the X11 client area does not.
        self.view = self.display if backend == "x11" else (window_rect or self.display)
        # Typing always goes through uinput plus the Wayland clipboard: the model itself
        # is mouse-only, but a harness needs text entry (search boxes, forms, editors).
        self.keyboard = self._shared_keyboard or Keyboard()
        self.desktop = DshcuDesktop(input_device, self.bridge, display=self.view,
                                    keyboard=self.keyboard)
        trace("open: input ready")
        self.timings["input"] = time.time() - t0

        self.session = ThinSession(
            FixedEndpoint(self.url, None),
            self.desktop,
            PixelFrameSource(self.stream),
            Platform.LINUX,
            PACKAGE_VERSION,
        )
        self.session.open()
        deadline = time.monotonic() + 60.0
        while self.session.state().phase.value not in ("ready", "failed", "closed"):
            if time.monotonic() > deadline:
                raise RuntimeError(f"the model session did not open: {self.session.state()}")
            time.sleep(0.05)
        self.timings["model"] = time.time() - t0

    def play(self, instruction: str, timeout_s: float = 30.0,
             end_rule: EndRule = EndRule.STATUS, stopped: threading.Event | None = None):
        assert self.session is not None
        return self.session.play_pointer(instruction, None, timeout_s,
                                         stopped or threading.Event(), end_rule)

    def snapshot(self, path: str) -> None:
        assert self.session is not None
        with open(path, "wb") as handle:
            handle.write(self.session.frame(None))

    def close(self) -> None:
        if self.session is not None:
            try:
                self.session.close()
            except Exception:
                pass
        if self.stream is not None:
            try:
                self.stream.stop()
            except Exception:
                pass
        if self.keyboard is not None and self._shared_keyboard is None:
            try:
                self.keyboard.close()
            except Exception:
                pass
        if self.desktop is not None and self._shared_input is None:
            self.desktop.close()
        elif self.eis is not None:
            self.eis.close()
        if self.bridge is not None and self._shared_bridge is None:
            self.bridge.close()

    def _cursor_provider(self):
        """Screen point of the pointer, for painting it into X11 frames."""
        if self.bridge is None:
            return None
        try:
            cursor = self.bridge.call("list", timeout_s=1.0).get("cursor") or {}
            return (int(cursor.get("x", 0)), int(cursor.get("y", 0)))
        except Exception:
            return None

    def _find_window(self, title: str) -> str:
        assert self.bridge is not None
        for window in self.bridge.windows().get("windows", []):
            if title.lower() in (window.get("title") or "").lower():
                return window["uuid"]
        raise RuntimeError(f"no window titled {title!r}")

    def _window_frame(self, title: str) -> Rect | None:
        """KWin's frameGeometry for the first window whose title matches."""
        assert self.bridge is not None
        for window in self.bridge.windows().get("windows", []):
            if title.lower() in (window.get("title") or "").lower():
                return Rect(x=window["x"], y=window["y"], w=window["w"], h=window["h"])
        return None
