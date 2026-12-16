import logging
import threading
import time
from collections.abc import Callable
from dataclasses import replace
from functools import partial
from typing import Annotated, Literal

import anyio
from pydantic import BaseModel, Field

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
    Controls,
)
from dexter_client.config import UI_SETTLE_S
from dexter_client.feedback import action_feedback
from dexter_mcp.config import (
    ACT_DESCRIPTION,
    DEFAULT_WAIT_S,
    ID_PATTERN,
    KEY_REFUSED_TEXT,
    KEYS_DESCRIPTION,
    NO_FRAME,
    OPENING_TAKES_NO_ACTIONS,
    PIXEL_X,
    PIXEL_Y,
    POINTER_END,
    POINTER_GUIDANCE,
    WATCH_DESCRIPTION,
)
from dexter_mcp.mouse_mode import DIRECT, MouseMode
from dexter_mcp.pointer import PointerResult, UnreachedTarget, ViewGuard
from dexter_mcp.render import (
    IMAGE_LIMITS,
    build_content,
    describe_targets,
    ended_shown,
    event_lines,
    pointer_line,
    refusal_line,
    text_block,
)
from dexter_mcp.targets import Area, Selector, WindowRequest, manage_window, resolve_view, target_details
from mcp import types
from vla_client.session import LIVE_PHASES, EndRule, PointerEnd, PointerHow, Refused, View, pointer_output
from vla_protocol import Rect

log = logging.getLogger(__name__)


class KeyRefusedError(Exception):
    def __init__(self) -> None:
        super().__init__(KEY_REFUSED_TEXT)


class Pixels:
    def __init__(self, frame: Frame | None, session: DexterSession | None = None, selected: int | None = None) -> None:
        self.frame = frame
        self.session = session
        self.selected = selected

    def point(self, x: int, y: int):
        if self.frame is None:
            raise Refused(NO_FRAME)
        return self.frame.point(x, y)


class StepSpec(BaseModel):
    id: str = Field(
        pattern=ID_PATTERN,
        description="Give each new step a fresh ID. Reuse an ID to rewrite a queued step or retry a held step.",
    )

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        raise NotImplementedError


class McpPointer(Pointer):
    """Keep later MCP steps on hold when the pointer could not reach its target."""

    def run(self, controls: Controls, stopped: threading.Event) -> PointerEnd:
        events: list[str] = []
        # A window id resolves at playback, potentially long after submission.
        target = self.view if isinstance(self.view, Rect) else None

        def guard(view, mouse):
            nonlocal target
            target = view
            return ViewGuard(view, mouse, events)

        with pointer_output(guard):
            end = super().run(controls, stopped)
        if events:
            end = PointerResult(end.how, end.seconds, tuple(events))
        if end.how in (PointerHow.IMPOSSIBLE, PointerHow.TIMED_OUT) and not stopped.is_set():
            raise UnreachedTarget(pointer_line(end), target)
        return end


