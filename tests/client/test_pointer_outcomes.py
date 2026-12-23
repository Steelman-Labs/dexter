from threading import Event

import pytest

from dexter_client import BatchStatus, Change, Pointer, PointerFailed, Type, open_session
from dexter_client.actions import Controls
from dexter_client.errors import SessionEnded, pointer_outcome
from dexter_client.player import Player
from tests.client.fake_adapter import FakeAdapter
from tests.client.fake_desktop import FakeDesktop
from tests.client.fake_thin import FakeThin
from tests.client.test_player import typed, waited
from vla_client.screen import MouseButton, ScreenPoint
from vla_client.session import EndRule, Phase, PointerEnd, PointerHow, Press, SessionState, WheelTurn

PRESS = Press(ScreenPoint(40, 50), MouseButton.LEFT)
TURN = WheelTurn(ScreenPoint(40, 50), -3)


@pytest.fixture
def thin():
    made = FakeThin(FakeDesktop(), [])
    made.set_state(SessionState(Phase.READY))
    return made


def ended(thin: FakeThin, how: PointerHow, presses: tuple[Press, ...], scrolls: tuple[WheelTurn, ...] = ()) -> FakeThin:
    thin.ends_with = how
    thin.end_presses = presses
    thin.end_scrolls = scrolls
    return thin


@pytest.mark.parametrize(
    ("how", "presses", "scrolls", "end"),
    [
        (PointerHow.IMPOSSIBLE, (), (), EndRule.STATUS),
        (PointerHow.IMPOSSIBLE, (PRESS,), (), EndRule.STATUS),
        (PointerHow.TIMED_OUT, (), (), EndRule.RELEASE),
        (PointerHow.TIMED_OUT, (PRESS,), (), EndRule.RELEASE),
        (PointerHow.TIMED_OUT, (PRESS,), (TURN,), EndRule.RELEASE),
        (PointerHow.TIMED_OUT, (PRESS,), (), EndRule.STATUS),
        (PointerHow.TIMED_OUT, (), (TURN,), EndRule.STATUS),
        (PointerHow.COMPLETE, (), (), EndRule.STATUS),
    ],
    ids=[
        "impossible",
        "impossible-after-a-press",
        "release-rule-timeout-with-no-input",
        "release-rule-timeout-with-a-button-held",
        "release-rule-timeout-with-a-held-button-and-a-scroll",
        "status-rule-timeout-after-a-press",
        "status-rule-timeout-after-a-scroll",
        "complete-with-no-input",
    ],
)
def test_a_pointer_that_did_not_do_its_job_fails_with_its_end(thin, how, presses, scrolls, end):
    ended(thin, how, presses, scrolls)
    with pytest.raises(PointerFailed) as failed:
        Pointer("Click Save", 7, end=end).run(Controls(thin, thin.desktop), Event())
    assert failed.value.end.how is how
    assert failed.value.end.presses == presses


@pytest.mark.parametrize(
    ("how", "presses", "scrolls", "end"),
    [
        (PointerHow.RELEASED, (PRESS,), (), EndRule.RELEASE),
        (PointerHow.COMPLETE, (PRESS,), (), EndRule.STATUS),
        (PointerHow.COMPLETE, (), (TURN,), EndRule.STATUS),
        (PointerHow.TIMED_OUT, (), (TURN,), EndRule.RELEASE),
        (PointerHow.TIMED_OUT, (), (TURN,), None),
        (PointerHow.COMPLETE, (), (TURN,), None),
        (PointerHow.STOPPED, (), (), EndRule.RELEASE),
    ],
    ids=["released", "complete-after-a-press", "complete-after-a-scroll", "release-rule-scroll", "default-scroll-timeout", "default-scroll-complete", "stopped"],
)
def test_a_pointer_that_did_its_job_or_was_stopped_returns_its_end(thin, how, presses, scrolls, end):
    ended(thin, how, presses, scrolls)
    played = Pointer("Click Save", 7, end=end).run(Controls(thin, thin.desktop), Event())
    assert (played.how, played.presses, played.scrolls) == (how, presses, scrolls)


