import threading
import time

import pytest

from tests.interfaces.protocol_fakes import (
    DISPLAY,
    HZ,
    RECT,
    FakeDesktop,
    FakeMouse,
    FakeSessionServer,
    ready_api,
    rows_message,
    server_config,
    wait_until,
)
from tests.interfaces.test_session import ready
from vla_client.screen import MouseButton, ScreenPoint, WindowInfo
from vla_client.session import (
    ActionFailed,
    EndRule,
    PointerEnd,
    PointerHow,
    Press,
    Refused,
    StepPlayer,
    WheelTurn,
)
from vla_protocol import ActionsMessage, InstructionMessage, ObsMessage, Rect, StepStatus, ViewMessage, ViewSetMessage

LEFT_DOWN = (0.5, 0.5, 1.0, 0.0, 0.0)
OPEN = (0.5, 0.5, 0.0, 0.0, 0.0)


def answering(rows, status=StepStatus.NONE, at_obs=1):
    answered: set[str] = set()
    seen: dict[str, int] = {}

    def on_message(conn, message) -> None:
        if not isinstance(message, ObsMessage) or message.jpeg is None or message.session_id in answered:
            return
        seen[message.session_id] = seen.get(message.session_id, 0) + 1
        if seen[message.session_id] < at_obs:
            return
        answered.add(message.session_id)
        conn.send(ActionsMessage(message.session_id, tuple(rows), message.frame_id + 2, message.frame_id, 1.0, status))

    return on_message


def answering_in_turn(steps):
    sent: dict[str, int] = {}

    def on_message(conn, message) -> None:
        if not isinstance(message, ObsMessage) or message.jpeg is None or not message.request:
            return
        turn = sent.get(message.session_id, 0)
        sent[message.session_id] = turn + 1
        rows, status = steps[min(turn, len(steps) - 1)]
        conn.send(ActionsMessage(message.session_id, tuple(rows), message.frame_id + 2, message.frame_id, 1.0, status))

    return on_message


def instructions(server) -> int:
    return sum(isinstance(message, InstructionMessage) for conn in server.connections for message in conn.received)


def posted(desktop) -> tuple[list[Press], list[WheelTurn]]:
    presses, scrolls = [], []
    left, right = False, False
    for command in desktop.mouse.applied:
        if command.left_down and not left:
            presses.append(Press(command.position, MouseButton.LEFT))
        if command.right_down and not right:
            presses.append(Press(command.position, MouseButton.RIGHT))
        if command.scroll_ticks:
            scrolls.append(WheelTurn(command.position, command.scroll_ticks))
        left, right = command.left_down, command.right_down
    return presses, scrolls


class WideCaptureServer(FakeSessionServer):
    def answer(self, conn, message) -> None:
        if isinstance(message, ViewMessage):
            conn.send(ViewSetMessage(DISPLAY))
            return
        super().answer(conn, message)


def test_presses_and_scrolls_are_reported_as_posted(session_on):
    rows = [LEFT_DOWN, LEFT_DOWN, (0.25, 0.75, 0.0, 1.0, 0.0), (0.25, 0.75, 0.0, 0.0, 2.0), (0.25, 0.75, 0.0, 0.0, -1.0)]
    with FakeSessionServer(on_message=answering(rows, StepStatus.COMPLETE)) as server:
        desktop = FakeDesktop()
        session = ready(session_on(ready_api(server.url), desktop))
        end = session.play_pointer("click", None, 5.0, threading.Event(), EndRule.STATUS)
    presses, scrolls = posted(desktop)
    assert [press.button for press in end.presses] == [MouseButton.LEFT, MouseButton.RIGHT]
    assert (list(end.presses), list(end.scrolls)) == (presses, scrolls)
    assert [turn.ticks for turn in end.scrolls] == [2, -1]
    assert (end.how, end.tries, end.acted) == (PointerHow.COMPLETE, 1, True)


def test_a_held_button_is_one_press():
    mouse = FakeMouse()
    player = StepPlayer(server_config(), RECT, mouse, view=RECT)
    player.take_step(rows_message(2, [[0.1, 0.1, 1.0, 0, 0], [0.3, 0.3, 1.0, 0, 0], [0.5, 0.5, 0, 0, 0]]), 2)
    for frame in range(2, 5):
        player.tick(frame)
    assert player.presses == [Press(ScreenPoint(200, 110), MouseButton.LEFT)]
    assert player.scrolls == []
    assert player.acted


