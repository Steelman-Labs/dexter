import importlib.metadata
import logging
import threading
import time
from collections.abc import Callable, Sequence
from contextlib import ExitStack
from dataclasses import dataclass
from pathlib import Path

import httpx

from dexter_client.actions import (
    Action,
    Change,
    Click,
    Controls,
    Drag,
    Key,
    Move,
    Pointer,
    Scroll,
    Type,
)
from dexter_client.adapter import Adapter, MouseWatch, PageAdapter
from dexter_client.address import ServerAddress
from dexter_client.config import (
    DEFAULT_POINTER_TIMEOUT_S,
    DEFAULT_READY_WITHIN_S,
    DEFAULT_TAKEOVER_S,
    DISTRIBUTION,
    HAND_STOPPED_GAP_S,
    READY_POLL_S,
    STOP_WITHIN_S,
)
from dexter_client.errors import (
    Cancelled,
    KeyRefused,
    NotReady,
    PermissionMissing,
    SessionEnded,
    TakeoverLost,
    UserTookControl,
    key_refused,
)
from dexter_client.events import BatchResult, BatchStatus, Report
from dexter_client.frame import Frame, ImageLimits, make_frame
from dexter_client.mouse import ButtonName
from dexter_client.permissions import Permission, ensure_permissions
from dexter_client.player import Batch, Player
from vla_client.config import KEY_REFUSED_STATUSES
from vla_client.screen import FrameSource, InputSurface, ScreenPoint, WindowInfo
from vla_client.session import (
    ENDED_PHASES,
    EndRule,
    HostedApi,
    LinkLoss,
    NoServer,
    Phase,
    PointerEnd,
    Refused,
    Session,
    SessionState,
    ThinSession,
    View,
    read_detail,
    visible_part,
)
from vla_client.session import KeyRefused as ServerKeyRefused
from vla_protocol import Rect

log = logging.getLogger(__name__)

TOOK_CONTROL_TEXT = "the user took control of the mouse"
INPUT_RUNNING_TEXT = "input is still running, so the screen lock stays held"


class KeyWatchingApi(HostedApi):

    def __init__(self, base_url: str, key: str, on_refused: Callable[[KeyRefused], None]) -> None:
        super().__init__(base_url, key)
        self.on_refused = on_refused

    def request(self, method: str, path: str, **kwargs) -> httpx.Response:
        response = super().request(method, path, **kwargs)
        if response.status_code in KEY_REFUSED_STATUSES:
            self.on_refused(KeyRefused(read_detail(response), response.status_code))
        return response


def package_version() -> str:
    return importlib.metadata.version(DISTRIBUTION)


def make_thin_session(
    adapter: Adapter,
    address: ServerAddress | None,
    surface: InputSurface,
    frames: FrameSource,
    api: HostedApi | None,
    link_loss: LinkLoss,
) -> Session:
    endpoint = NoServer() if address is None else address.endpoint(api)
    return ThinSession(endpoint, surface, frames, adapter.name, package_version(), link_loss)


@dataclass(frozen=True)
class CloseResult:
    state: SessionState
    reason: Exception | None
    pointers_played: int


class Resources:

    def __init__(self) -> None:
        self.steps: list[tuple[str, Callable[[], None]]] = []
        self.guard = threading.Lock()

    def add(self, name: str, step: Callable[[], None]) -> None:
        with self.guard:
            self.steps.append((name, step))

    def pop(self) -> tuple[str, Callable[[], None]] | None:
        with self.guard:
            return self.steps.pop() if self.steps else None

    def release(self) -> list[Exception]:
        errors: list[Exception] = []
        while (popped := self.pop()) is not None:
            name, step = popped
            try:
                step()
            except Exception as error:
                log.exception("releasing %s failed", name)
                errors.append(error)
        return errors


