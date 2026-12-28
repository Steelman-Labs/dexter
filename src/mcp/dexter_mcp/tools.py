import logging
from collections.abc import Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Annotated, Literal

import anyio
from pydantic import AfterValidator, BaseModel, Field

from dexter_client import (
    Action,
    BatchEnded,
    BatchStatus,
    Change,
    Click,
    CloseResult,
    DexterSession,
    Drag,
    Frame,
    ImageLimits,
    Key,
    KeyRefused,
    Move,
    OpenUrl,
    Pointer,
    Refusal,
    RefusalReason,
    Scroll,
    SessionHolder,
    Step,
    Type,
    Wait,
)
from dexter_client.actions import (
    DEFAULT_POINTER_TIMEOUT_S,
    MAX_CLICK_COUNT,
    MAX_POINTER_TIMEOUT_S,
    MAX_WAIT_S,
)
from dexter_client.navigation import require_web_url
from dexter_mcp.config import (
    DEFAULT_WAIT_S,
    ID_PATTERN,
    KEY_REFUSED_TEXT,
    KEYS_DESCRIPTION,
    NO_FRAME,
    OPENING_TAKES_NO_ACTIONS,
    PIXEL_X,
    PIXEL_Y,
    WATCH_DESCRIPTION,
)
from dexter_mcp.render import (
    IMAGE_LIMITS,
    build_content,
    describe_targets,
    ended_shown,
    event_lines,
    refusal_line,
    text_block,
)
from mcp import types
from vla_client.session import LIVE_PHASES, EndRule, Refused, View
from vla_protocol import Rect

log = logging.getLogger(__name__)


class KeyRefusedError(Exception):
    def __init__(self) -> None:
        super().__init__(KEY_REFUSED_TEXT)


class Area(BaseModel):
    x: int = Field(description="Left edge in screen points.")
    y: int = Field(description="Top edge in screen points.")
    w: int = Field(description="Width in screen points.")
    h: int = Field(description="Height in screen points.")

    def rect(self) -> Rect:
        return Rect(self.x, self.y, self.w, self.h)


def as_view(view: int | Area | None) -> View | None:
    return view.rect() if isinstance(view, Area) else view


class Pixels:
    def __init__(self, frame: Frame | None) -> None:
        self.frame = frame

    def point(self, x: int, y: int):
        if self.frame is None:
            raise Refused(NO_FRAME)
        return self.frame.point(x, y)


class StepSpec(BaseModel):
    id: str = Field(
        pattern=ID_PATTERN,
        description="Names the action for later steering. A queued id rewrites that action; a new id adds one.",
    )

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        raise NotImplementedError


class PointerSpec(StepSpec):
    tool: Literal["pointer"] = Field(
        description="The VLA model plays one instruction with the mouse, for at most timeout_s."
    )
    instruction: str
    view: int | Area | None = Field(
        default=None, description="What the model sees: a window number or a screen area. The main display when omitted."
    )
    timeout_s: float = Field(default=DEFAULT_POINTER_TIMEOUT_S, gt=0, le=MAX_POINTER_TIMEOUT_S)
    end: Literal["release", "status"] | None = Field(
        default=None,
        description="Leave out to end by gesture: a click or drag when the button comes up, a scroll when Dexter-1 says "
        "it is done. status: end when Dexter-1 says it is done, for a hover or several clicks. release: ignore what "
        "Dexter-1 says.",
    )
    needs_input: bool = Field(
        default=True,
        description="False for a hover, which never presses or scrolls. Otherwise a pointer that ends with no press "
        "and no scroll fails and holds the batch.",
    )

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        view = as_view(self.view)
        return Pointer(
            self.instruction,
            main_display if view is None else view,
            self.timeout_s,
            None if self.end is None else EndRule(self.end),
            needs_input=self.needs_input,
            id=self.id,
        )


class ClickSpec(StepSpec):
    tool: Literal["click"] = Field(description="Click at a pixel of the last frame.")
    x: int = Field(description=PIXEL_X)
    y: int = Field(description=PIXEL_Y)
    button: Literal["left", "right"] = "left"
    count: int = Field(default=1, ge=1, le=MAX_CLICK_COUNT, description="2 for a double click, 3 for a triple click.")

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Click(pixels.point(self.x, self.y), self.button, self.count, id=self.id)