@pytest.mark.parametrize(
    ("frames", "ended"),
    [((2, 3, 4, 5), [False, False, False, True]), ((2, 6), [False, True])],
    ids=["every-frame", "missed-frames"],
)
def test_a_double_click_plays_both_presses_before_its_release_ends_it(frames, ended):
    mouse = FakeMouse()
    player = StepPlayer(server_config(), RECT, mouse, view=RECT)
    player.take_step(rows_message(2, [LEFT_DOWN, OPEN, LEFT_DOWN, OPEN, OPEN]), 2)
    released = []
    for frame in frames:
        player.tick(frame)
        released.append(player.released)
    assert player.presses == [Press(ScreenPoint(600, 350), MouseButton.LEFT)] * 2
    assert [command.left_down for command in mouse.applied] == [True, False, True, False]
    assert released == ended


def test_a_release_ends_the_play_when_the_step_holds_no_second_press():
    player = StepPlayer(server_config(), RECT, FakeMouse(), view=RECT)
    player.take_step(rows_message(2, [LEFT_DOWN, OPEN, OPEN, OPEN]), 2)
    player.tick(2)
    assert not player.released
    player.tick(3)
    assert player.released


RIGHT_DOWN = (0.5, 0.5, 0.0, 1.0, 0.0)
LEFT_DOWN_ELSEWHERE = (0.6, 0.5, 1.0, 0.0, 0.0)


@pytest.mark.parametrize(
    "later",
    [[RIGHT_DOWN], [LEFT_DOWN_ELSEWHERE], [(0.5, 0.5, 1.0, 1.0, 0.0)], [OPEN] * HZ + [LEFT_DOWN]],
    ids=["other-button", "elsewhere", "both-buttons", "late"],
)
def test_a_later_press_that_is_no_double_click_is_not_played(later):
    mouse = FakeMouse()
    player = StepPlayer(server_config(), RECT, mouse, view=RECT)
    player.take_step(rows_message(2, [LEFT_DOWN, OPEN, *later, OPEN]), 2)
    player.tick(2)
    player.tick(3)
    assert player.released
    assert player.presses == [Press(ScreenPoint(600, 350), MouseButton.LEFT)]


def test_a_double_click_with_a_small_drift_and_a_short_gap_plays_whole():
    player = StepPlayer(server_config(), RECT, FakeMouse(), view=RECT)
    player.take_step(rows_message(2, [LEFT_DOWN, OPEN, OPEN, OPEN, (0.505, 0.5, 1.0, 0.0, 0.0), OPEN]), 2)
    player.tick(7)
    assert player.released
    assert len(player.presses) == 2


def test_a_double_click_under_the_release_rule_reaches_the_desktop_whole(session_on):
    rows = [LEFT_DOWN, OPEN, LEFT_DOWN, OPEN, OPEN]
    with FakeSessionServer(on_message=answering(rows)) as server:
        desktop = FakeDesktop()
        session = ready(session_on(ready_api(server.url), desktop))
        end = session.play_pointer("double-click", None, 5.0, threading.Event())
    presses, _ = posted(desktop)
    assert end.how is PointerHow.RELEASED
    assert len(end.presses) == 2
    assert list(end.presses) == presses
    assert not desktop.mouse.applied[-1].left_down


def test_a_double_click_step_that_drops_a_held_button_ends_at_the_drop():
    player = StepPlayer(server_config(), RECT, FakeMouse(), view=RECT)
    player.take_step(rows_message(2, [LEFT_DOWN, LEFT_DOWN]), 2)
    player.take_step(rows_message(4, [LEFT_DOWN, OPEN, LEFT_DOWN, OPEN]), 2)
    for frame in range(2, 5):
        player.tick(frame)
    assert not player.released
    player.tick(5)
    assert player.released
    assert len(player.presses) == 1


@pytest.mark.parametrize("how", [PointerHow.STOPPED, PointerHow.TIMED_OUT])
def test_a_play_that_must_end_between_two_clicks_replays_no_second_press(rig, monkeypatch, how):
    with rig() as opened:
        play = opened.start("double-click")
        opened.arrive([LEFT_DOWN, OPEN, LEFT_DOWN, OPEN], read=0)
        deadline = time.monotonic() + 0.5
        apply = opened.desktop.mouse.apply

        def falls_behind(command) -> None:
            apply(command)
            if command.left_down:
                opened.now = 5.5 / HZ
            elif how is PointerHow.STOPPED:
                opened.stopped.set()
            else:
                time.sleep(max(0.0, deadline - time.monotonic()))

        monkeypatch.setattr(opened.desktop.mouse, "apply", falls_behind)
        opened.now = 2.5 / HZ
        play.run_frames(opened.stopped, deadline if how is PointerHow.TIMED_OUT else None)
        end = opened.finished()
    assert isinstance(end, PointerEnd), end
    assert (end.how, len(end.presses)) == (how, 1)
    assert [command.left_down for command in opened.desktop.mouse.applied] == [True, False]


