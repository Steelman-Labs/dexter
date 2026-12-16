import base64
from collections.abc import Mapping

from dexter_client import (
    Action,
    CaptureRestarted,
    Click,
    Drag,
    Ended,
    Frame,
    ImageLimits,
    Key,
    Move,
    PermissionMissing,
    Pointer,
    Refusal,
    RefusalReason,
    Report,
    Scroll,
    StateChanged,
    Step,
    StepEnded,
    StepResult,
    StepsNotPlayed,
    StepStatus,
    TakeoverLost,
    Type,
    UserTookControl,
    Wait,
)
from dexter_client.actions import DEFAULT_POINTER_TIMEOUT_S
from dexter_mcp.config import (
    IMAGE_MAX_SIDE,
    IMAGE_MAX_TOKENS,
    IMAGE_TOKEN_SIDE,
    LOST_MOUSE_SUFFIX,
    SHOWN_SIDE,
    TOOK_CONTROL_TEXT,
)
from dexter_mcp.pointer import PointerResult
from mcp import types
from vla_client.screen import WindowInfo
from vla_client.session import LIVE_PHASES, EndRule, Phase, PointerEnd, Refused, SessionState
from vla_protocol import Rect

IMAGE_LIMITS = ImageLimits(SHOWN_SIDE, IMAGE_MAX_SIDE, IMAGE_MAX_TOKENS, IMAGE_TOKEN_SIDE)
TOOK_CONTROL_NEWS = SessionState(Phase.CLOSED, TOOK_CONTROL_TEXT).shown()
REASONS = {RefusalReason.PLAYING: "it is playing now", RefusalReason.ENDED: "it already ended"}


def text_block(text: str) -> types.TextContent:
    return types.TextContent(type="text", text=text)


def image_block(jpeg: bytes) -> types.ImageContent:
    return types.ImageContent(type="image", data=base64.b64encode(jpeg).decode(), mimeType="image/jpeg")


def describe_rect(rect: Rect) -> str:
    return f"{rect.w}x{rect.h} at ({rect.x}, {rect.y})"


def describe_targets(displays: tuple[Rect, ...], windows: tuple[WindowInfo, ...]) -> str:
    lines = [f"display {i}: {describe_rect(rect)}" for i, rect in enumerate(displays)]
    lines += [f"window {w.id}: {w.label} {describe_rect(w.rect)}" for w in windows]
    return "\n".join(lines)


def news_line(state: SessionState) -> str:
    if state.phase is not Phase.READY:
        return state.shown()
    if state.model is None:
        return "session ready, model not named by this server"
    return f"session ready, model {state.model}"


def pointer_line(end: PointerEnd) -> str:
    line = f"{end.how.value} after {end.seconds:g} s"
    return ", ".join((line, *end.events)) if isinstance(end, PointerResult) else line


def shown_pointer(action: Pointer, main_display: Rect) -> str:
    parts = [f"instruction={action.instruction!r}"]
    if action.view != main_display:
        parts.append(f"view={action.view!r}")
    if action.timeout_s != DEFAULT_POINTER_TIMEOUT_S:
        parts.append(f"timeout_s={action.timeout_s!r}")
    if action.end is not EndRule.RELEASE:
        parts.append(f"end={action.end.value!r}")
    return " ".join(["pointer", *parts])


def shown_click(action: Click) -> str:
    times = "" if action.count == 1 else f" {action.count} times"
    return f"click {action.button}{times} at screen point ({action.at.x}, {action.at.y})"


SHOWN = {
    Key: lambda action: f"key keys={list(action.keys)!r}",
    Type: lambda action: f"type text={action.text!r}",
    Scroll: lambda action: f"scroll {action.notches} notches at screen point ({action.at.x}, {action.at.y})",
    Click: shown_click,
    Drag: lambda action: (
        f"drag from screen point ({action.start.x}, {action.start.y}) to ({action.end.x}, {action.end.y})"
    ),
    Move: lambda action: f"move to screen point ({action.to.x}, {action.to.y})",
    Wait: lambda action: f"wait seconds={action.seconds!r}",
}


def shown_action(action: Action, main_display: Rect) -> str:
    if isinstance(action, Pointer):
        return shown_pointer(action, main_display)
    if isinstance(action, Type):
        return "type (hidden)" if action.sensitive else SHOWN[Type](action)
    if type(action) not in SHOWN:
        raise TypeError(f"no text for the action {action!r}")
    return SHOWN[type(action)](action)


def shown_step(step: Step, main_display: Rect) -> str:
    return f"{step.id} {shown_action(step.action, main_display)}"