class DragSpec(StepSpec):
    tool: Literal["drag"] = Field(description="Hold the left button at one pixel of the last frame and let go at another.")
    x: int = Field(description=PIXEL_X)
    y: int = Field(description=PIXEL_Y)
    to_x: int = Field(description="End x in pixels of the last frame.")
    to_y: int = Field(description="End y in pixels of the last frame.")

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Drag(pixels.point(self.x, self.y), pixels.point(self.to_x, self.to_y), id=self.id)


class MoveSpec(StepSpec):
    tool: Literal["move"] = Field(description="Move the pointer to a pixel of the last frame, such as to show a tooltip.")
    x: int = Field(description=PIXEL_X)
    y: int = Field(description=PIXEL_Y)

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Move(pixels.point(self.x, self.y), id=self.id)


class ScrollSpec(StepSpec):
    tool: Literal["scroll"] = Field(description="Turn the wheel at a pixel of the last frame.")
    x: int = Field(description=PIXEL_X)
    y: int = Field(description=PIXEL_Y)
    notches: int = Field(description="Wheel notches. Negative scrolls down.")

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Scroll(pixels.point(self.x, self.y), self.notches, id=self.id)


class TypeSpec(StepSpec):
    tool: Literal["type"] = Field(
        description="Type text into the hidden page or the foreground app. On Linux under Wayland, only ASCII, newline and tab can be typed."
    )
    text: str

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Type(self.text, id=self.id)


class KeySpec(StepSpec):
    tool: Literal["key"] = Field(description="Press keys together into the hidden page or the foreground app.")
    keys: list[str] = Field(description=KEYS_DESCRIPTION)

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Key(self.keys, id=self.id)


WebAddress = Annotated[str, AfterValidator(require_web_url)]


class OpenUrlSpec(StepSpec):
    tool: Literal["open_url"] = Field(description="Navigate the single hidden Chrome page in background mode.")
    url: WebAddress

    def action(self, pixels: Pixels, main_display: Rect) -> OpenUrl:
        return OpenUrl(self.url, id=self.id)


class WaitSpec(StepSpec):
    tool: Literal["wait"] = Field(description="Hold the batch for some seconds.")
    seconds: float = Field(ge=0, le=MAX_WAIT_S)
    still_s: float | None = Field(
        default=None,
        gt=0,
        le=MAX_WAIT_S,
        description="End the wait once the screen has changed and then stayed still this many seconds.",
    )

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Wait(self.seconds, still_s=self.still_s, id=self.id)


ActionSpec = Annotated[
    PointerSpec | ClickSpec | DragSpec | MoveSpec | ScrollSpec | TypeSpec | KeySpec | OpenUrlSpec | WaitSpec,
    Field(discriminator="tool"),
]


class ActArgs(BaseModel):
    background_url: WebAddress | None = Field(
        default=None,
        description="First act only. Open this HTTP or HTTPS address in hidden Chrome instead of controlling the real desktop.",
    )
    actions: list[ActionSpec] = Field(
        default_factory=list,
        description="Play in the order listed, from the place of the first queued id among them, or after the queue.",
    )
    remove: list[str] = Field(default_factory=list, description="Queued ids to drop.")
    stop: bool = Field(default=False, description="Empty the queue and stop the playing action, before the change.")
    wait_s: float = Field(
        default=DEFAULT_WAIT_S,
        ge=0,
        le=MAX_WAIT_S,
        description=f"Return after this many seconds, at most {MAX_WAIT_S:g}.",
    )
    watch: int | Area | None = Field(default=None, description=WATCH_DESCRIPTION)
    save_frame: str | None = Field(
        default=None,
        description="If set, write this act's frame JPEG to this path (a file, or an existing directory -> "
        "frame-<UTC>.jpg there) and do not attach the image to the result; the text names the saved path. "
        "Saves the token cost of the inline frame.",
    )