def test_a_late_release_still_plays_after_a_stop():
    mouse = FakeMouse()
    player = StepPlayer(server_config(), RECT, mouse, view=RECT)
    player.take_step(rows_message(2, [LEFT_DOWN, LEFT_DOWN, OPEN]), 2)
    player.tick(2)
    player.must_end = lambda: True
    player.tick(4)
    assert player.released
    assert not mouse.applied[-1].left_down


def test_a_press_outside_the_view_fails_before_it_reaches_the_mouse():
    mouse = FakeMouse()
    view = Rect(RECT.x, RECT.y, 200, 200)
    player = StepPlayer(server_config(), RECT, mouse, view=view)
    player.take_step(rows_message(2, [[0.1, 0.1, 0, 0, 0], [0.9, 0.9, 1.0, 0, 0]]), 2)
    player.tick(2)
    with pytest.raises(ActionFailed, match="outside the view at"):
        player.tick(3)
    assert not any(command.left_down for command in mouse.applied)
    assert player.presses == []


def test_a_failed_action_releases_the_button_it_held():
    mouse = FakeMouse()
    view = Rect(RECT.x, RECT.y, 200, 200)
    player = StepPlayer(server_config(), RECT, mouse, view=view)
    player.take_step(rows_message(2, [[0.1, 0.1, 1.0, 0, 0], [0.9, 0.9, 1.0, 0, 0]]), 2)
    player.tick(2)
    assert mouse.applied[-1].left_down
    with pytest.raises(ActionFailed, match="outside the view"):
        player.tick(3)
    last = mouse.applied[-1]
    assert (last.left_down, last.right_down, last.scroll_ticks, last.position) == (False, False, 0, ScreenPoint(200, 110))
    assert not player.holding


def test_the_model_s_commands_and_their_release_carry_the_play_s_stop():
    mouse = FakeMouse()
    player = StepPlayer(server_config(), RECT, mouse, view=Rect(RECT.x, RECT.y, 200, 200))
    player.stopped = threading.Event()
    player.take_step(rows_message(2, [[0.1, 0.1, 1.0, 0, 0], [0.9, 0.9, 1.0, 0, 0]]), 2)
    player.tick(2)
    with pytest.raises(ActionFailed, match="outside the view"):
        player.tick(3)
    assert [command.left_down for command in mouse.applied] == [True, False]
    assert all(command.stopped is player.stopped for command in mouse.applied)


def test_a_scroll_outside_the_view_fails_and_a_move_outside_it_does_not():
    mouse = FakeMouse()
    view = Rect(RECT.x, RECT.y, 200, 200)
    player = StepPlayer(server_config(), RECT, mouse, view=view)
    player.take_step(rows_message(2, [[0.9, 0.9, 0, 0, 0], [0.9, 0.9, 0, 0, 3.0]]), 2)
    player.tick(2)
    assert mouse.applied[-1].position == ScreenPoint(1000, 590)
    with pytest.raises(ActionFailed, match="outside the view"):
        player.tick(3)
    assert all(command.scroll_ticks == 0 for command in mouse.applied)


def test_a_session_whose_capture_is_wider_than_the_view_refuses_a_press_outside_the_view(session_on):
    with WideCaptureServer(on_message=answering([(0.9, 0.9, 1.0, 0.0, 0.0)] * 3)) as server:
        desktop = FakeDesktop()
        session = ready(session_on(ready_api(server.url), desktop))
        released = desktop.released
        with pytest.raises(ActionFailed, match="outside the view"):
            session.play_pointer("click", Rect(0, 0, 300, 300), 5.0, threading.Event())
    assert not any(command.left_down for command in desktop.mouse.applied)
    assert desktop.released > released


def test_the_idle_cap_ends_a_try_with_no_input_and_counts_from_the_first_answer(session_on):
    with FakeSessionServer(on_message=answering([OPEN] * 3, at_obs=15)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 10.0, threading.Event(), idle_s=0.3)
    assert (end.how, end.tries, end.acted) == (PointerHow.TIMED_OUT, 1, False)
    assert 0.7 <= end.seconds < 5.0


