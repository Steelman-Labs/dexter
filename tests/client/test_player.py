import threading
import time

import pytest

from dexter_client.actions import (
    Action,
    Change,
    Click,
    Controls,
    Drag,
    Key,
    Pointer,
    Scroll,
    Step,
    Type,
    Wait,
)
from dexter_client.errors import BatchEnded, BatchHeld, SessionBusy, SessionEnded
from dexter_client.events import (
    BatchStatus,
    CaptureRestarted,
    Ended,
    Refusal,
    RefusalReason,
    StateChanged,
    StepEnded,
    StepsNotPlayed,
    StepStatus,
)
from dexter_client.permissions import Permission, PermissionMissing
from dexter_client.player import Lineup, Player, merge
from tests.client.fake_desktop import FakeDesktop
from tests.client.fake_helpers import wait_until
from tests.client.fake_thin import FakeThin
from vla_client.screen import CaptureRestart, ScreenPoint
from vla_client.session import EndRule, Phase, PointerHow, Refused, SessionState


@pytest.fixture
def desktop() -> FakeDesktop:
    return FakeDesktop()


@pytest.fixture
def thin(desktop) -> FakeThin:
    return FakeThin(desktop, [])


@pytest.fixture
def player(thin, desktop):
    ended: list[Exception] = []
    made = Player(Controls(thin, desktop), SessionEnded, ended.append, settle_s=0)
    yield made, ended
    made.shutdown(5)


def waited(batch, timeout_s: float = 5.0):
    answer = []
    thread = threading.Thread(target=lambda: answer.append(batch.wait()), daemon=True)
    thread.start()
    thread.join(timeout_s)
    assert not thread.is_alive(), "wait() never returned"
    return answer[0]


def typed(thin: FakeThin) -> list[str]:
    return [call for call in thin.calls if call.startswith("type:")]


def test_local_steps_play_before_ready_and_a_pointer_waits_for_ready(thin, player):
    made, _ = player
    batch = made.submit([Type("a"), Pointer("Click Save", 1), Type("b")])
    assert wait_until(lambda: typed(thin) == ["type:a"])
    time.sleep(0.2)
    assert typed(thin) == ["type:a"]
    assert not [call for call in thin.calls if call.startswith("pointer:")]
    thin.ready()
    result = waited(batch)
    assert result.status is BatchStatus.COMPLETE
    assert typed(thin) == ["type:a", "type:b"]
    assert [step_result.id for step_result in result.results] == ["s1", "s2", "s3"]
    assert all(step_result.status is StepStatus.DONE for step_result in result.results)
    assert result.results[1].value.how is PointerHow.RELEASED


def test_ids_are_assigned_unless_the_caller_gives_one(thin, player):
    thin.ready()
    made, _ = player
    first = waited(made.submit([Type("a", id="mine"), Type("b")]))
    assert [r.id for r in first.results] == ["mine", "s2"]
    second = waited(made.submit([Type("c")]))
    assert [r.id for r in second.results] == ["s3"]


def test_an_id_that_is_taken_is_refused_before_anything_changes(thin, player):
    made, _ = player
    thin.ready()
    waited(made.submit([Type("a", id="s1")]))
    with pytest.raises(ValueError, match="s1"):
        made.submit([Type("b"), Type("c", id="s1")])
    with pytest.raises(ValueError, match="same id"):
        made.submit([Type("b", id="x"), Type("c", id="x")])
    with pytest.raises(TypeError, match="Action"):
        made.submit([Type("b"), "not an action"])
    with pytest.raises(ValueError, match="at least one"):
        made.submit([])
    assert typed(thin) == ["type:a"]
    assert made.active() is False


def test_a_generated_id_never_collides_with_a_given_one(thin, player):
    made, _ = player
    thin.ready()
    result = waited(made.submit([Type("a", id="s2"), Type("b"), Type("c")]))
    ids = [r.id for r in result.results]
    assert len(set(ids)) == 3
    assert "s2" in ids


