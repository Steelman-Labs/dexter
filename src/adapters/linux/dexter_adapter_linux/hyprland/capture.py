import io
import threading
import time

import numpy as np
from PIL import Image

from dexter_adapter_linux.hyprland import config
from dexter_adapter_linux.hyprland.ipc import run_tool
from vla_client.config import STREAM_FPS
from vla_client.screen import FrameSlot, FrameSource, PixelFrameSource, ScreenStream, StreamFrame
from vla_protocol import Rect


class GeometryChanged(RuntimeError):
    pass


def grim_args(display: Rect) -> list[str]:
    return ["grim", "-s", "1", "-t", "ppm", "-g", f"{display.x},{display.y} {display.w}x{display.h}", "-"]


def decode(ppm: bytes, display: Rect) -> np.ndarray:
    with Image.open(io.BytesIO(ppm)) as image:
        if image.size != (display.w, display.h):
            raise GeometryChanged("the display geometry changed. Open the session again.")
        return np.frombuffer(image.tobytes("raw", "BGRX"), np.uint8).reshape(display.h, display.w, 4)


class GrimStream(ScreenStream):
    """Captures on its own thread, so grim and decoding stay off the model's control loop."""

    def __init__(self) -> None:
        self.stopped = threading.Event()
        self.thread: threading.Thread | None = None
        self.slot: FrameSlot | None = None

    def start(self, display: Rect) -> None:
        if self.thread is not None:
            raise RuntimeError("the screen stream is already started")
        self.slot = FrameSlot(display)
        self.thread = threading.Thread(target=self.capture, args=(self.slot,), name="grim", daemon=True)
        self.thread.start()
        self.slot.wait_for_first(config.FIRST_FRAME_WAIT_S)

    def capture(self, slot: FrameSlot) -> None:
        args = grim_args(slot.display)
        failing_since: float | None = None
        while not self.stopped.is_set():
            start = time.monotonic()
            try:
                pixels = decode(run_tool(args), slot.display)
            except Exception as error:  # noqa: BLE001
                if self.stopped.is_set():
                    return
                now = time.monotonic()
                failing_since = now if failing_since is None else failing_since
                # A first capture that fails has a cause to report, such as a compositor without screencopy.
                hopeless = slot.frame is None or isinstance(error, GeometryChanged)
                if hopeless or now - failing_since >= config.CAPTURE_RETRY_FOR_S:
                    slot.fail(error)
                    return
                self.stopped.wait(config.CAPTURE_RETRY_GAP_S)
                continue
            if self.stopped.is_set():
                return
            failing_since = None
            slot.put(pixels, time.monotonic())
            self.stopped.wait(max(0.0, start + 1 / STREAM_FPS - time.monotonic()))

    def latest(self) -> StreamFrame:
        if self.slot is None:
            raise RuntimeError("the screen stream is not started")
        return self.slot.get()

    def stop(self) -> None:
        self.stopped.set()
        thread = self.thread
        if thread is None:
            return
        thread.join(config.STOP_JOIN_S)
        if thread.is_alive():
            raise RuntimeError(f"the grim capture did not stop within {config.STOP_JOIN_S:g} s")


def grim_frame_source() -> FrameSource:
    return PixelFrameSource(GrimStream())