def test_the_idle_cap_never_cuts_a_try_that_pressed(session_on):
    with FakeSessionServer(on_message=answering([LEFT_DOWN] * 3)) as server:
        desktop = FakeDesktop()
        session = ready(session_on(ready_api(server.url), desktop))
        end = session.play_pointer("click", None, 1.0, threading.Event(), idle_s=0.2, timeout_retries=3)
    assert (end.how, end.tries, end.acted) == (PointerHow.TIMED_OUT, 1, True)
    assert end.seconds >= 1.0
    assert list(end.presses) == posted(desktop)[0]
    assert instructions(server) == 1


def test_a_timeout_with_no_input_plays_again_for_each_timeout_retry(session_on):
    with FakeSessionServer(on_message=answering([OPEN] * 3)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 5.0, threading.Event(), idle_s=0.2, timeout_retries=2, idle_replays=5)
    assert (end.how, end.tries, end.acted) == (PointerHow.TIMED_OUT, 3, False)
    assert end.seconds >= 0.6
    assert instructions(server) == 3


def answering_each(statuses):
    answered: set[str] = set()

    def on_message(conn, message) -> None:
        if not isinstance(message, ObsMessage) or message.jpeg is None or message.session_id in answered:
            return
        answered.add(message.session_id)
        status = statuses[min(len(answered), len(statuses)) - 1]
        conn.send(ActionsMessage(message.session_id, (OPEN,) * 3, message.frame_id + 2, message.frame_id, 1.0, status))

    return on_message


def test_a_mix_of_outcomes_never_plays_more_retries_than_the_larger_count(session_on):
    statuses = [StepStatus.COMPLETE, StepStatus.NONE, StepStatus.NONE]
    with FakeSessionServer(on_message=answering_each(statuses)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 5.0, threading.Event(), EndRule.STATUS, 0.2, 1, 1)
    assert (end.how, end.tries) == (PointerHow.TIMED_OUT, 2)
    assert instructions(server) == 2


def test_the_timeout_bounds_the_whole_call_across_its_tries(session_on):
    with FakeSessionServer(on_message=answering([OPEN] * 3)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 1.0, threading.Event(), idle_s=0.3, timeout_retries=10)
    assert end.how is PointerHow.TIMED_OUT
    assert 2 <= end.tries <= 4
    assert end.seconds < 1.5


def test_a_complete_with_no_input_plays_again_for_each_idle_replay(session_on):
    with FakeSessionServer(on_message=answering([OPEN] * 3, StepStatus.COMPLETE)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 5.0, threading.Event(), EndRule.STATUS, timeout_retries=5, idle_replays=1)
    assert (end.how, end.tries, end.acted) == (PointerHow.COMPLETE, 2, False)
    assert instructions(server) == 2


def test_a_try_that_pressed_and_ended_complete_is_never_played_again(session_on):
    rows = [LEFT_DOWN] * 3 + [OPEN] * 3
    with FakeSessionServer(on_message=answering(rows, StepStatus.COMPLETE)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 5.0, threading.Event(), EndRule.STATUS, idle_replays=3)
    assert (end.how, end.tries, len(end.presses)) == (PointerHow.COMPLETE, 1, 1)
    assert instructions(server) == 1