class NoArgs(BaseModel):
    pass


def tool_definition(name: str, description: str, args: type[BaseModel], *, read_only: bool) -> types.Tool:
    return types.Tool(
        name=name,
        description=description,
        inputSchema=args.model_json_schema(),
        annotations=types.ToolAnnotations(readOnlyHint=read_only),
    )


TOOL_DEFINITIONS = (
    tool_definition(
        "act",
        "Open the session when none is held, then queue, rewrite or remove actions by id, and return at the first news "
        "or after wait_s with the news and the newest frame. With no actions and no remove it only waits. The batch "
        "plays on after it returns.",
        ActArgs,
        read_only=False,
    ),
    tool_definition("close", "End the session and free the screen.", NoArgs, read_only=False),
)
SESSION_TOOL_NAMES = frozenset(tool.name for tool in TOOL_DEFINITIONS)
SETUP_TOOL = tool_definition(
    "setup",
    "Ask the user in forms where Dexter-1 runs: the Steelman hosted API with an API key, or their own server. A user "
    "with no key for the hosted API can join the waitlist for the Dexter-1 4B API there. Save the answer and connect to "
    "it. The first act runs it when Dexter-1 is not set up. Call it again for a new key, a new server or the waitlist.",
    NoArgs,
    read_only=False,
)


class Run:
    def __init__(self, session: DexterSession) -> None:
        self.session = session
        self.display = session.displays()[0]
        self.batch = None
        self.steps: dict[str, Step] = {}
        self.frame: Frame | None = None

    def main_display(self) -> Rect:
        return self.display

    def live_batch(self) -> bool:
        return self.batch is not None and self.batch.progress().status in (BatchStatus.RUNNING, BatchStatus.HELD)


def finished_batch_change(run: Run, actions: list[Action], remove: list[str]) -> tuple[list[Action], list[Refusal]]:
    refused: list[Refusal] = []
    for step_id in remove:
        if step_id not in run.steps:
            raise ValueError(f"remove names {step_id!r}, which is not an action of this session")
        refused.append(Refusal("remove", step_id, RefusalReason.ENDED))
    fresh: list[Action] = []
    for action in actions:
        if action.id in run.steps:
            refused.append(Refusal("set", action.id, RefusalReason.ENDED))
        else:
            fresh.append(action)
    return fresh, refused


def write_frame(frame: Frame, target: str) -> str:
    """Write the frame JPEG to target (file, or directory -> frame-<UTC>.jpg); return the path written."""
    path = Path(target).expanduser()
    if path.is_dir():
        path = path / f"frame-{datetime.now(UTC).strftime('%Y%m%dT%H%M%S')}.jpg"
    else:
        path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(frame.jpeg)
    log.info("frame saved to %s (%d bytes)", path, len(frame.jpeg))
    return str(path)