class DexterSession:

    def __init__(self, adapter: Adapter, takeover_s: float, trace_dir: Path | None = None) -> None:
        if takeover_s <= 0:
            raise ValueError("takeover_s must be above 0")
        self.adapter = adapter
        self.takeover_s = takeover_s
        self.trace_dir = trace_dir
        self.resources = Resources()
        self.guard = threading.Lock()
        self.mouse_lock = threading.Lock()
        self.lifecycle = threading.RLock()
        self.teardown_lock = threading.Lock()
        self.surface: InputSurface | None = None
        self.watch: MouseWatch | None = None
        self.thin: Session | None = None
        self.player: Player | None = None
        self.refusal: KeyRefused | None = None
        self.reason: Exception | None = None
        self.client_state: SessionState | None = None
        self.ending = False
        self.torn_down = False
        self.input_stopped = True
        self.cleanup_errors: list[Exception] = []
        self.result: CloseResult | None = None
        self.took_control = False
        self.streak_start: float | None = None
        self.last_user_mouse = 0.0

    def start(
        self, address: ServerAddress | None, prompt: Callable[[Permission], bool] | None, link_loss: LinkLoss,
        stopped: threading.Event | None = None,
    ) -> None:
        frames = self.open_surface(prompt, stopped)
        self.require_not_ending()
        hosted = address is not None and address.hosted
        api = KeyWatchingApi(address.url, address.key, self.note_refusal) if hosted else None
        self.thin = make_thin_session(self.adapter, address, self.surface, frames, api, link_loss)
        self.require_not_ending()
        self.thin.open()
        self.require_not_ending()
        self.player = Player(Controls(self.thin, self.surface), self.error_for, self.end_by, trace_dir=self.trace_dir)

    def open_surface(
        self, prompt: Callable[[Permission], bool] | None, stopped: threading.Event | None
    ) -> FrameSource:
        access = ExitStack()
        if isinstance(self.adapter, PageAdapter):
            page = access.enter_context(self.adapter.open_page(stopped))
            self.resources.add("page", access.close)
            self.bind_surface(page)
            return page.browser

        lock = self.adapter.screen_lock()
        lock.acquire()
        self.resources.add("screen lock", lambda: self.unlock(lock))
        permissions = access.enter_context(self.adapter.permissions())
        self.resources.add("permissions", access.close)
        ensure_permissions(permissions, prompt)
        self.bind_surface(self.adapter.desktop())
        self.watch = self.adapter.watch_mouse(self.user_mouse, self.watch_failed)
        self.require_not_ending()
        return self.adapter.capture()

    def bind_surface(self, surface: InputSurface) -> None:
        self.surface = surface
        self.resources.add("session access", self.close_thin)
        self.resources.add("mouse watch", self.stop_watch)
        self.resources.add("held input", surface.release_all)

    def require_not_ending(self) -> None:
        with self.guard:
            ending, reason = self.ending, self.reason
        if ending:
            raise reason if reason is not None else SessionEnded(self.state())

    def unlock(self, lock) -> None:
        if not self.input_stopped:
            raise RuntimeError(INPUT_RUNNING_TEXT)
        lock.release()

    def close_thin(self) -> None:
        if self.thin is not None:
            self.thin.close()

    def stop_watch(self) -> None:
        if self.watch is not None:
            self.watch.stop()

    def require_started(self) -> "DexterSession":
        if self.surface is None or self.thin is None or self.player is None:
            raise RuntimeError("the session is not open")
        return self

    def note_refusal(self, refusal: KeyRefused) -> None:
        self.refusal = refusal

    def error_for(self, state: SessionState) -> Exception:
        if self.refusal is not None:
            return self.refusal
        failure = None if self.thin is None else self.thin.open_failure()
        if isinstance(failure, ServerKeyRefused):
            return key_refused(failure)
        return SessionEnded(state)

    @property
    def error(self) -> Exception | None:
        with self.guard:
            return self.reason

    def ended_error(self) -> Exception | None:
        with self.guard:
            if self.reason is not None:
                return self.reason
        state = self.state()
        return self.error_for(state) if state.phase in ENDED_PHASES else None

    def live(self) -> bool:
        with self.guard:
            return not self.ending

    def require_live(self) -> None:
        error = self.ended_error()
        if error is not None:
            raise error
        if not self.live():
            raise SessionEnded(self.state())

    def state(self) -> SessionState:
        with self.guard:
            ended = self.client_state
        if ended is not None:
            return ended
        if self.thin is None:
            return SessionState(Phase.CLOSED)
        return self.thin.state()

    def user_mouse(self, at: float) -> None:
        player = self.player
        if player is None:
            return
        with self.mouse_lock:
            if self.took_control:
                return
            if not player.active():
                self.streak_start = None
                return
            if self.streak_start is None or at - self.last_user_mouse > HAND_STOPPED_GAP_S:
                self.streak_start = at
            self.last_user_mouse = at
            if at - self.streak_start < self.takeover_s:
                return
            self.took_control = True
        self.end_by(UserTookControl(SessionState(Phase.CLOSED, TOOK_CONTROL_TEXT)))

    def watch_failed(self, cause: Exception) -> None:
        self.end_by(TakeoverLost(cause))

    def end_by(self, error: Exception) -> None:
        with self.guard:
            if self.ending:
                return
            self.ending = True
            self.reason = error
            if isinstance(error, UserTookControl):
                self.client_state = error.state
            elif isinstance(error, (TakeoverLost, PermissionMissing)):
                self.client_state = SessionState(Phase.FAILED, str(error))
        player = self.player
        if player is not None:
            player.halt(error)
        threading.Thread(target=self.tear_down, name="dexter-teardown", daemon=True).start()

    def tear_down(self) -> None:
        with self.teardown_lock:
            if self.torn_down:
                return
            self.torn_down = True
            player = self.player
            self.input_stopped = True if player is None else player.shutdown(STOP_WITHIN_S)
            self.cleanup_errors = self.resources.release()

    def close(self) -> CloseResult:
        with self.lifecycle:
            with self.guard:
                first = not self.ending
                self.ending = True
            if first and self.player is not None:
                self.player.halt(SessionEnded(SessionState(Phase.CLOSED)))
            self.tear_down()
            with self.teardown_lock:
                errors, self.cleanup_errors = self.cleanup_errors, []
            if self.result is None:
                played = 0 if self.player is None else self.player.pointers_played()
                self.result = CloseResult(self.state(), self.error, played)
            if errors:
                raise ExceptionGroup("closing the session", errors)
            return self.result

    def __enter__(self) -> "DexterSession":
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.close()

    def displays(self) -> tuple[Rect, ...]:
        self.require_live()
        return self.require_started().surface.display_rects()

    def windows(self) -> tuple[WindowInfo, ...]:
        self.require_live()
        return self.require_started().surface.list_windows()

    def view_rect(self, view: View) -> Rect:
        if isinstance(view, Rect):
            return view
        windows = self.windows()
        for window in windows:
            if window.id == view:
                return visible_part(window.rect, self.displays()[0])
        listed = "; ".join(f"{window.id}: {window.label}" for window in windows)
        raise Refused(f"window {view} is not visible; visible windows: {listed}")

    def frame(self, view: View, *, limits: ImageLimits | None = None) -> Frame:
        self.require_live()
        rect = self.view_rect(view)
        return make_frame(self.require_started().thin.frame(rect), rect, limits, self.live)

    def submit(self, actions: Sequence[Action]) -> Batch:
        self.require_live()
        return self.require_started().player.submit(actions)

    def report(self, wait_s: float, *, until_idle: bool = False) -> Report:
        player = self.require_started().player
        player.wait_events(wait_s, until_idle=until_idle)
        return player.take_report(self.state())

    def stop(self) -> None:
        if not self.live():
            return
        self.require_started().player.cancel(STOP_WITHIN_S)

    def require_keys(self, keys: Sequence[str]) -> None:
        self.require_live()
        if self.surface is None:
            raise RuntimeError("the session has no input surface yet")
        self.surface.require_keys(keys)

    def pause(self, reason: str) -> None:
        self.require_started().player.pause(reason)

    def resume(self, reason: str) -> None:
        self.require_started().player.resume(reason)

    def keepalive(self) -> None:
        if self.live() and self.thin is not None:
            self.thin.keepalive()

    def run_single(self, action: Action) -> object:
        batch = self.submit([action])
        result = batch.wait()
        if result.status is BatchStatus.HELD:
            batch.edit(Change(), stop=True)
            raise result.held.error
        return single_value(result)

    def pointer(
        self,
        instruction: str,
        view: View,
        *,
        timeout_s: float = DEFAULT_POINTER_TIMEOUT_S,
        end: EndRule | None = None,
        idle_s: float | None = None,
        timeout_retries: int = 0,
        idle_replays: int = 0,
        needs_input: bool = True,
    ) -> PointerEnd:
        return self.run_single(
            Pointer(
                instruction,
                view,
                timeout_s,
                end,
                idle_s=idle_s,
                timeout_retries=timeout_retries,
                idle_replays=idle_replays,
                needs_input=needs_input,
            )
        )

    def move(self, to: ScreenPoint) -> None:
        self.run_single(Move(to))

    def click(self, at: ScreenPoint, button: ButtonName = "left", count: int = 1) -> None:
        self.run_single(Click(at, button, count))

    def drag(self, start: ScreenPoint, end: ScreenPoint) -> None:
        self.run_single(Drag(start, end))

    def scroll(self, at: ScreenPoint, notches: int) -> None:
        self.run_single(Scroll(at, notches))

    def type_text(self, text: str) -> None:
        self.run_single(Type(text))

    def press_keys(self, keys: Sequence[str]) -> None:
        self.run_single(Key(keys))