def test_stop_stops_the_pointer_and_drops_the_queue_before_the_change(thin, player):
    thin.ready()
    thin.block_play = True
    made, _ = player
    batch = made.submit([Pointer("Drag it", 1), Type("b")])
    assert thin.play_started.wait(5)
    result = batch.edit(Change(set=(Type("c", id="s9"),)), stop=True)
    assert [step.id for step in result.queue] == ["s9"]
    final = waited(batch)
    assert typed(thin) == ["type:c"]
    assert final.status is BatchStatus.STOPPED
    assert final.results[0].value.how is PointerHow.STOPPED


def test_a_stop_with_nothing_else_cancels_the_batch_and_names_the_dropped_steps(thin, player):
    thin.ready()
    thin.block_play = True
    made, _ = player
    batch = made.submit([Pointer("Drag it", 1), Type("b"), Type("c")])
    assert thin.play_started.wait(5)
    batch.edit(Change(), stop=True)
    final = waited(batch)
    assert final.status is BatchStatus.STOPPED
    assert [step.id for step in final.pending] == ["s2", "s3"]
    assert typed(thin) == []


def test_a_step_that_fails_after_a_stop_does_not_hold(thin, player):
    thin.ready()
    thin.block_play = True
    thin.stop_error = RuntimeError("stopped mid drag")
    made, _ = player
    batch = made.submit([Pointer("Drag it", 1)])
    assert thin.play_started.wait(5)
    batch.edit(Change(), stop=True)
    final = waited(batch)
    assert final.status is BatchStatus.STOPPED
    assert final.held is None
    assert final.results[0].status is StepStatus.STOPPED
    assert str(final.results[0].error) == "stopped mid drag"