class PointerSpec(StepSpec):
    tool: Literal["pointer"] = Field(
        description="Ask the VLA model to perform one mouse gesture, including clicks, drags, drawing and scrolling."
    )
    instruction: str = Field(
        description=POINTER_GUIDANCE + '\n'
        'Click the "Сохранить" button\n'
        'Drag "Buy milk" onto "Fix the bike"\n'
        'Drag diagonally from the top left to the bottom right of the blank canvas\n'
        'Drag the "Opacity" slider to 50%\n'
        'Scroll down until "Settings" is visible'
    )
    view: Selector | Area | None = Field(
        default=None,
        description="Aim the model at a window ID, KDE selector or rectangle. Keep the target and a nearby label "
        "visible. For a drag, include the source, path and destination. Narrow a busy view after a miss. "
        "Rectangles use screen points by default. Set relative_to=frame for pixels of the last image. "
        "Defaults to the selected window or display. Button input and scroll outside the view hold the batch.",
    )
    timeout_s: float = Field(
        default=DEFAULT_POINTER_TIMEOUT_S,
        gt=0,
        le=MAX_POINTER_TIMEOUT_S,
        description="Time limit for the gesture. Exceeding timeout_s holds the batch. wait_s only limits the current call.",
    )
    end: Literal["release", "status"] = Field(default="release", description=POINTER_END)

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        view = pixels.selected if self.view is None else resolve_view(self.view, pixels.session, pixels.frame)
        return McpPointer(
            self.instruction, main_display if view is None else view, self.timeout_s, EndRule(self.end), id=self.id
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


class TerminalPaste(Type):
    def run(self, controls: Controls, stopped: threading.Event) -> None:
        paste = getattr(controls.desktop, "paste_terminal", None)
        if paste is None:
            raise Refused("Terminal paste is unavailable on this desktop.")
        paste(self.text, stopped)


class TypeSpec(StepSpec):
    tool: Literal["type"] = Field(
        description="Type in the focused field. Wayland Unicode requires clipboard support."
    )
    text: str
    sensitive: bool = Field(
        default=False, description="Hide private text in the on-screen history and action reports. Set for secrets."
    )
    paste: Literal["app", "terminal"] = Field(
        default="app", description="Use terminal on Linux to paste with Ctrl+Shift+V."
    )

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        action = TerminalPaste if self.paste == "terminal" else Type
        return action(self.text, id=self.id, sensitive=self.sensitive)


class KeySpec(StepSpec):
    tool: Literal["key"] = Field(description="Press keys together into the app in front.")
    keys: list[str] = Field(description=KEYS_DESCRIPTION)

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Key(self.keys, id=self.id)


class WaitSpec(StepSpec):
    tool: Literal["wait"] = Field(description="Hold the batch for some seconds.")
    seconds: float = Field(ge=0, le=MAX_WAIT_S)

    def action(self, pixels: Pixels, main_display: Rect) -> Action:
        return Wait(self.seconds, id=self.id)


ActionSpec = Annotated[
    PointerSpec | ClickSpec | DragSpec | MoveSpec | ScrollSpec | TypeSpec | KeySpec | WaitSpec,
    Field(discriminator="tool"),
]


class ActOptions(BaseModel):
    remove: list[str] = Field(default_factory=list, description="Queued ids to drop.")
    stop: bool = Field(default=False, description="Empty the queue and stop the playing action, before the change.")
    wait_s: float = Field(
        default=DEFAULT_WAIT_S,
        ge=0,
        le=MAX_WAIT_S,
        description=f"Wait at most {MAX_WAIT_S:g} seconds per call. Returning early leaves the queue running.",
    )
    watch: Selector | Area | None = Field(default=None, description=WATCH_DESCRIPTION)
    max_width: int | None = Field(
        default=None, gt=0, description="Upper bound in pixels for this reply. Frame coordinates use the resulting size."
    )
    wait_until: Literal["news", "idle"] = Field(
        default="news", description="Return on first news, or when the queue drains or is held. wait_s bounds both."
    )
    inspect: bool = Field(default=False, description="Include displays, window IDs and KDE focus information.")
    window: Selector | WindowRequest | None = Field(
        default=None,
        description="KDE: select and focus a window by number, UUID, title or class:substring. "
        "Send window alone while idle, without actions, watch, stop or remove.",
    )


ACTIONS_DESCRIPTION = (
    "Omit on the first call. Then send ordered steps. Rewriting a queued ID inserts the batch at that step."
)


class ModelActArgs(ActOptions):
    actions: list[ActionSpec] = Field(default_factory=list, description=ACTIONS_DESCRIPTION)


class ActArgs(ModelActArgs):
    local_only: bool | None = Field(
        default=None, strict=True, description="Open without a model for raw actions only. Close before changing mode."
    )


GuidedAction = Annotated[PointerSpec | KeySpec | TypeSpec | WaitSpec, Field(discriminator="tool")]


class VlaOnlyArgs(ActOptions):
    actions: list[GuidedAction] = Field(default_factory=list, description=ACTIONS_DESCRIPTION)


class SetupArgs(BaseModel):
    check: bool = Field(
        default=False,
        strict=True,
        description="Report adapter, mouse mode and model status without opening a desktop session or changing settings.",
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


def act_tool(mode: MouseMode) -> types.Tool:
    args = {
        MouseMode.AUTO: ActArgs,
        MouseMode.VLA_FIRST: ModelActArgs,
        MouseMode.VLA_ONLY: VlaOnlyArgs,
    }[mode]
    return tool_definition(
        "act",
        (mode.guidance + "\n" if mode.guidance else "") + ACT_DESCRIPTION,
        args,
        read_only=False,
    )


CLOSE_TOOL = tool_definition("close", "End the session and free the screen.", NoArgs, read_only=False)
TOOL_DEFINITIONS = (act_tool(MouseMode.AUTO), CLOSE_TOOL)
SESSION_TOOL_NAMES = frozenset(tool.name for tool in TOOL_DEFINITIONS)
SETUP_TOOL = tool_definition(
    "setup",
    'Use {"check":true} to inspect the desktop adapter, mouse mode and model connection. '
    "The first act starts a managed local model. For other offline servers, start a local one yourself "
    "or ask the user to start a remote one. Use {} for setup forms only when DEXTER_SERVER_URL is unset.",
    SetupArgs,
    read_only=False,
)


class Run:
    def __init__(self, session: DexterSession) -> None:
        self.session = session
        self.display = session.displays()[0]
        self.batch = None
        self.edit_lock = threading.Lock()
        self.steps: dict[str, Step] = {}
        self.frame: Frame | None = None
        self.selected: int | None = None
        self.frame_window: int | None = None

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


class SessionTools:
    def __init__(
        self, holder: SessionHolder, on_closed: Callable[[CloseResult], None], *, mouse_mode: MouseMode = MouseMode.AUTO
    ) -> None:
        self.mouse_mode = MouseMode(mouse_mode)
        self.holder = holder
        self.on_closed = on_closed
        self.run: Run | None = None

    def held(self) -> bool:
        return self.holder.current() is not None

    def ended_text(self) -> str | None:
        session = self.holder.current()
        error = None if session is None else session.ended_error()
        return None if error is None else ended_shown(error, session.state())

    async def call(self, name: str, arguments: dict) -> list[types.ContentBlock]:
        if name == "close":
            return await self.close_session(arguments)
        await self.refuse_ended()
        await anyio.to_thread.run_sync(self.holder.touch)
        return await self.act(arguments)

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
        lines = [] if run is None else event_lines(report, run.main_display())
        news = "".join(f"\nnews: {line}" for line in lines)
        raise Refused(
            f"the session ended ({ended_shown(error, session.state())}). Call close, then act to start a new session{news}"
        )

    async def act(self, arguments: dict) -> list[types.ContentBlock]:
        args = ActArgs.model_validate(arguments)
        self.mouse_mode.check_local(local_only=args.local_only)
        log.info(
            "act received: actions %s, remove %s, stop %s", [spec.id for spec in args.actions], args.remove, args.stop
        )
        if args.window is not None and (args.actions or args.stop or args.remove or args.watch is not None):
            raise Refused("Manage the window in a separate act call without watch or input.")
        if not self.held() and args.actions:
            raise Refused(OPENING_TAKES_NO_ACTIONS)
        session, opened = await anyio.to_thread.run_sync(self.holder.ensure)
        try:
            if opened or self.run is None or self.run.session is not session:
                self.run = await anyio.to_thread.run_sync(Run, session)
            return await anyio.to_thread.run_sync(partial(self.execute, self.run, args, opened=opened))
        except BaseException:
            if opened:
                with anyio.CancelScope(shield=True):
                    await anyio.to_thread.run_sync(self.holder.close)
            raise

    def submit(self, run: Run, args: ActArgs) -> tuple[View | None, list[str]]:
        session = run.session
        if args.window is not None:
            if run.live_batch():
                raise Refused("Finish or stop the batch before changing windows.")
            request = WindowRequest.for_target(args.window)
            with action_feedback(session.desktop, "window", threading.Event(), detail=request.label()):
                run.selected = manage_window(session, request, run.selected)
            run.frame = None
            run.frame_window = None
            time.sleep(UI_SETTLE_S)
        watch = run.selected if args.watch is None else resolve_view(args.watch, session, run.frame)
        pixels = Pixels(run.frame, session, run.selected)
        actions = [spec.action(pixels, run.main_display()) for spec in args.actions]
        if self.holder.address is None and any(isinstance(a, Pointer) for a in actions):
            raise Refused("Pointer needs the model. Call close, then act without local_only.")
        if any(isinstance(action, DIRECT) for action in actions):
            if self.mouse_mode is not MouseMode.AUTO:
                held = run.batch.progress().held if run.batch is not None else None
                self.mouse_mode.check_change(actions, held, session, editing=args.stop or bool(args.remove))
            if run.frame_window is not None and (run.frame is None or session.view_rect(run.frame_window) != run.frame.rect):
                raise Refused("The window moved or resized. Call act without actions to refresh the frame.")
        return watch, self.apply(run, actions, args.remove, stop=args.stop)

    def execute(self, run: Run, args: ActArgs, *, opened: bool) -> list[types.ContentBlock]:
        session = run.session
        # A second caller cannot reuse a held step between validation and edit.
        # Keep the long poll outside this lock so stop and steering stay responsive.
        with run.edit_lock:
            watch, news = self.submit(run, args)
        report = session.report(args.wait_s, until_idle=args.wait_until == "idle")
        limits = replace(IMAGE_LIMITS, max_width=args.max_width)
        frame, error = self.frame_for(run, report.state, watch, limits)
        extra = None
        if report.state.phase in LIVE_PHASES and (opened or args.inspect or args.window is not None):
            details = target_details(session)
            extra = describe_targets(session.displays(), () if details else session.windows())
            if details:
                extra += "\n" + details
        return build_content(
            report,
            run.steps,
            run.main_display(),
            frame,
            error,
            news=tuple(news),
            extra=extra,
            allow_direct=self.mouse_mode is not MouseMode.VLA_ONLY,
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

    def frame_for(self, run: Run, state, watch: View | None, limits: ImageLimits) -> tuple[Frame | None, str | None]:
        if state.phase not in LIVE_PHASES:
            return None, None
        frame, error = self.fetch_frame(run, watch, limits)
        if frame is not None:
            run.frame = frame
            run.frame_window = watch if isinstance(watch, int) and error is None else None
        else:
            run.frame = None
            run.frame_window = None
        return frame, error

    def fetch_frame(self, run: Run, view: View | None, limits: ImageLimits) -> tuple[Frame | None, str | None]:
        try:
            target = run.main_display() if view is None else view
            return run.session.frame(target, limits=limits), None
        except Refused as error:
            if view is None or run.selected is not None:
                return None, f"Refused: {error}"
            frame, failure = self.fetch_frame(run, None, limits)
            note = f"no frame of {view}, so this is the main display: {error}"
            return frame, note if failure is None else f"{note}; {failure}"
        except Exception as error:
            log.exception("the frame failed")
            return None, f"{type(error).__name__}: {error}"

    async def close_session(self, arguments: dict) -> list[types.ContentBlock]:
        NoArgs.model_validate(arguments)
        ended = self.ended_text()
        result = await anyio.to_thread.run_sync(self.holder.close)
        if result is None:
            return [text_block("no session was open")]
        await anyio.to_thread.run_sync(self.on_closed, result)
        suffix = "" if ended is None else f" ({ended})"
        return [text_block(f"session closed{suffix}")]
