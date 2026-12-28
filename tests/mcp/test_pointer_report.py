import anyio

from dexter_client import Frame, PointerFailed, Report, StepEnded, StepResult, StepStatus
from dexter_client.actions import Pointer, Step
from dexter_mcp.render import build_content
from dexter_mcp.tools import ActArgs, Pixels, PointerSpec, SessionTools
from tests.client.fake_helpers import wait_until
from tests.client.fake_thin import jpeg_of
from tests.mcp.conftest import play_act
from vla_client.screen import MouseButton, ScreenPoint
from vla_client.session import Phase, PointerEnd, PointerHow, Press, SessionState, WheelTurn
from vla_protocol import Rect

from .support import DISPLAY, text_of

FRAME_RECT = Rect(100, 50, 600, 400)


def frame() -> Frame:
    return Frame(jpeg_of(300, 200), FRAME_RECT, 300, 200, lambda: True)


def report_of(result: StepResult) -> Report:
    return Report(SessionState(Phase.READY), (StepEnded(result, held=result.status is StepStatus.FAILED),), None, (), None, ())


def pointer_step() -> Step:
    return Step("s1", Pointer("Click Save", 1, id="s1"))


def end_with(*presses: Press, scrolls: tuple[WheelTurn, ...] = ()) -> PointerEnd:
    return PointerEnd(PointerHow.RELEASED, 1.25, presses, scrolls, 1)


def test_a_press_inside_the_frame_is_named_by_its_pixel():
    end = end_with(Press(ScreenPoint(400, 250), MouseButton.LEFT), scrolls=(WheelTurn(ScreenPoint(100, 50), -3),))
    text = text_of(build_content(report_of(StepResult(pointer_step(), StepStatus.DONE, end, None, 0)), {}, DISPLAY, frame(), None))
    assert (
        "news: s1 pointer instruction='Click Save' view=1: released after 1.25 s, left press at pixel (150, 100) of "
        "this frame, 3 scroll ticks down at pixel (0, 0) of this frame"
    ) in text


def test_a_press_outside_the_frame_and_a_press_with_no_frame_are_named_by_their_screen_point():
    end = end_with(Press(ScreenPoint(20, 30), MouseButton.RIGHT))
    result = StepResult(pointer_step(), StepStatus.DONE, end, None, 0)
    outside = text_of(build_content(report_of(result), {}, DISPLAY, frame(), None))
    assert "right press at screen point (20, 30), outside this frame" in outside
    unseen = text_of(build_content(report_of(result), {}, DISPLAY, None, "the capture failed"))
    assert "right press at screen point (20, 30)" in unseen
    assert "outside this frame" not in unseen


def test_a_failed_pointer_shows_what_the_model_did_and_where_the_batch_holds():
    end = PointerEnd(PointerHow.IMPOSSIBLE, 2.0, (Press(ScreenPoint(400, 250), MouseButton.LEFT),), (), 1)
    failed = StepResult(pointer_step(), StepStatus.FAILED, None, PointerFailed(end), 1)
    report = Report(SessionState(Phase.READY), (StepEnded(failed, held=True),), None, (), failed, ())
    text = text_of(build_content(report, {}, DISPLAY, frame(), None))
    shown = "failed, the pointer did not do its job: impossible after 2 s, left press at pixel (150, 100) of this frame"
    assert f"{shown}; the batch is held at s1" in text
    assert f"held: s1 {shown}." in text


def test_a_hover_spec_makes_a_pointer_that_needs_no_input():
    spec = PointerSpec.model_validate({"id": "h1", "tool": "pointer", "instruction": "Hover over Help", "needs_input": False})
    action = spec.action(Pixels(None), DISPLAY)
    assert isinstance(action, Pointer)
    assert action.needs_input is False
    assert PointerSpec.model_validate({"id": "c1", "tool": "pointer", "instruction": "Click"}).action(
        Pixels(None), DISPLAY
    ).needs_input


def test_an_impossible_pointer_holds_the_batch_through_the_tool(tools: SessionTools, thin_factory):
    anyio.run(play_act, tools, ActArgs(wait_s=0))
    thin = thin_factory.made[0]
    thin.ready()
    thin.ends_with = PointerHow.IMPOSSIBLE
    thin.end_presses = ()
    actions = [{"id": "s1", "tool": "pointer", "instruction": "Click Save"}, {"id": "s2", "tool": "type", "text": "later"}]
    texts = [text_of(anyio.run(play_act, tools, ActArgs(wait_s=0, actions=actions)))]

    def held() -> bool:
        texts.append(text_of(anyio.run(play_act, tools, ActArgs(wait_s=0))))
        return "held: s1" in texts[-1]

    assert wait_until(held)
    joined = "\n".join(texts)
    assert "failed, the pointer did not do its job: impossible after 0.5 s, no press and no scroll" in joined
    assert not [call for call in thin.calls if call.startswith("type:")]