class SessionTools:
    def __init__(self, holder: SessionHolder, on_closed: Callable[[CloseResult], None]) -> None:
        self.holder = holder
        self.on_closed = on_closed
        self.run: Run | None = None

    def held(self) -> bool:
        return self.holder.current() is not None

    def ended_text(self) -> str | None:
        session = self.holder.current()
        error = None if session is None else session.ended_error()
        return None if error is None else ended_shown(error, session.state())

    async def refuse_ended(self) -> None:
        session = self.holder.current()
        if session is None:
            return
        error = session.ended_error()
        if error is None:
            return
        if isinstance(error, KeyRefused):
            raise KeyRefusedError
        report = await anyio.to_thread.run_sync(session.report, 0)
        run = self.run
        lines = [] if run is None else event_lines(report, run.main_display(), None)
        news = "".join(f"\nnews: {line}" for line in lines)
        raise Refused(
            f"the session ended ({ended_shown(error, session.state())}). Call close, then act to start a new session{news}"
        )

    async def prepare(self, args: ActArgs) -> tuple[Run, bool]:
        await self.refuse_ended()
        await anyio.to_thread.run_sync(self.holder.touch)
        log.info(
            "act received: actions %s, remove %s, stop %s", [spec.id for spec in args.actions], args.remove, args.stop
        )
        if not self.held() and args.actions:
            raise Refused(OPENING_TAKES_NO_ACTIONS)
        session, opened = await anyio.to_thread.run_sync(self.holder.ensure)
        if opened or self.run is None or self.run.session is not session:
            self.run = await anyio.to_thread.run_sync(Run, session)
        return self.run, opened

    async def act(self, args: ActArgs, run: Run, *, opened: bool) -> list[types.ContentBlock]:
        session = run.session
        main_display = run.main_display()
        pixels = Pixels(run.frame)
        actions = [spec.action(pixels, main_display) for spec in args.actions]
        news = await anyio.to_thread.run_sync(lambda: self.apply(run, actions, args.remove, stop=args.stop))
        report = await anyio.to_thread.run_sync(session.report, args.wait_s)
        limits = None if args.save_frame else IMAGE_LIMITS
        frame, frame_error = await anyio.to_thread.run_sync(
            self.frame_for, run, report.state, as_view(args.watch), limits
        )
        saved_to = None
        if args.save_frame and frame is not None:
            try:
                saved_to = await anyio.to_thread.run_sync(write_frame, frame, args.save_frame)
            except OSError as error:
                frame_error = f"could not save the frame to {args.save_frame}: {error}"
        extra = None
        if opened:
            displays = await anyio.to_thread.run_sync(session.displays)
            windows = await anyio.to_thread.run_sync(session.windows)
            extra = describe_targets(displays, windows)
        return build_content(
            report, run.steps, main_display, frame, frame_error, news=tuple(news), extra=extra, saved_to=saved_to
        )

    def apply(self, run: Run, actions: list[Action], remove: list[str], *, stop: bool) -> list[str]:
        change = Change(tuple(actions), tuple(remove))
        news: list[str] = []
        if run.live_batch():
            if change or stop:
                try:
                    result = run.batch.edit(change, stop=stop)
                except BatchEnded:
                    return self.apply_finished(run, actions, remove, news)
                self.remember(run, actions, {(r.kind, r.id) for r in result.refused})
            return news
        return self.apply_finished(run, actions, remove, news)

    def apply_finished(self, run: Run, actions: list[Action], remove: list[str], news: list[str]) -> list[str]:
        fresh, refused = finished_batch_change(run, actions, remove)
        news += [refusal_line(item) for item in refused]
        if fresh:
            run.batch = run.session.submit(fresh)
            self.remember(run, fresh, set())
        return news

    def remember(self, run: Run, actions: list[Action], refused: set[tuple[str, str]]) -> None:
        for action in actions:
            if ("set", action.id) in refused:
                continue
            run.steps[action.id] = Step(action.id, action)

    def frame_for(
        self, run: Run, state, watch: View | None, limits: ImageLimits | None = IMAGE_LIMITS
    ) -> tuple[Frame | None, str | None]:
        if state.phase not in LIVE_PHASES:
            return None, None
        frame, error = self.fetch_frame(run, watch, limits)
        if frame is not None:
            run.frame = frame
        return frame, error

    def fetch_frame(
        self, run: Run, view: View | None, limits: ImageLimits | None = IMAGE_LIMITS
    ) -> tuple[Frame | None, str | None]:
        try:
            target = run.main_display() if view is None else view
            return run.session.frame(target, limits=limits), None
        except Refused as error:
            if view is None:
                return None, f"Refused: {error}"
            frame, failure = self.fetch_frame(run, None, limits)
            note = f"no frame of {view}, so this is the main display: {error}"
            return frame, note if failure is None else f"{note}; {failure}"
        except Exception as error:
            log.exception("the frame failed")
            return None, f"{type(error).__name__}: {error}"

    async def close_session(self) -> list[types.ContentBlock]:
        ended = self.ended_text()
        result = await anyio.to_thread.run_sync(self.holder.close)
        if result is None:
            return [text_block("no session was open")]
        await anyio.to_thread.run_sync(self.on_closed, result)
        suffix = "" if ended is None else f" ({ended})"
        return [text_block(f"session closed{suffix}")]