@pytest.mark.parametrize("how", [PointerHow.COMPLETE, PointerHow.TIMED_OUT])
def test_a_hover_that_ends_with_no_input_returns_its_end(thin, how):
    ended(thin, how, ())
    end = Pointer("Hover over the Help menu", 7, needs_input=False).run(Controls(thin, thin.desktop), Event())
    assert end.how is how


def test_a_hover_still_fails_when_the_model_finds_the_target_impossible(thin):
    ended(thin, PointerHow.IMPOSSIBLE, ())
    with pytest.raises(PointerFailed):
        Pointer("Hover over the Help menu", 7, needs_input=False).run(Controls(thin, thin.desktop), Event())


def test_the_try_rules_reach_the_session(thin):
    Pointer("Click Save", 7, 9, idle_s=2.0, timeout_retries=1, idle_replays=3).run(Controls(thin, thin.desktop), Event())
    assert thin.tries_rules == [(2.0, 1, 3)]


@pytest.mark.parametrize(
    ("kwargs", "named"),
    [
        ({"idle_s": 0}, "idle_s"),
        ({"idle_s": 20.0}, "idle_s"),
        ({"timeout_retries": -1}, "timeout_retries"),
        ({"idle_replays": 1.5}, "idle_replays"),
        ({"needs_input": 1}, "needs_input"),
        ({"needs_input": False, "idle_s": 1.0}, "needs_input"),
        ({"needs_input": False, "timeout_retries": 1}, "needs_input"),
    ],
)
def test_bad_pointer_rules_are_refused_when_the_action_is_made(kwargs, named):
    with pytest.raises((ValueError, TypeError), match=named):
        Pointer("Click Save", 7, **kwargs)


def test_a_failed_pointer_holds_the_batch_and_the_steps_after_it_wait(thin):
    ended(thin, PointerHow.IMPOSSIBLE, ())
    player = Player(Controls(thin, thin.desktop), SessionEnded, lambda error: None, settle_s=0)
    try:
        batch = player.submit([Pointer("Click the search field", 7, id="p1"), Type("query", id="t1")])
        result = waited(batch)
        assert result.status is BatchStatus.HELD
        assert result.held.id == "p1"
        assert isinstance(result.held.error, PointerFailed)
        assert typed(thin) == []
        assert player.pointers_played() == 1
        batch.edit(Change(), stop=True)
    finally:
        player.shutdown(5)


def test_a_single_pointer_call_raises_the_failure_with_its_end(thin_factory, local_address):
    adapter = FakeAdapter()
    thin_factory.order = adapter.order
    session = open_session(adapter, local_address)
    try:
        thin_factory.made[-1].ready()
        thin_factory.made[-1].ends_with = PointerHow.IMPOSSIBLE
        with pytest.raises(PointerFailed) as failed:
            session.pointer("Click Save", 7, end=EndRule.STATUS)
        assert failed.value.end.how is PointerHow.IMPOSSIBLE
        assert thin_factory.made[-1].tries_rules == [(None, 0, 0)]
    finally:
        session.close()


def test_the_outcome_names_each_press_and_the_net_scroll():
    end = PointerEnd(
        PointerHow.COMPLETE,
        2.5,
        (PRESS, Press(ScreenPoint(7, 8), MouseButton.RIGHT)),
        (WheelTurn(ScreenPoint(1, 2), -2), WheelTurn(ScreenPoint(1, 3), -1)),
        tries=2,
    )
    assert pointer_outcome(end) == (
        "complete after 2.5 s over 2 tries, left press at screen point (40, 50), right press at screen point (7, 8), "
        "3 scroll ticks down at screen point (1, 2)"
    )
    idle = PointerEnd(PointerHow.TIMED_OUT, 1.0, (), (), 1)
    assert str(PointerFailed(idle)) == "the pointer did not do its job: timed out after 1 s, no press and no scroll"