def test_a_failed_step_holds_the_batch_and_wait_returns_the_failure_and_the_pending_steps(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer for 10 s")
    made, _ = player
    batch = made.submit([Type("a"), Pointer("Click", 1), Type("later")])
    result = waited(batch)
    assert result.status is BatchStatus.HELD
    assert result.held.id == "s2"
    assert str(result.held.error) == "no answer for 10 s"
    assert [step.id for step in result.pending] == ["s3"]
    assert typed(thin) == ["type:a"]
    assert made.active() is False


def test_a_held_batch_never_retries_on_its_own_and_an_empty_edit_keeps_the_hold(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer")
    made, _ = player
    batch = made.submit([Pointer("Click", 1), Type("later")])
    waited(batch)
    batch.edit(Change())
    assert batch.progress().status is BatchStatus.HELD
    thin.pointer_error = None
    assert wait_until(lambda: False, 0.2) is False
    assert thin.calls.count("pointer:Click:1:15") == 1
    assert typed(thin) == []


def test_an_edit_that_keeps_the_hold_is_refused_on_a_held_batch_and_changes_nothing(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer")
    made, _ = player
    batch = made.submit([Pointer("Click", 1), Type("later")])
    waited(batch)
    with pytest.raises(BatchHeld, match="held at s1"):
        batch.edit(Change(set=(Type("more", id="s9"),)), keep_hold=True)
    progress = batch.progress()
    assert progress.status is BatchStatus.HELD
    assert [step.id for step in progress.pending] == ["s2"]
    thin.pointer_error = None
    assert wait_until(lambda: False, 0.2) is False
    assert typed(thin) == []


def test_an_edit_that_keeps_the_hold_applies_while_the_batch_runs(thin, player):
    thin.ready()
    thin.block_play = True
    made, _ = player
    batch = made.submit([Pointer("Drag it", 1)])
    assert thin.play_started.wait(5)
    result = batch.edit(Change(set=(Type("next", id="s9"),)), keep_hold=True)
    assert [step.id for step in result.queue] == ["s9"]
    assert batch.progress().status is BatchStatus.RUNNING
    batch.edit(Change(), stop=True)


def test_a_failed_step_is_replaced_by_its_id_and_the_rest_plays(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer")
    made, _ = player
    batch = made.submit([Type("a"), Pointer("Click", 1), Type("later")])
    waited(batch)
    thin.pointer_error = None
    batch.edit(Change(set=(Pointer("Click again", 1, id="s2"),)))
    final = waited(batch)
    assert final.status is BatchStatus.COMPLETE
    assert "pointer:Click again:1:15" in thin.calls
    assert typed(thin) == ["type:a", "type:later"]
    assert [r.status for r in final.results] == [StepStatus.DONE, StepStatus.FAILED, StepStatus.DONE, StepStatus.DONE]


def test_a_removed_failed_step_lets_the_rest_play(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer")
    made, _ = player
    batch = made.submit([Pointer("Click", 1), Type("later")])
    waited(batch)
    batch.edit(Change(remove=("s1",)))
    final = waited(batch)
    assert final.status is BatchStatus.COMPLETE
    assert typed(thin) == ["type:later"]
    assert thin.calls.count("pointer:Click:1:15") == 1


def test_an_edit_refuses_ended_and_playing_ids_with_the_reason_and_the_new_id_applies(thin, player):
    thin.ready()
    made, _ = player
    waited(made.submit([Type("a")]))
    thin.block_play = True
    batch = made.submit([Pointer("Drag", 1, id="long")])
    assert thin.play_started.wait(5)
    result = batch.edit(
        Change(set=(Type("again", id="s1"), Type("c", id="s7")), remove=("s1", "long")),
    )
    assert set(result.refused) == {
        Refusal("remove", "s1", RefusalReason.ENDED),
        Refusal("set", "s1", RefusalReason.ENDED),
        Refusal("remove", "long", RefusalReason.PLAYING),
    }
    assert [step.id for step in result.queue] == ["s7"]
    batch.edit(Change(), stop=True)
    final = waited(batch)
    assert [r.id for r in final.results] == ["long"]


def test_an_edit_is_checked_whole_before_it_changes_or_stops_anything(thin, player):
    thin.ready()
    thin.block_play = True
    made, _ = player
    batch = made.submit([Pointer("Drag it", 1), Type("b")])
    assert thin.play_started.wait(5)
    with pytest.raises(ValueError, match="nope"):
        batch.edit(Change(set=(Type("c", id="s5"),), remove=("nope",)), stop=True)
    assert [step.id for step in batch.progress().pending] == ["s2"]
    assert batch.progress().status is BatchStatus.RUNNING
    assert thin.state().phase is Phase.READY
    batch.edit(Change(), stop=True)
    waited(batch)


def test_a_second_submission_or_direct_input_during_a_running_or_held_batch_is_refused(thin, player):
    thin.ready()
    thin.block_play = True
    made, _ = player
    batch = made.submit([Pointer("Drag it", 1)])
    assert thin.play_started.wait(5)
    with pytest.raises(SessionBusy):
        made.submit([Type("x")])
    batch.edit(Change(), stop=True)
    waited(batch)
    thin.block_play = False
    thin.pointer_error = RuntimeError("fails")
    held = made.submit([Pointer("Click", 1)])
    assert waited(held).status is BatchStatus.HELD
    with pytest.raises(SessionBusy):
        made.submit([Type("x")])
    held.edit(Change(), stop=True)
    waited(made.submit([Type("after")]))
    assert typed(thin) == ["type:after"]


def test_an_edit_on_a_finished_batch_is_refused(thin, player):
    thin.ready()
    made, _ = player
    batch = made.submit([Type("a")])
    waited(batch)
    with pytest.raises(BatchEnded):
        batch.edit(Change(set=(Type("b", id="s9"),)))


def test_every_waiting_caller_gets_the_result_when_execution_ends(thin, player):
    thin.ready()
    thin.block_play = True
    made, _ = player
    batch = made.submit([Pointer("Drag it", 1), Type("b")])
    assert thin.play_started.wait(5)
    answers: list = []
    threads = [threading.Thread(target=lambda: answers.append(batch.wait()), daemon=True) for _ in range(4)]
    for thread in threads:
        thread.start()
    made.halt(SessionEnded(SessionState(Phase.FAILED, "lost")))
    for thread in threads:
        thread.join(5)
    assert len(answers) == 4
    assert {answer.status for answer in answers} == {BatchStatus.ENDED}


def test_a_pointer_in_the_local_phase_fails_and_holds_the_batch(thin, player):
    made, _ = player
    thin.set_state(SessionState(Phase.LOCAL, "the pointer model is unavailable: no worker"))
    batch = made.submit([Pointer("Click Save", 1), Type("a")])
    assert wait_until(lambda: batch.progress().status is BatchStatus.HELD)
    held = batch.progress().held
    assert held.id == "s1"
    assert isinstance(held.error, Refused)
    assert typed(thin) == []


def test_a_session_that_ends_before_ready_reports_the_steps_that_never_ran(thin, player):
    made, ended = player
    batch = made.submit([Pointer("Click Save", 1), Type("a")])
    thin.set_state(SessionState(Phase.FAILED, "no worker"))
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert isinstance(final.error, SessionEnded)
    assert final.error.state.detail == "no worker"
    assert [step.id for step in final.pending] == ["s1", "s2"]
    assert wait_until(lambda: len(ended) == 1)
    events = made.take_report(thin.state()).events
    assert StepsNotPlayed(("s1", "s2")) in events
    assert StateChanged(SessionState(Phase.FAILED, "no worker")) in events
    assert not [call for call in thin.calls if call.startswith(("pointer:", "type:"))]


def test_a_batch_that_finished_before_the_session_ended_stays_complete(thin, player):
    thin.ready()
    made, _ = player
    batch = made.submit([Type("a")])
    waited(batch)
    made.halt(SessionEnded(SessionState(Phase.FAILED, "lost")))
    assert batch.progress().status is BatchStatus.COMPLETE
    with pytest.raises(SessionEnded):
        made.submit([Type("b")])


def test_a_permission_lost_during_a_drag_ends_the_session_and_discards_the_queue(thin, player, desktop):
    lost = PermissionMissing([Permission.ACCESSIBILITY], "Switch it on.")
    desktop.drag_error = lost
    thin.ready()
    made, ended = player
    batch = made.submit([Drag(ScreenPoint(0, 0), ScreenPoint(100, 0)), Type("after")])
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert final.error is lost
    assert final.results[0].error is lost
    assert final.held is None
    assert [step.id for step in final.pending] == ["s2"]
    assert wait_until(lambda: ended == [lost])
    assert typed(thin) == []
    assert desktop.held_buttons == []


def test_raw_actions_play_in_the_batch_at_screen_points(thin, player, desktop):
    thin.ready()
    made, _ = player
    waited(made.submit([Click(ScreenPoint(10, 20), "right", 2), Type("x"), Scroll(ScreenPoint(30, 40), -3)]))
    assert ("down", "right", 2) in desktop.events
    assert ["type:x", "scroll:-3 at (30, 40)"] == [c for c in thin.calls if c.startswith(("type:", "scroll:"))]


def test_a_pointer_uses_the_end_rule_it_was_given(thin, player):
    thin.ready()
    thin.ends_with = PointerHow.COMPLETE
    made, _ = player
    result = waited(made.submit([Pointer("Click the card", 1, end=EndRule.STATUS)]))
    assert thin.end_rules == [EndRule.STATUS]
    assert result.results[0].value.how is PointerHow.COMPLETE
    assert made.pointers_played() == 1


def test_a_failed_pointer_is_not_counted(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("x")
    made, _ = player
    batch = made.submit([Pointer("Click", 1)])
    waited(batch)
    batch.edit(Change(), stop=True)
    assert made.pointers_played() == 0


def test_the_session_is_kept_alive_before_each_action(thin, player):
    thin.ready()
    made, _ = player
    waited(made.submit([Type("a"), Type("b")]))
    assert thin.keepalives == 2


def test_the_report_names_the_active_step_the_queue_the_held_step_and_the_new_events_once(thin, player):
    made, _ = player
    thin.ready()
    thin.block_play = True
    batch = made.submit([Pointer("Drag it", 1), Type("b")])
    assert thin.play_started.wait(5)
    report = made.take_report(thin.state())
    assert report.active.step.id == "s1"
    assert report.active.seconds >= 0
    assert report.pending == ("s2",)
    assert report.held is None
    assert StateChanged(SessionState(Phase.READY, model="default-model")) in report.events
    assert made.take_report(thin.state()).events == ()
    assert not hasattr(report, "frame")
    batch.edit(Change(), stop=True)
    waited(batch)
    events = made.take_report(thin.state()).events
    assert any(isinstance(event, StepEnded) and event.result.id == "s1" for event in events)


def test_a_held_step_shows_in_the_report_and_its_end_in_the_events(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer")
    made, _ = player
    batch = made.submit([Pointer("Click", 1), Type("later")])
    waited(batch)
    report = made.take_report(thin.state())
    assert report.held.id == "s1"
    assert report.pending == ("s1", "s2")
    failed = [e for e in report.events if isinstance(e, StepEnded) and e.result.status is StepStatus.FAILED]
    assert len(failed) == 1
    batch.edit(Change(), stop=True)


def test_session_news_is_reported_once_and_a_restart_of_the_capture_too(thin, player):
    made, _ = player
    thin.ready()
    made.wait_events(0)
    made.take_report(thin.state())
    thin.set_state(SessionState(Phase.RECONNECTING, "attempt 1"))
    made.wait_events(2)
    events = made.take_report(thin.state()).events
    assert events == (StateChanged(SessionState(Phase.RECONNECTING, "attempt 1")),)
    restart = CaptureRestart("stream ended", 0.4, True)
    thin.restarts.append(restart)
    made.wait_events(2)
    assert made.take_report(thin.state()).events == (CaptureRestarted(restart),)


def test_wait_events_returns_early_when_news_comes_and_at_the_limit_when_none_does(thin, player):
    made, _ = player
    thin.ready()
    made.wait_events(0)
    made.take_report(thin.state())
    assert made.wait_events(0.1) is None
    with pytest.raises(ValueError, match="wait_s"):
        made.wait_events(-1)
    with pytest.raises(ValueError, match="wait_s"):
        made.wait_events(21)


def test_a_halt_discards_the_queue_stops_the_active_action_and_reports_it(thin, player):
    thin.ready()
    thin.block_play = True
    made, ended = player
    batch = made.submit([Pointer("Drag it", 1), Type("after")])
    assert thin.play_started.wait(5)
    error = SessionEnded(SessionState(Phase.CLOSED, "the user took control"))
    made.halt(error)
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert final.error is error
    assert typed(thin) == []
    events = made.take_report(thin.state()).events
    assert StepsNotPlayed(("s2",)) in events
    assert Ended(error) in events
    assert made.active() is False
    assert ended == []


def test_the_player_counts_a_batch_as_active_while_a_step_plays_or_steps_wait_to_play(thin, player):
    thin.ready()
    made, _ = player
    assert made.active() is False
    batch = made.submit([Wait(10), Type("a")])
    assert wait_until(made.active)
    batch.edit(Change(), stop=True)
    waited(batch)
    assert made.active() is False


def test_a_pointer_that_waits_for_the_opening_is_not_active(thin, player):
    made, _ = player
    made.submit([Pointer("Click Save", 1), Type("a")])
    assert made.active() is False
    made.halt(SessionEnded(SessionState(Phase.CLOSED)))


def test_the_queue_can_be_edited_while_the_session_opens(thin, player):
    made, _ = player
    batch = made.submit([Pointer("Click Save", 1), Type("a"), Type("b")])
    result = batch.edit(Change(set=(Type("B", id="s3"),), remove=("s2",)))
    assert [step.id for step in result.queue] == ["s1", "s3"]
    assert typed(thin) == []
    thin.ready()
    final = waited(batch)
    assert typed(thin) == ["type:B"]
    assert [r.id for r in final.results] == ["s1", "s3"]


def test_a_gap_between_two_steps_counts_as_active_for_takeover(thin, desktop):
    made = Player(Controls(thin, desktop), SessionEnded, lambda error: None)
    thin.ready()
    made.wait_events(0)
    made.shutdown(5)
    assert made.active() is False
    with made.cond:
        made.queue.append(Step("next", Type("a")))
    assert made.active() is True
    with made.cond:
        made.held = object()
    assert made.active() is False


def step(step_id: str, text: str | None = None) -> Step:
    return Step(step_id, Type(text or step_id))


def ids(steps: list[Step]) -> list[str]:
    return [s.id for s in steps]


def change(*actions: Action, remove: tuple[str, ...] = ()) -> Change:
    return Change(set=actions, remove=remove)


def test_new_ids_go_after_the_queue():
    queue, refused = merge(Lineup((step("a"), step("b")), None, ()), change(Type("c", id="c"), Type("d", id="d")))
    assert ["a", "b", "c", "d"] == ids(queue)
    assert refused == []


def test_a_queued_id_is_rewritten_in_place_and_new_ids_listed_with_it_follow_it():
    lineup = Lineup((step("a"), step("b"), step("c")), None, ())
    queue, _ = merge(lineup, change(Type("x", id="x"), Type("new b", id="b")))
    assert ["a", "x", "b", "c"] == ids(queue)
    assert Type("new b", id="b") == queue[2].action


def test_an_unknown_id_in_remove_is_refused():
    with pytest.raises(ValueError, match="nope"):
        merge(Lineup((step("a"),), None, ()), Change(remove=("nope",)))


LONG_SETTLE_S = 30.0


@pytest.fixture
def settling(thin, desktop):
    made = Player(Controls(thin, desktop), SessionEnded, lambda error: None, settle_s=LONG_SETTLE_S)
    yield made
    made.shutdown(5)


def test_an_input_step_ends_only_after_the_screen_had_time_to_react(thin, settling):
    batch = settling.submit([Type("a"), Type("b")])
    thin.ready()
    assert wait_until(lambda: typed(thin) == ["type:a"])

    progress = batch.progress()

    assert progress.results == ()
    assert progress.active.step.id == "s1"
    assert typed(thin) == ["type:a"]


def test_a_stop_during_the_pause_ends_at_once_and_the_step_counts_as_done(thin, settling):
    batch = settling.submit([Type("a"), Type("b")])
    thin.ready()
    assert wait_until(lambda: typed(thin) == ["type:a"])

    batch.edit(Change(), stop=True)
    result = waited(batch, timeout_s=5.0)

    assert [(r.id, r.status) for r in result.results] == [("s1", StepStatus.DONE)]
    assert typed(thin) == ["type:a"]


@pytest.mark.parametrize(("how", "settles"), [(PointerHow.COMPLETE, False), (PointerHow.RELEASED, True)])
def test_a_pointer_pauses_after_it_unless_the_model_saw_it_complete(thin, settling, how, settles):
    thin.ends_with = how
    batch = settling.submit([Pointer("Click Save", 1), Type("b")])
    thin.ready()

    reached_next = wait_until(lambda: typed(thin) == ["type:b"], timeout_s=1.0)

    assert reached_next is not settles
    batch.edit(Change(), stop=True)
    waited(batch)


def test_a_wait_step_has_no_pause_after_it(thin, settling):
    batch = settling.submit([Wait(0)])
    thin.ready()

    result = waited(batch, timeout_s=5.0)

    assert result.status is BatchStatus.COMPLETE


def test_a_pause_lets_the_playing_step_end_and_starts_no_other_until_resumed(thin, player):
    made, _ = player
    batch = made.submit([Wait(0.3), Type("b")])
    assert wait_until(lambda: made.take_report(thin.state()).active is not None)
    made.pause("the user typing")
    assert wait_until(lambda: [r.id for r in batch.progress().results] == ["s1"])
    time.sleep(0.2)
    assert typed(thin) == []
    report = made.take_report(thin.state())
    assert report.paused_for == ("the user typing",)
    assert report.pending == ("s2",)
    assert made.active() is False
    made.resume("the user typing")
    assert waited(batch).status is BatchStatus.COMPLETE
    assert typed(thin) == ["type:b"]
    assert made.take_report(thin.state()).paused_for == ()


def test_a_batch_plays_only_when_every_pause_reason_is_resumed(thin, player):
    made, _ = player
    made.pause("the user typing")
    made.pause("a question")
    made.pause("a question")
    batch = made.submit([Type("a")])
    made.resume("a question")
    time.sleep(0.2)
    assert typed(thin) == []
    assert made.take_report(thin.state()).paused_for == ("the user typing",)
    made.resume("the user typing")
    assert waited(batch).status is BatchStatus.COMPLETE
    assert typed(thin) == ["type:a"]


def test_a_stop_during_a_pause_drops_the_queue_and_the_pause_stays(thin, player):
    made, _ = player
    made.pause("a question")
    batch = made.submit([Type("a"), Type("b")])
    batch.edit(Change(), stop=True)
    final = waited(batch)
    assert final.status is BatchStatus.STOPPED
    assert [step.id for step in final.pending] == ["s1", "s2"]
    assert made.take_report(thin.state()).paused_for == ("a question",)
    assert typed(thin) == []


@pytest.mark.parametrize("reason", ["", "  ", None, 3])
def test_a_pause_reason_must_be_a_non_empty_string(player, reason):
    made, _ = player
    with pytest.raises(ValueError, match="pause reason"):
        made.pause(reason)
    with pytest.raises(ValueError, match="pause reason"):
        made.resume(reason)


def test_a_step_result_counts_how_often_that_id_failed(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer")
    made, _ = player
    batch = made.submit([Pointer("Click", 1, id="p"), Type("later")])
    assert waited(batch).held.failures == 1
    batch.edit(Change(set=(Pointer("Click", 1, id="p"),)))
    assert wait_until(lambda: len(batch.progress().results) == 2)
    assert batch.progress().held.failures == 2
    thin.pointer_error = None
    batch.edit(Change(set=(Pointer("Click", 1, id="p"),)))
    final = waited(batch)
    assert final.status is BatchStatus.COMPLETE
    assert [(r.id, r.status, r.failures) for r in final.results] == [
        ("p", StepStatus.FAILED, 1),
        ("p", StepStatus.FAILED, 2),
        ("p", StepStatus.DONE, 2),
        ("s2", StepStatus.DONE, 0),
    ]


def test_a_batch_with_an_unknown_key_is_refused_before_anything_plays(thin, player):
    made, _ = player
    with pytest.raises(ValueError, match="unknown key"):
        made.submit([Type("a"), Key(["cmd", "notakey"])])
    time.sleep(0.1)
    assert typed(thin) == []
    assert made.take_report(thin.state()).pending == ()


def test_an_edit_with_an_unknown_key_changes_nothing(thin, player):
    thin.ready()
    thin.pointer_error = RuntimeError("no answer")
    made, _ = player
    batch = made.submit([Pointer("Click", 1), Type("later")])
    waited(batch)
    with pytest.raises(ValueError, match="unknown key"):
        batch.edit(Change(set=(Key(["notakey"], id="k"),)))
    assert batch.progress().status is BatchStatus.HELD
    assert [step.id for step in batch.progress().pending] == ["s2"]
    batch.edit(Change(), stop=True)


def test_a_traced_player_refuses_an_edit_with_an_id_that_cannot_name_a_folder(thin, desktop, tmp_path):
    made = Player(Controls(thin, desktop), SessionEnded, lambda error: None, settle_s=0, trace_dir=tmp_path)
    try:
        thin.ready()
        thin.pointer_error = RuntimeError("no answer")
        batch = made.submit([Pointer("Click", 1, id="p")])
        waited(batch)
        with pytest.raises(ValueError, match="cannot name a trace folder"):
            batch.edit(Change(set=(Type("x", id="../x"),)))
        assert batch.progress().status is BatchStatus.HELD
        batch.edit(Change(), stop=True)
    finally:
        made.shutdown(5)