def test_an_impossible_try_is_never_played_again(session_on):
    with FakeSessionServer(on_message=answering([OPEN] * 3, StepStatus.IMPOSSIBLE)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("click", None, 5.0, threading.Event(), EndRule.STATUS, timeout_retries=3, idle_replays=3)
    assert (end.how, end.tries) == (PointerHow.IMPOSSIBLE, 1)
    assert instructions(server) == 1


def test_a_stop_during_a_try_ends_it_and_it_does_not_play_again(session_on):
    with FakeSessionServer() as server:
        session = ready(session_on(ready_api(server.url)))
        stopped = threading.Event()
        ends: list[PointerEnd] = []
        thread = threading.Thread(
            target=lambda: ends.append(session.play_pointer("click", None, 30.0, stopped, timeout_retries=4)),
            daemon=True,
        )
        thread.start()
        assert wait_until(lambda: instructions(server) == 1)
        stopped.set()
        thread.join(5)
    assert not thread.is_alive()
    assert (ends[0].how, ends[0].tries) == (PointerHow.STOPPED, 1)
    assert instructions(server) == 1


@pytest.mark.parametrize(
    ("idle_s", "timeout_retries", "idle_replays", "named"),
    [
        (0, 0, 0, "idle_s"),
        (-1.0, 0, 0, "idle_s"),
        (6.0, 0, 0, "idle_s"),
        (True, 0, 0, "idle_s"),
        (None, -1, 0, "timeout_retries"),
        (None, True, 0, "timeout_retries"),
        (None, 0, 1.5, "idle_replays"),
    ],
)
def test_bad_try_rules_are_refused_before_anything_plays(session_on, idle_s, timeout_retries, idle_replays, named):
    with FakeSessionServer() as server:
        session = ready(session_on(ready_api(server.url)))
        with pytest.raises(ValueError, match=named):
            session.play_pointer("click", None, 5.0, threading.Event(), EndRule.RELEASE, idle_s, timeout_retries, idle_replays)
    assert instructions(server) == 0


def test_a_scroll_on_the_release_rule_plays_until_its_timeout_and_reports_its_scrolls(session_on):
    rows = [(0.5, 0.5, 0.0, 0.0, -2.0)] * 3 + [OPEN] * 3
    with FakeSessionServer(on_message=answering(rows)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("Scroll down until Total shows", None, 0.6, threading.Event(), idle_s=0.3)
    assert (end.how, end.presses, end.tries) == (PointerHow.TIMED_OUT, (), 1)
    assert sum(turn.ticks for turn in end.scrolls) < 0


def test_a_window_partly_off_the_display_is_seen_by_its_visible_part(session_on):
    window = WindowInfo(7, "Editor", "Draft", Rect(-50, 40, 500, 300))
    with FakeSessionServer() as server:
        session = ready(session_on(ready_api(server.url), FakeDesktop(windows=(window,))))
        assert session.resolve_view(7) == Rect(0, 40, 450, 300)


def test_a_window_wholly_off_the_display_is_refused(session_on):
    window = WindowInfo(7, "Editor", "Draft", Rect(-900, 40, 500, 300))
    with FakeSessionServer() as server:
        session = ready(session_on(ready_api(server.url), FakeDesktop(windows=(window,))))
        with pytest.raises(Refused, match="is not on the display"):
            session.resolve_view(7)


STILL = [OPEN] * 6
WHEEL = [(0.5, 0.5, 0.0, 0.0, -1.0)] * 6
HELD = [LEFT_DOWN] * 6
CLICK = [OPEN, LEFT_DOWN, LEFT_DOWN, OPEN, OPEN, OPEN]
NONE, COMPLETE, IMPOSSIBLE = StepStatus.NONE, StepStatus.COMPLETE, StepStatus.IMPOSSIBLE


@pytest.mark.parametrize(
    ("steps", "rule", "how", "presses", "scrolled"),
    [
        ([(WHEEL, NONE), (STILL, COMPLETE)], None, PointerHow.COMPLETE, 0, True),
        ([(WHEEL, NONE), (STILL, IMPOSSIBLE)], None, PointerHow.IMPOSSIBLE, 0, True),
        ([(WHEEL, NONE), (STILL, NONE)], None, PointerHow.TIMED_OUT, 0, True),
        ([(WHEEL, NONE), (STILL, COMPLETE)], EndRule.RELEASE, PointerHow.TIMED_OUT, 0, True),
        ([(WHEEL, NONE), (CLICK, NONE), (STILL, COMPLETE)], None, PointerHow.RELEASED, 1, True),
        ([(STILL, COMPLETE), (CLICK, NONE)], None, PointerHow.RELEASED, 1, False),
        ([(STILL, IMPOSSIBLE), (CLICK, NONE)], None, PointerHow.RELEASED, 1, False),
        ([(HELD, COMPLETE), (HELD, COMPLETE), (STILL, NONE)], None, PointerHow.RELEASED, 1, False),
        ([(STILL, NONE), (STILL, COMPLETE)], EndRule.STATUS, PointerHow.COMPLETE, 0, False),
    ],
    ids=[
        "scroll-complete",
        "scroll-impossible",
        "scroll-with-no-status",
        "scroll-on-the-release-rule",
        "scroll-then-click",
        "complete-before-a-click",
        "impossible-before-a-click",
        "complete-during-a-drag",
        "hover-on-the-status-rule",
    ],
)
def test_the_gesture_decides_what_ends_the_play(session_on, steps, rule, how, presses, scrolled):
    with FakeSessionServer(on_message=answering_in_turn(steps)) as server:
        session = ready(session_on(ready_api(server.url)))
        end = session.play_pointer("play", None, 1.5, threading.Event(), rule)
    assert (end.how, len(end.presses), bool(end.scrolls)) == (how, presses, scrolled)