def done_line(action: Action, value: object) -> str:
    if isinstance(action, Pointer):
        return pointer_line(value)
    if isinstance(action, Key):
        return f"pressed {'+'.join(action.keys)}"
    if isinstance(action, Type):
        return "typed (hidden)" if action.sensitive else f"typed {action.text!r}"
    if isinstance(action, Scroll):
        return "scrolled"
    if isinstance(action, Click):
        return "clicked"
    if isinstance(action, Drag):
        return "dragged"
    if isinstance(action, Move):
        return "moved"
    if isinstance(action, Wait):
        return f"waited {action.seconds:g} s"
    raise TypeError(f"no text for the action {action!r}")


def error_line(error: Exception) -> str:
    return f"refused: {error}" if isinstance(error, Refused) else f"failed: {error}"


def result_line(result: StepResult, *, held: bool) -> str:
    action = result.step.action
    if result.status is StepStatus.DONE:
        return done_line(action, result.value)
    if result.status is StepStatus.STOPPED:
        if result.error is not None:
            return f"stopped, {error_line(result.error)}"
        return "stopped" if isinstance(action, Wait) else done_line(action, result.value)
    line = error_line(result.error)
    return f"{line}; the batch is held at {result.id}" if held else line


def took_control(error: Exception) -> bool:
    return isinstance(error, (UserTookControl, TakeoverLost))


def ended_lines(error: Exception) -> list[str]:
    if isinstance(error, UserTookControl):
        return [TOOK_CONTROL_NEWS]
    if took_control(error):
        return [f"{SessionState(Phase.FAILED, str(error)).shown()}. {LOST_MOUSE_SUFFIX}"]
    if isinstance(error, PermissionMissing):
        return [str(error)]
    return []


def ended_shown(error: Exception, state: SessionState) -> str:
    return ended_lines(error)[0] if took_control(error) else state.shown()


def event_lines(report: Report, main_display: Rect) -> list[str]:
    lines: list[str] = []
    for event in report.events:
        if isinstance(event, StateChanged):
            lines.append(news_line(event.state))
        elif isinstance(event, CaptureRestarted):
            lines.append(event.restart.shown())
        elif isinstance(event, StepEnded):
            lines.append(f"{shown_step(event.result.step, main_display)}: {result_line(event.result, held=event.held)}")
        elif isinstance(event, Refusal):
            lines.append(refusal_line(event))
        elif isinstance(event, StepsNotPlayed):
            lines.append(f"queued steps did not play: {', '.join(event.ids)}")
        elif isinstance(event, Ended):
            lines += ended_lines(event.error)
        else:
            raise TypeError(f"no text for the event {event!r}")
    return lines


def refusal_line(event: Refusal) -> str:
    text = f"refused: {event.kind} {event.id}: {REASONS[event.reason]}"
    return f"{text}. Give it a new id to play it again" if event.kind == "set" else text


def frame_lines(frame: Frame | None, frame_error: str | None, *, allow_direct: bool = True) -> list[str]:
    lines = [] if frame_error is None else [f"no frame: {frame_error}"]
    if not allow_direct:
        if frame is not None:
            lines.append(f"frame: {frame.width}x{frame.height} pixels showing {describe_rect(frame.rect)} in screen points.")
        return [*lines, "vla-only: use pointer for mouse actions."]
    if frame is None:
        return [*lines, "x and y of click, drag, move and scroll still refer to the last frame you got"]
    return [
        *lines,
        f"frame: {frame.width}x{frame.height} pixels showing {describe_rect(frame.rect)} in screen points. x and y of "
        "click, drag, move and scroll are pixels of this frame",
    ]


def build_content(
    report: Report,
    steps: Mapping[str, Step],
    main_display: Rect,
    frame: Frame | None,
    frame_error: str | None,
    *,
    news: tuple[str, ...] = (),
    extra: str | None = None,
    allow_direct: bool = True,
) -> list[types.ContentBlock]:
    lines = [report.state.shown()]
    lines += [f"news: {item}" for item in (*news, *event_lines(report, main_display))]
    if report.active is None:
        lines.append("playing: nothing")
    else:
        lines.append(f"playing: {shown_step(report.active.step, main_display)} for {report.active.seconds:.1f} s")
    lines += [f"queued: {shown_step(steps[step_id], main_display)}" for step_id in report.pending]
    if report.held is not None and report.state.phase in LIVE_PHASES:
        held = f"{report.held.id} {error_line(report.held.error)}"
        lines.append(f"held: {held}. The next act with actions or remove plays on from the head of the queue.")
    lines += frame_lines(frame, frame_error, allow_direct=allow_direct)
    if extra is not None:
        lines.append(extra)
    blocks: list[types.ContentBlock] = [text_block("\n".join(lines))]
    if frame is not None:
        blocks.append(image_block(frame.jpeg))
    return blocks