def single_value(result: BatchResult) -> object:
    if result.status is BatchStatus.ENDED:
        raise result.error
    if not result.results:
        raise Cancelled
    last = result.results[-1]
    if last.error is not None:
        raise last.error
    return last.value


def open_session(
    adapter: Adapter,
    address: ServerAddress | None,
    *,
    prompt: Callable[[Permission], bool] | None = None,
    takeover_s: float = DEFAULT_TAKEOVER_S,
    link_loss: LinkLoss = LinkLoss.END_SESSION,
    trace_dir: Path | None = None,
    stopped: threading.Event | None = None,
) -> DexterSession:
    if address is None and link_loss is LinkLoss.END_SESSION:
        raise ValueError("a session with no server ends at once, so it needs LinkLoss.KEEP_LOCAL")
    session = DexterSession(adapter, takeover_s, trace_dir)
    try:
        with session.teardown_lock:
            session.start(address, prompt, link_loss, stopped)
    except BaseException:
        session.tear_down()
        raise
    return session


def wait_ready(
    session: DexterSession,
    ready_within_s: float,
    *,
    clock: Callable[[], float] = time.monotonic,
    pause: Callable[[float], None] = time.sleep,
) -> None:
    deadline = clock() + ready_within_s
    while True:
        if session_ready(session):
            return
        if clock() >= deadline:
            if session_ready(session):
                return
            raise NotReady(session.state(), ready_within_s)
        pause(READY_POLL_S)


