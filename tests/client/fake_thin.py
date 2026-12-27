import io
import threading

from PIL import Image

from vla_client.screen import CaptureRestart, MouseButton, MouseCommand, ScreenPoint
from vla_client.session import (
    EndRule,
    Phase,
    PointerEnd,
    PointerHow,
    Press,
    Refused,
    SessionState,
    ThinSession,
    WheelTurn,
)
from vla_protocol import Rect


def jpeg_of(width: int, height: int) -> bytes:
    buffer = io.BytesIO()
    Image.new("RGB", (width, height), "white").save(buffer, format="JPEG")
    return buffer.getvalue()


class FakeThin:
    require_live = ThinSession.require_live

    def __init__(self, desktop, order: list[str]) -> None:
        self.desktop = desktop
        self.order = order
        self.current = SessionState(Phase.OPENING, "waiting for a worker")
        self.calls: list[str] = []
        self.close_count = 0
        self.open_error: Exception | None = None
        self.failure: Exception | None = None
        self.close_error: Exception | None = None
        self.lock = threading.Lock()
        self.play_started = threading.Event()
        self.block_play = False
        self.end_rules: list[EndRule | None] = []
        self.traces: list = []
        self.ends_with = PointerHow.RELEASED
        self.end_presses = (Press(ScreenPoint(40, 50), MouseButton.LEFT),)
        self.end_scrolls: tuple[WheelTurn, ...] = ()
        self.tries_rules: list[tuple[float | None, int, int]] = []
        self.pointer_error: Exception | None = None
        self.stop_error: Exception | None = None
        self.frame_views: list[Rect] = []
        self.restarts: list[CaptureRestart] = []
        self.keepalives = 0
        self.close_gate: threading.Event | None = None
        self.close_started = threading.Event()

    def set_state(self, state: SessionState) -> None:
        with self.lock:
            self.current = state

    def ready(self) -> None:
        self.set_state(SessionState(Phase.READY, model="default-model"))

    def open_failure(self) -> Exception | None:
        return self.failure

    def open(self) -> None:
        self.order.append("thin_open")
        if self.open_error is not None:
            raise self.open_error
        self.calls.append("open")

    def close(self) -> None:
        self.close_started.set()
        if self.close_gate is not None:
            self.close_gate.wait(5)
        self.order.append("thin_close")
        self.close_count += 1
        with self.lock:
            if self.current.phase not in (Phase.FAILED, Phase.CLOSED):
                self.current = SessionState(Phase.CLOSED)
        if self.close_error is not None:
            raise self.close_error

    def state(self) -> SessionState:
        with self.lock:
            return self.current

    def play_pointer(
        self,
        instruction,
        view,
        timeout_s,
        stopped,
        end_rule=None,
        idle_s=None,
        timeout_retries=0,
        idle_replays=0,
        trace=None,
    ) -> PointerEnd:
        self.traces.append(trace)
        self.end_rules.append(end_rule)
        self.tries_rules.append((idle_s, timeout_retries, idle_replays))
        if self.state().phase is not Phase.READY:
            raise Refused("not ready")
        self.calls.append(f"pointer:{instruction}:{view}:{timeout_s:g}")
        if self.pointer_error is not None:
            raise self.pointer_error
        self.play_started.set()
        if self.block_play:
            for _ in range(500):
                if stopped.wait(0.01):
                    break
                if self.state().phase in (Phase.FAILED, Phase.CLOSED):
                    raise RuntimeError(f"the session was lost: {self.state().detail}")
            if not stopped.is_set():
                raise RuntimeError("the test never stopped the pointer")
            if self.stop_error is not None:
                raise self.stop_error
            return PointerEnd(PointerHow.STOPPED, 0.1, (), (), 1)
        return PointerEnd(self.ends_with, 0.5, self.end_presses, self.end_scrolls, 1)

    def send_keys(self, keys, stopped) -> None:
        self.calls.append(f"keys:{'+'.join(keys)}")
        self.desktop.press_keys(keys, stopped)

    def type_text(self, text, stopped) -> None:
        self.calls.append(f"type:{text}")
        self.desktop.type_text(text, stopped)

    def scroll(self, x, y, notches, stopped) -> None:
        self.calls.append(f"scroll:{notches} at ({x}, {y})")
        if not stopped.is_set():
            self.desktop.apply(MouseCommand(ScreenPoint(round(x), round(y)), False, False, notches))

    def frame(self, view: Rect) -> bytes:
        self.frame_views.append(view)
        return jpeg_of(view.w, view.h)

    def keepalive(self) -> None:
        self.keepalives += 1

    def capture_restarts(self) -> tuple[CaptureRestart, ...]:
        with self.lock:
            return tuple(self.restarts)


class FakeThinFactory:
    def __init__(self, order: list[str]) -> None:
        self.order = order
        self.made: list[FakeThin] = []
        self.calls: list[tuple] = []
        self.configure = None

    def __call__(self, adapter, address, desktop, frames, api, link_loss) -> FakeThin:
        self.calls.append((adapter, address, desktop, frames, api, link_loss))
        thin = FakeThin(desktop, self.order)
        if self.configure is not None:
            self.configure(thin)
        self.made.append(thin)
        return thin
