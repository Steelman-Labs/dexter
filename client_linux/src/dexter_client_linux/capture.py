"""PipeWire Screencast capture for the dshcu stack.

The portal gives us a PipeWire node plus an fd; GStreamer consumes it.  Frames are pulled
out of a pad probe because the GstApp typelib is not installed on the target boxes, and the
probe runs on the streaming thread, so it only ever copies the newest frame into a slot.
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass

import numpy as np
from vla_client.screen import (
    CaptureLost,
    FrameSlot,
    ScreenStream,
    StreamFrame,
)
from vla_protocol import Rect

from .portal import SOURCE_MONITOR, Portal
from .store import Store
from .x11 import draw_cursor

APP_ID = "io.dsh.ComputerUse"


@dataclass(frozen=True)
class CaptureTarget:
    """What the portal streams: one output by index, or the whole desktop."""

    monitor: int | None = None
    multiple: bool = False

    def token_key(self) -> str:
        # keep the key stable across target changes: one consent per app is enough
        del self
        return "capture:monitor:multiple"


class PortalStream(ScreenStream):
    """A ScreenStream fed by a portal ScreenCast session."""

    def __init__(
        self,
        target: CaptureTarget | None = None,
        cursor_mode: int = 2,
        max_fps: float = 30.0,
        portal: Portal | None = None,
        store: Store | None = None,
        crop: Rect | None = None,
    ) -> None:
        self.target = target or CaptureTarget()
        self.cursor_mode = cursor_mode
        # absolute screen rect to cut out of every frame; None keeps the whole stream
        self.crop = crop
        self.min_interval = 1.0 / max_fps if max_fps > 0 else 0.0
        self.portal = portal or Portal()
        self.store = store or Store()
        self.slot: FrameSlot | None = None
        self.display: Rect | None = None
        self._full: Rect | None = None
        self._session = None
        self._gst = None
        self._loop = None
        self._lock = threading.Lock()
        self._restarts: tuple = ()
        self._frames = 0
        self._copied = 0
        self._last_copy = 0.0
        self._running = False
        self._pull = None
        self._probe_cb = None
        self._bus_cb = None
        self._pad = None
        self._sink = None

    # -- ScreenStream ---------------------------------------------------
    def start(self, display: Rect) -> None:
        """`display` is the compositor rect the caller expects to read from the stream.

        The portal decides the real stream size, so the display is replaced by what the
        portal reports once the session is up.
        """
        if self._gst is not None and self.slot is not None:
            # already streaming: the model session asks for a display a second time
            return
        self.display = display
        self.slot = FrameSlot(display)
        # GStreamer is initialised and driven from the calling thread: doing it from a
        # worker thread segfaults the interpreter on teardown (Gst is not thread-safe
        # against the GI main context for a first init).
        try:
            self._open()
        except BaseException as error:
            self.slot.fail(error)
            raise

    def latest(self) -> StreamFrame:
        if self.slot is None:
            raise RuntimeError("capture is not started")
        return self.slot.get()

    def stop(self) -> None:
        self._running = False
        pull = self._pull
        self._pull = None
        gst = self._gst
        self._gst = None
        if gst is not None:
            gst.set_state(_gst_state_null())
        if pull is not None and pull.is_alive():
            pull.join(2.0)
        session = self._session
        self._session = None
        if session is not None and session.session:
            self.portal.close_session(session.session)

    def restarts(self):
        return self._restarts

    @property
    def stats(self) -> dict[str, float | int]:
        return {"frames": self._frames, "copied": self._copied}

    # -- internals ------------------------------------------------------

    def _open(self) -> None:
        import gi

        gi.require_version("Gst", "1.0")
        gi.require_version("GstApp", "1.0")
        from gi.repository import Gst  # noqa: F401
        from gi.repository import GstApp  # noqa: F401  (registers the appsink overrides)

        Gst.init(None)
        self.portal.register_identity(APP_ID)
        token = self.store.get(self.target.token_key())
        session = self.portal.open_screencast(
            SOURCE_MONITOR,
            multiple=self.target.multiple,
            cursor_mode=self.cursor_mode,
            restore_token=token,
        )
        self._session = session
        if session.restore_token:
            self.store.set(self.target.token_key(), session.restore_token)
        streams = session.streams
        if not streams:
            raise CaptureLost("the portal returned no stream")
        stream = streams[min(self.target.monitor or 0, len(streams) - 1)]
        width, height = stream.size or (0, 0)
        if not width or not height:
            width, height = (self.display.w, self.display.h) if self.display else (0, 0)
        display_rect = self._stream_rect(stream, width, height)
        assert self.slot is not None
        self.slot.display = display_rect
        self._full = display_rect
        self.display = display_rect
        pipeline = (
            f"pipewiresrc fd={session.pw_fd} path={stream.node_id} always-copy=false ! "
            f"video/x-raw,format=BGRx,width={width},height={height} ! "
            "appsink name=sink sync=false max-buffers=2 drop=true emit-signals=false"
        )
        gst = Gst.parse_launch(pipeline)
        sink = gst.get_by_name("sink")
        self._sink = sink
        bus = gst.get_bus()
        self._bus_cb = self._on_message
        bus.add_signal_watch()
        bus.connect("message", self._bus_cb)
        gst.set_state(Gst.State.PLAYING)
        self._gst = gst
        # Frames are pulled from a Python thread instead of a pad probe: a probe runs on
        # the streaming thread and PyGObject callbacks from there crash the interpreter.
        self._running = True
        self._pull = threading.Thread(target=self._pull_loop, name="dshcu-pull", daemon=True)
        self._pull.start()

    def _stream_rect(self, stream, width: int, height: int) -> Rect:
        position = getattr(stream, "position", None)
        if position:
            return Rect(x=position[0], y=position[1], w=width, h=height)
        return Rect(x=0, y=0, w=width, h=height)

    def _pull_loop(self) -> None:
        while self._running and self._sink is not None:
            try:
                sample = self._sink.try_pull_sample(50_000_000)
            except Exception as error:  # the pipeline went away
                if self.slot is not None:
                    self.slot.fail(CaptureLost(str(error)))
                return
            if sample is not None:
                self._on_sample(sample)

    def _on_sample(self, sample) -> None:
        slot = self.slot
        if slot is None:
            return
        buf = sample.get_buffer()
        if buf is None:
            return
        self._frames += 1
        now = time.monotonic()
        if self.min_interval and now - self._last_copy < self.min_interval:
            return
        self._last_copy = now
        size = buf.get_size()
        data = buf.extract_dup(0, size)
        if not data:
            return
        display = slot.display
        expected = display.w * display.h * 4
        if size != expected:
            # the stream resized under us; keep going but stop lying about the size
            frames = size // 4
            width = display.w
            height = frames // width if width else 0
            if not height:
                return
            slot.display = Rect(x=display.x, y=display.y, w=width, h=height)
            display = slot.display
        pixels = np.frombuffer(data, dtype=np.uint8).reshape(display.h, display.w, 4)
        self._copied += 1
        crop = self.crop
        if crop is None:
            slot.put(np.ascontiguousarray(pixels), time.time())
            return
        # A window view is the whole-desktop stream cut down to the window's frame rect:
        # per-window portal streams need a fresh consent and bind their token to the title.
        x = max(0, crop.x - display.x)
        y = max(0, crop.y - display.y)
        w = min(crop.w, display.w - x)
        h = min(crop.h, display.h - y)
        if w <= 0 or h <= 0:
            return
        slot.display = Rect(x=display.x + x, y=display.y + y, w=w, h=h)
        slot.put(np.ascontiguousarray(pixels[y:y + h, x:x + w]), time.time())

    def _on_message(self, _bus, message) -> None:
        from gi.repository import Gst

        kind = message.type
        if kind == Gst.MessageType.ERROR:
            error, debug = message.parse_error()
            if self.slot is not None:
                self.slot.fail(CaptureLost(f"{error.message} ({debug})"))
        elif kind == Gst.MessageType.EOS and self.slot is not None:
            self.slot.fail(CaptureLost("the screen stream ended"))


class ScreenshotStream(ScreenStream):
    """Wayland-safe slow path: poll the Screenshot portal and cut the window out of it.

    A ScreenCast session gives 30 fps but needs a consent dialog that KDE ties to the
    application id; the Screenshot portal answers silently in about 0.9 s and works for
    every client, including native Wayland windows.  One frame per second is slow, but it
    is the only capture path that needs no permission and no X11 window.
    """

    def __init__(self, crop: Rect, interval_s: float = 0.8, portal: Portal | None = None,
                 cursor=None) -> None:
        self.crop = crop
        self.interval_s = max(interval_s, 0.2)
        self.portal = portal or Portal()
        self.cursor = cursor
        self.slot: FrameSlot | None = None
        self.display: Rect | None = None
        self._thread = None
        self._running = False
        self._frames = 0
        self._last: tuple[float, float] = (0.0, 0.0)

    # -- ScreenStream ---------------------------------------------------
    def start(self, display: Rect) -> None:
        if self._thread is not None and self._running:
            return
        self.display = self.crop
        self.slot = FrameSlot(self.crop)
        self._running = True
        self._thread = threading.Thread(target=self._loop, name="dshcu-shot", daemon=True)
        self._thread.start()

    def latest(self) -> StreamFrame:
        if self.slot is None:
            raise RuntimeError("capture is not started")
        return self.slot.get()

    def stop(self) -> None:
        self._running = False
        thread = self._thread
        self._thread = None
        if thread is not None and thread.is_alive():
            thread.join(3.0)

    def restarts(self):
        return ()

    @property
    def stats(self) -> dict[str, float | int]:
        return {"frames": self._frames, "shot_ms": round(self._last[0] * 1000, 1),
                "decode_ms": round(self._last[1] * 1000, 1)}

    # -- internals ------------------------------------------------------
    def _loop(self) -> None:
        from io import BytesIO

        from PIL import Image

        while self._running and self.slot is not None:
            started = time.monotonic()
            try:
                png = self.portal.screenshot(timeout_s=15.0)
                grabbed = time.monotonic()
                image = Image.open(BytesIO(png))
                if image.mode != "RGB":
                    image = image.convert("RGB")
                crop = self.crop
                box = (crop.x, crop.y, crop.x + crop.w, crop.y + crop.h)
                image = image.crop(box)
                rgb = np.asarray(image)
                decoded = time.monotonic()
                pixels = np.empty((rgb.shape[0], rgb.shape[1], 4), dtype=np.uint8)
                pixels[:, :, :3] = rgb[:, :, ::-1]
                pixels[:, :, 3] = 255
                where = self.cursor() if self.cursor is not None else None
                if where:
                    draw_cursor(pixels, where[0] - crop.x, where[1] - crop.y)
                self._frames += 1
                self._last = (grabbed - started, decoded - grabbed)
                self.slot.put(pixels, decoded)
            except Exception as error:  # a failed still is not a lost stream: try again
                if not self._running:
                    return
                self._last = (0.0, 0.0)
                if self.slot is not None and self.slot.frame is None:
                    self.slot.fail(CaptureLost(f"screenshot failed: {error}"))
                    return
                time.sleep(0.3)
            left = self.interval_s - (time.monotonic() - started)
            if left > 0:
                time.sleep(left)


def _gst_state_null():
    from gi.repository import Gst

    return Gst.State.NULL