def session_ready(session: DexterSession) -> bool:
    state = session.state()
    if state.phase is Phase.READY:
        return True
    if state.phase in ENDED_PHASES:
        raise session.ended_error() or SessionEnded(state)
    return False


def connect(
    adapter: Adapter,
    address: ServerAddress,
    *,
    prompt: Callable[[Permission], bool] | None = None,
    takeover_s: float = DEFAULT_TAKEOVER_S,
    ready_within_s: float = DEFAULT_READY_WITHIN_S,
    trace_dir: Path | None = None,
) -> DexterSession:
    if ready_within_s <= 0:
        raise ValueError("ready_within_s must be above 0")
    session = open_session(adapter, address, prompt=prompt, takeover_s=takeover_s, trace_dir=trace_dir)
    try:
        wait_ready(session, ready_within_s)
    except BaseException as error:
        try:
            session.close()
        except Exception as closing:
            log.exception("closing the session after a failed connect failed")
            error.add_note(f"Closing the session also failed: {closing!r}")
        raise
    return session


class SessionHolder:

    def __init__(
        self,
        adapter: Adapter,
        address: ServerAddress,
        *,
        prompt: Callable[[Permission], bool] | None = None,
        takeover_s: float = DEFAULT_TAKEOVER_S,
    ) -> None:
        self.adapter = adapter
        self.address = address
        self.prompt = prompt
        self.takeover_s = takeover_s
        self.lifecycle = threading.RLock()
        self.session: DexterSession | None = None
        self.opening_stop: threading.Event | None = None

    def current(self) -> DexterSession | None:
        with self.lifecycle:
            return self.session

    def ensure(self) -> tuple[DexterSession, bool]:
        with self.lifecycle:
            if self.session is None:
                self.opening_stop = threading.Event()
                try:
                    self.session = open_session(
                        self.adapter, self.address, prompt=self.prompt, takeover_s=self.takeover_s, stopped=self.opening_stop
                    )
                finally:
                    self.opening_stop = None
                return self.session, True
            error = self.session.ended_error()
            if error is not None:
                raise error
            return self.session, False

    def touch(self) -> None:
        session = self.current()
        if session is not None:
            session.keepalive()

    def cancel_opening(self) -> None:
        stopped = self.opening_stop
        if stopped is not None:
            stopped.set()

    def close(self) -> CloseResult | None:
        self.cancel_opening()
        with self.lifecycle:
            session, self.session = self.session, None
            return None if session is None else session.close()
