import ast
import importlib.metadata
import subprocess
import sys
import threading
from pathlib import Path

import httpx
import pytest

import dexter_client
import dexter_client.session as session_module
from dexter_client import (
    BatchStatus,
    Change,
    Click,
    Drag,
    Ended,
    Key,
    KeyRefused,
    Move,
    NotReady,
    OpenUrl,
    Permission,
    PermissionMissing,
    Pointer,
    ScreenBusy,
    ServerAddress,
    SessionBusy,
    SessionEnded,
    SessionError,
    SessionHolder,
    StaleFrame,
    StepsNotPlayed,
    StepStatus,
    TakeoverLost,
    Type,
    UserTookControl,
    Wait,
    connect,
    open_session,
)
from dexter_client.permissions import ensure_permissions
from dexter_client.session import wait_ready
from tests.client.fake_adapter import FakeAdapter
from tests.client.fake_desktop import DISPLAY, FakeDesktop
from tests.client.fake_helpers import FakeClock, wait_until
from tests.client.fake_permissions_flow import FakePermissions
from tests.client.fake_thin import FakeThin
from vla_client.config import QUEUE_WAIT_S
from vla_client.screen import ScreenPoint, WindowInfo
from vla_client.session import (
    Address,
    FixedEndpoint,
    HostedApi,
    LinkLoss,
    NoServer,
    Phase,
    PointerEnd,
    PointerHow,
    Refused,
    SessionState,
    ThinSession,
)
from vla_client.session import KeyRefused as ServerKeyRefused
from vla_protocol import Rect

SCREEN_RECORDING = Permission.SCREEN_RECORDING
ACCESSIBILITY = Permission.ACCESSIBILITY
TEARDOWN = ["release_all", "watch_stop", "thin_close", "permissions_exit", "lock_release"]
NOTES = WindowInfo(7, "Notes", "", Rect(10, 20, 600, 400))


def ready_thins(thin_factory) -> None:
    thin_factory.configure = FakeThin.ready


def waited(batch, timeout_s: float = 5.0):
    answer = []
    thread = threading.Thread(target=lambda: answer.append(batch.wait()), daemon=True)
    thread.start()
    thread.join(timeout_s)
    assert not thread.is_alive(), "wait() never returned"
    return answer[0]


@pytest.fixture
def ready(thin_factory):
    ready_thins(thin_factory)


@pytest.fixture
def opened(fake_adapter, thin_factory, local_address, ready):
    session = open_session(fake_adapter, local_address)
    yield session
    session.close()


def after_open(adapter: FakeAdapter) -> list[str]:
    return adapter.order[adapter.order.index("thin_open") + 1 :]


class Prompt:
    def __init__(self, answer: bool, permissions: FakePermissions | None = None, grant: Permission | None = None):
        self.answer = answer
        self.permissions = permissions
        self.grant = grant
        self.asked: list[Permission] = []

    def __call__(self, permission: Permission) -> bool:
        self.asked.append(permission)
        if self.permissions is not None and self.grant is not None:
            self.permissions.switch_on(self.grant)
        return self.answer


def test_nothing_missing_requests_and_prompts_nothing():
    permissions = FakePermissions()
    prompt = Prompt(True)
    ensure_permissions(permissions, prompt)
    assert permissions.requests == []
    assert prompt.asked == []


def test_one_grant_that_covers_two_permissions_gives_one_native_request_and_no_prompt():
    permissions = FakePermissions(
        {SCREEN_RECORDING, ACCESSIBILITY}, covers={SCREEN_RECORDING: {ACCESSIBILITY}}, grants_on_request=True
    )
    prompt = Prompt(True)
    ensure_permissions(permissions, prompt)
    assert permissions.requests == [SCREEN_RECORDING]
    assert prompt.asked == []


def test_only_the_missing_permission_is_requested():
    permissions = FakePermissions({ACCESSIBILITY}, grants_on_request=True)
    ensure_permissions(permissions, None)
    assert permissions.requests == [ACCESSIBILITY]


def test_a_denied_request_without_a_prompt_raises_once_with_the_recovery_steps():
    permissions = FakePermissions({SCREEN_RECORDING})
    with pytest.raises(PermissionMissing) as error:
        ensure_permissions(permissions, None)
    assert error.value.missing == (SCREEN_RECORDING,)
    assert error.value.recovery
    assert permissions.requests == [SCREEN_RECORDING]


def test_a_manual_step_shows_the_prompt_once_and_a_grant_after_it_passes():
    permissions = FakePermissions({SCREEN_RECORDING})
    prompt = Prompt(True, permissions, SCREEN_RECORDING)
    ensure_permissions(permissions, prompt)
    assert permissions.requests == [SCREEN_RECORDING]
    assert prompt.asked == [SCREEN_RECORDING]


def test_a_positive_prompt_answer_cannot_bypass_a_failed_recheck():
    permissions = FakePermissions({SCREEN_RECORDING})
    prompt = Prompt(True)
    with pytest.raises(PermissionMissing) as error:
        ensure_permissions(permissions, prompt)
    assert error.value.missing == (SCREEN_RECORDING,)
    assert prompt.asked == [SCREEN_RECORDING]
    assert permissions.requests == [SCREEN_RECORDING]


def test_a_declined_prompt_raises_without_asking_again():
    permissions = FakePermissions({SCREEN_RECORDING, ACCESSIBILITY})
    prompt = Prompt(False)
    with pytest.raises(PermissionMissing) as error:
        ensure_permissions(permissions, prompt)
    assert error.value.missing == (SCREEN_RECORDING, ACCESSIBILITY)
    assert prompt.asked == [SCREEN_RECORDING]
    assert permissions.requests == [SCREEN_RECORDING]


def test_two_manual_steps_are_prompted_one_after_the_other():
    permissions = FakePermissions({SCREEN_RECORDING, ACCESSIBILITY})
    asked: list[Permission] = []

    def prompt(permission: Permission) -> bool:
        asked.append(permission)
        permissions.switch_on(permission)
        return True

    ensure_permissions(permissions, prompt)
    assert asked == [SCREEN_RECORDING, ACCESSIBILITY]
    assert permissions.requests == [SCREEN_RECORDING, ACCESSIBILITY]


@pytest.mark.parametrize("entry", [open_session, connect])
def test_both_entry_points_run_the_permission_flow_before_the_watch(entry, fake_adapter, thin_factory, local_address):
    ready_thins(thin_factory)
    fake_adapter.fake_permissions.off = {SCREEN_RECORDING, ACCESSIBILITY}
    fake_adapter.fake_permissions.grants_on_request = True
    fake_adapter.fake_permissions.covers = {SCREEN_RECORDING: {ACCESSIBILITY}}
    session = entry(fake_adapter, local_address)
    try:
        assert fake_adapter.order[:5] == [
            "lock_acquire",
            "permissions_enter",
            "request SCREEN_RECORDING",
            "watch_start",
            "thin_open",
        ]
    finally:
        session.close()


@pytest.mark.parametrize("entry", [open_session, connect])
def test_both_entry_points_refuse_a_denial_then_open_after_a_retry(entry, fake_adapter, thin_factory, local_address):
    ready_thins(thin_factory)
    fake_adapter.fake_permissions.off = {SCREEN_RECORDING}
    with pytest.raises(PermissionMissing):
        entry(fake_adapter, local_address)
    assert fake_adapter.order == [
        "lock_acquire",
        "permissions_enter",
        "request SCREEN_RECORDING",
        "permissions_exit",
        "lock_release",
    ]
    assert thin_factory.made == []
    fake_adapter.fake_permissions.switch_on(SCREEN_RECORDING)
    entry(fake_adapter, local_address).close()
    assert fake_adapter.fake_permissions.requests == [SCREEN_RECORDING]


def test_the_prompt_callback_reaches_the_flow(fake_adapter, thin_factory, local_address):
    ready_thins(thin_factory)
    fake_adapter.fake_permissions.off = {SCREEN_RECORDING}
    prompt = Prompt(True, fake_adapter.fake_permissions, SCREEN_RECORDING)
    open_session(fake_adapter, local_address, prompt=prompt).close()
    assert prompt.asked == [SCREEN_RECORDING]


def test_opening_takes_the_lock_then_access_then_the_watch_then_the_session(fake_adapter, thin_factory, local_address):
    session = open_session(fake_adapter, local_address)
    assert fake_adapter.order == ["lock_acquire", "permissions_enter", "watch_start", "thin_open"]
    assert thin_factory.calls[0][0] is fake_adapter
    assert thin_factory.calls[0][2] is fake_adapter.fake_desktop
    assert thin_factory.calls[0][3] is fake_adapter.frame_source
    assert thin_factory.calls[0][4] is None
    assert thin_factory.calls[0][5] is LinkLoss.END_SESSION
    session.close()


def test_a_hosted_address_gives_the_session_an_api_client(
    fake_adapter, thin_factory, ready
):
    address = ServerAddress("https://api.example.org", "secret")
    session = open_session(fake_adapter, address)
    api = thin_factory.calls[0][4]
    assert isinstance(api, HostedApi)
    session.close()


HEAD = ["lock_acquire", "permissions_enter"]


@pytest.mark.parametrize(
    ("break_step", "expected"),
    [
        ("lock", []),
        ("permissions", ["lock_acquire", "permissions_enter", "lock_release"]),
        ("flow", [*HEAD, "request ACCESSIBILITY", "permissions_exit", "lock_release"]),
        ("watch", [*HEAD, "watch_start", "release_all", "permissions_exit", "lock_release"]),
        (
            "thin_factory",
            [*HEAD, "watch_start", "release_all", "watch_stop", "permissions_exit", "lock_release"],
        ),
        ("thin_open", [*HEAD, "watch_start", "thin_open", *TEARDOWN]),
    ],
)
def test_a_failure_at_each_opening_step_releases_what_was_acquired_in_order(
    break_step, expected, fake_adapter, thin_factory, local_address, monkeypatch
):
    error = RuntimeError(f"{break_step} broke")
    if break_step == "lock":
        fake_adapter.lock_state.held = True
        error = ScreenBusy(None)
    elif break_step == "permissions":
        fake_adapter.permissions_error = error
    elif break_step == "flow":
        fake_adapter.fake_permissions.off = {ACCESSIBILITY}
        error = PermissionMissing([ACCESSIBILITY], "x")
    elif break_step == "watch":
        fake_adapter.watch_error = error
    elif break_step == "thin_factory":

        def broken(*args):
            raise error

        monkeypatch.setattr(session_module, "make_thin_session", broken)
    else:
        thin_factory.configure = lambda thin: setattr(thin, "open_error", error)
    held_before = fake_adapter.lock_state.held
    with pytest.raises(type(error)):
        open_session(fake_adapter, local_address)
    assert fake_adapter.order == expected
    assert fake_adapter.lock_state.held is held_before
    if break_step == "thin_open":
        assert thin_factory.made[0].close_count == 1


def test_a_second_session_on_the_same_screen_fails_with_screen_busy_and_the_first_still_works(
    fake_adapter, thin_factory, local_address, ready
):
    first = open_session(fake_adapter, local_address)
    other = FakeAdapter(lock_state=fake_adapter.lock_state)
    with pytest.raises(ScreenBusy) as busy:
        open_session(other, local_address)
    assert busy.value.holder.pid == 4242
    assert other.order == []
    first.click(ScreenPoint(1, 2))
    first.close()
    open_session(other, local_address).close()


def test_connect_waits_for_the_server_to_be_ready(fake_adapter, thin_factory, local_address):
    def late(thin: FakeThin) -> None:
        threading.Timer(0.1, thin.ready).start()

    thin_factory.configure = late
    session = connect(fake_adapter, local_address, ready_within_s=5)
    assert session.state().phase is Phase.READY
    assert session.state().model == "default-model"
    session.close()


def test_connect_that_times_out_closes_the_session_and_frees_the_screen(fake_adapter, thin_factory, local_address):
    with pytest.raises(NotReady) as error:
        connect(fake_adapter, local_address, ready_within_s=0.15)
    assert error.value.state.phase is Phase.OPENING
    assert thin_factory.made[0].close_count == 1
    assert fake_adapter.order[-5:] == TEARDOWN
    assert not fake_adapter.lock_state.held


def test_connect_reports_a_session_that_ended_while_it_waited(fake_adapter, thin_factory, local_address):
    thin_factory.configure = lambda thin: thin.set_state(SessionState(Phase.FAILED, "no worker"))
    with pytest.raises(SessionEnded) as error:
        connect(fake_adapter, local_address, ready_within_s=5)
    assert error.value.state.detail == "no worker"
    assert not fake_adapter.lock_state.held


def test_connect_raises_key_refused_when_the_hosted_api_refuses_the_key(fake_adapter, local_address, monkeypatch):
    refusing = httpx.MockTransport(lambda request: httpx.Response(401, json={"detail": "bad key"}))

    def factory(adapter, address, desktop, frames, api, link_loss):
        api.http = httpx.Client(base_url=api.base_url, transport=refusing)
        with pytest.raises(ServerKeyRefused):
            api.models()
        thin = FakeThin(desktop, fake_adapter.order)
        thin.set_state(SessionState(Phase.FAILED, "the API refused the key: bad key"))
        return thin

    monkeypatch.setattr(session_module, "make_thin_session", factory)
    with pytest.raises(KeyRefused, match="bad key"):
        connect(fake_adapter, ServerAddress("https://api.example.org", "old"), ready_within_s=5)
    assert not fake_adapter.lock_state.held


def test_connect_raises_key_refused_when_the_session_server_refuses_the_key(fake_adapter, thin_factory, local_address):
    def refuse(thin):
        thin.failure = KeyRefused("the session key is wrong")
        thin.set_state(SessionState(Phase.FAILED, "the session key is wrong"))

    thin_factory.configure = refuse
    with pytest.raises(KeyRefused, match="the session key is wrong"):
        connect(fake_adapter, local_address, ready_within_s=5)
    assert not fake_adapter.lock_state.held


def test_a_shorter_deadline_ends_on_a_fake_clock_with_not_ready(fake_adapter, thin_factory, local_address):
    session = open_session(fake_adapter, local_address)
    clock = FakeClock()
    with pytest.raises(NotReady, match="2 s"):
        wait_ready(session, 2.0, clock=clock, pause=clock.sleep)
    assert clock.now >= 2.0
    session.close()


def test_a_session_that_turns_ready_as_the_deadline_passes_is_ready_not_timed_out(
    fake_adapter, thin_factory, local_address
):
    session = open_session(fake_adapter, local_address)
    clock = FakeClock()
    deadline = 2.0

    def flip(now: float) -> None:
        if now >= deadline:
            thin_factory.made[0].ready()

    clock.on_read = flip
    wait_ready(session, deadline, clock=clock, pause=clock.sleep)
    assert session.state().phase is Phase.READY
    session.close()


def test_the_default_ready_deadline_is_the_hosted_queue_wait():
    assert dexter_client.DEFAULT_READY_WITHIN_S == QUEUE_WAIT_S == 900.0
    assert dexter_client.DEFAULT_TAKEOVER_S == 1.0


@pytest.mark.parametrize(
    ("single", "action"),
    [
        (lambda s: s.click(ScreenPoint(10, 20), "right", 2), Click(ScreenPoint(10, 20), "right", 2)),
        (lambda s: s.move(ScreenPoint(5, 6)), Move(ScreenPoint(5, 6))),
        (lambda s: s.drag(ScreenPoint(0, 0), ScreenPoint(50, 10)), Drag(ScreenPoint(0, 0), ScreenPoint(50, 10))),
        (lambda s: s.scroll(ScreenPoint(3, 4), -2), dexter_client.Scroll(ScreenPoint(3, 4), -2)),
        (lambda s: s.type_text("hello"), Type("hello")),
        (lambda s: s.press_keys(["cmd", "a"]), Key(["cmd", "a"])),
        (lambda s: s.pointer("Click Save", 7), Pointer("Click Save", 7)),
    ],
)
def test_one_gesture_and_the_same_gesture_in_a_batch_leave_the_same_input_trace(
    single, action, thin_factory, local_address, ready
):
    traces = []
    for run in (single, lambda s: waited(s.submit([action]))):
        adapter = FakeAdapter()
        thin_factory.order = adapter.order
        session = open_session(adapter, local_address)
        run(session)
        session.close()
        traces.append((adapter.fake_desktop.events, thin_factory.made[-1].calls, adapter.order))
    assert traces[0] == traces[1]
    assert traces[0][0] or traces[0][1][1:]


def test_a_pointer_returns_how_the_gesture_ended_and_nothing_from_the_screen(opened, thin_factory):
    end = opened.pointer("Move the slider to 100%", 7)
    assert type(end) is PointerEnd
    assert end.how is PointerHow.RELEASED
    assert thin_factory.made[0].calls == ["open", "pointer:Move the slider to 100%:7:15"]


def test_a_pointer_asked_before_the_server_is_ready_plays_when_it_turns_ready(
    fake_adapter, thin_factory, local_address
):
    session = open_session(fake_adapter, local_address)
    answers = []
    thread = threading.Thread(target=lambda: answers.append(session.pointer("Click", 1)), daemon=True)
    thread.start()
    assert not wait_until(lambda: bool(answers), 0.2)
    thin_factory.made[0].ready()
    thread.join(5)
    assert answers[0].how is PointerHow.RELEASED
    session.close()


def test_a_gesture_stopped_before_it_started_raises_cancelled(fake_adapter, thin_factory, local_address):
    session = open_session(fake_adapter, local_address)
    errors = []

    def gesture() -> None:
        try:
            session.pointer("Click", 1)
        except dexter_client.Cancelled as error:
            errors.append(error)

    thread = threading.Thread(target=gesture, daemon=True)
    thread.start()
    assert wait_until(lambda: session.report(0).pending == ("s1",))
    session.stop()
    thread.join(5)
    assert len(errors) == 1
    session.close()


def test_a_failed_single_gesture_raises_its_error_and_leaves_no_batch_behind(opened, thin_factory):
    thin_factory.made[0].pointer_error = RuntimeError("no answer for 10 s")
    with pytest.raises(RuntimeError, match="no answer for 10 s"):
        opened.pointer("Click", 1)
    thin_factory.made[0].pointer_error = None
    opened.click(ScreenPoint(1, 1))
    assert opened.pointer("Click", 1).how is PointerHow.RELEASED


def test_a_direct_input_cannot_run_next_to_a_batch(opened, thin_factory):
    thin = thin_factory.made[0]
    thin.block_play = True
    batch = opened.submit([Pointer("Drag it", 1)])
    assert thin.play_started.wait(5)
    for busy in (
        lambda: opened.click(ScreenPoint(1, 1)),
        lambda: opened.move(ScreenPoint(1, 1)),
        lambda: opened.drag(ScreenPoint(1, 1), ScreenPoint(2, 2)),
        lambda: opened.scroll(ScreenPoint(1, 1), 1),
        lambda: opened.type_text("x"),
        lambda: opened.press_keys(["a"]),
        lambda: opened.pointer("Click", 1),
        lambda: opened.submit([Type("x")]),
    ):
        with pytest.raises(SessionBusy):
            busy()
    opened.stop()
    assert waited(batch).status is BatchStatus.STOPPED
    opened.click(ScreenPoint(1, 1))


def test_stop_cancels_the_active_action_discards_the_queue_and_keeps_the_session_open(opened, thin_factory):
    thin = thin_factory.made[0]
    thin.block_play = True
    batch = opened.submit([Pointer("Drag it", 1), Type("after")])
    assert thin.play_started.wait(5)
    opened.stop()
    final = waited(batch)
    assert final.status is BatchStatus.STOPPED
    assert [step.id for step in final.pending] == ["s2"]
    assert opened.state().phase is Phase.READY
    assert opened.error is None
    assert not [call for call in thin.calls if call.startswith("type:")]
    opened.stop()


def test_each_pointer_step_traces_into_its_own_folder(fake_adapter, thin_factory, local_address, ready, tmp_path):
    session = open_session(fake_adapter, local_address, trace_dir=tmp_path)
    try:
        session.pointer("Click Save", 1)
        session.submit([Pointer("Click Open", 1, id="open")]).wait()
    finally:
        session.close()
    thin = thin_factory.made[0]
    assert [trace.directory for trace in thin.traces] == [tmp_path / "s1", tmp_path / "open"]


@pytest.mark.parametrize("bad", ["..", "../up", "a/b", ".hidden", "a b"])
def test_a_traced_session_refuses_an_id_that_cannot_name_a_folder(fake_adapter, thin_factory, local_address, ready, tmp_path, bad):
    session = open_session(fake_adapter, local_address, trace_dir=tmp_path / "trace")
    try:
        with pytest.raises(ValueError, match="cannot name a trace folder"):
            session.submit([Pointer("Click Save", 1, id=bad)])
        assert session.submit([Type("a", id="ok.1-b_c")]).wait().status is BatchStatus.COMPLETE
    finally:
        session.close()
    assert not (tmp_path / "up").exists()


def test_a_session_without_a_trace_folder_traces_nothing(opened, thin_factory):
    opened.pointer("Click Save", 1)
    assert thin_factory.made[0].traces == [None]


def test_the_session_checks_key_names_with_its_desktop(opened):
    opened.require_keys(["cmd", "a"])
    with pytest.raises(ValueError, match="unknown key"):
        opened.require_keys(["notakey"])


def test_a_paused_session_plays_a_batch_only_after_resume(opened, thin_factory):
    thin = thin_factory.made[0]
    opened.pause("the user typing")
    batch = opened.submit([Type("a")])
    assert opened.report(0.2).paused_for == ("the user typing",)
    assert not [call for call in thin.calls if call.startswith("type:")]
    opened.resume("the user typing")
    assert waited(batch).status is BatchStatus.COMPLETE
    assert "type:a" in thin.calls


def test_a_report_lists_the_state_the_queue_and_the_events_without_a_screenshot(opened, thin_factory):
    thin = thin_factory.made[0]
    thin.block_play = True
    opened.submit([Pointer("Drag it", 1), Type("b")])
    assert thin.play_started.wait(5)
    report = opened.report(0)
    assert report.state.phase is Phase.READY
    assert report.active.step.id == "s1"
    assert report.pending == ("s2",)
    assert not hasattr(report, "frame")
    with pytest.raises(ValueError, match="wait_s"):
        opened.report(-1)
    opened.stop()


def drag_batch(session, desktop):
    desktop.drag_step_s = 0.05
    batch = session.submit([Drag(ScreenPoint(0, 0), ScreenPoint(100, 0)), Type("after")])
    assert desktop.drag_started.wait(5)
    return batch


def test_a_second_of_user_mouse_takes_control_stops_the_drag_and_releases_in_order(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    batch = drag_batch(session, fake_adapter.fake_desktop)
    fake_adapter.watches[0].move(100.0, session.takeover_s)
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert isinstance(final.error, UserTookControl)
    assert [step.id for step in final.pending] == ["s2"]
    assert wait_until(lambda: not fake_adapter.lock_state.held)
    assert fake_adapter.order[-6:] == ["drag_end", *TEARDOWN]
    assert fake_adapter.fake_desktop.held_buttons == []
    assert final.results[0].status is StepStatus.STOPPED
    assert not [call for call in thin_factory.made[0].calls if call.startswith("type:")]
    assert session.error is final.error
    assert session.state().phase is Phase.CLOSED
    assert "took control" in session.state().detail
    events = session.report(0).events
    assert Ended(final.error) in events
    assert StepsNotPlayed(("s2",)) in events
    with pytest.raises(UserTookControl):
        session.click(ScreenPoint(1, 1))
    with pytest.raises(UserTookControl):
        session.submit([Type("x")])
    result = session.close()
    assert isinstance(result.reason, UserTookControl)


def test_a_watch_failure_during_a_drag_ends_the_session_with_takeover_lost_and_releases_in_order(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    batch = drag_batch(session, fake_adapter.fake_desktop)
    cause = RuntimeError("the hook died")
    fake_adapter.watches[0].fail(cause)
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert isinstance(final.error, TakeoverLost)
    assert final.error.cause is cause
    assert [step.id for step in final.pending] == ["s2"]
    assert wait_until(lambda: not fake_adapter.lock_state.held)
    assert fake_adapter.order[-6:] == ["drag_end", *TEARDOWN]
    assert fake_adapter.fake_desktop.held_buttons == []
    assert final.results[0].status is StepStatus.STOPPED
    assert not [call for call in thin_factory.made[0].calls if call.startswith("type:")]
    assert session.error is final.error
    assert "the hook died" in session.state().detail
    events = session.report(0).events
    assert Ended(final.error) in events
    assert StepsNotPlayed(("s2",)) in events
    with pytest.raises(TakeoverLost):
        session.click(ScreenPoint(1, 1))
    with pytest.raises(TakeoverLost):
        session.submit([Type("x")])
    assert isinstance(session.close().reason, TakeoverLost)
    assert fake_adapter.watches[0].stop_count == 1


def test_a_watch_failure_between_batch_steps_ends_the_session_and_no_later_step_runs(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    batch = session.submit([Click(ScreenPoint(1, 1)), Wait(5), Type("after")])
    assert wait_until(lambda: ("up", "left", 1) in fake_adapter.fake_desktop.events)
    fake_adapter.watches[0].fail(RuntimeError("the hook died"))
    final = waited(batch)
    assert isinstance(final.error, TakeoverLost)
    assert final.pending[-1].id == "s3"
    assert wait_until(lambda: not fake_adapter.lock_state.held)
    assert fake_adapter.order[-5:] == TEARDOWN
    assert fake_adapter.order.index("release_all") < fake_adapter.order.index("lock_release")
    assert not [call for call in thin_factory.made[0].calls if call.startswith("type:")]
    assert ("type", "a") not in fake_adapter.fake_desktop.events


def test_a_second_watch_failure_after_the_first_changes_nothing(fake_adapter, thin_factory, local_address, ready):
    session = open_session(fake_adapter, local_address)
    first = RuntimeError("first")
    fake_adapter.watches[0].fail(first)
    fake_adapter.watches[0].fail(RuntimeError("second"))
    assert session.error.cause is first
    session.close()
    assert fake_adapter.order.count("release_all") == 1


def test_a_short_wiggle_does_not_take_control_and_a_pause_resets_the_count(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    batch = drag_batch(session, fake_adapter.fake_desktop)
    watch = fake_adapter.watches[0]
    half = session.takeover_s / 2
    watch.move(100.0, half)
    watch.move(100.0 + half + dexter_client.config.HAND_STOPPED_GAP_S * 2, half)
    assert session.error is None
    watch.move(200.0, session.takeover_s)
    assert isinstance(waited(batch).error, UserTookControl)


def test_mouse_motion_counts_only_while_a_batch_runs(fake_adapter, thin_factory, local_address, ready):
    session = open_session(fake_adapter, local_address)
    fake_adapter.watches[0].move(100.0, session.takeover_s * 2)
    assert session.error is None
    session.click(ScreenPoint(1, 1))
    assert session.state().phase is Phase.READY
    session.close()


def test_a_new_session_opens_normally_after_a_takeover(fake_adapter, thin_factory, local_address, ready):
    session = open_session(fake_adapter, local_address)
    batch = drag_batch(session, fake_adapter.fake_desktop)
    fake_adapter.watches[0].move(100.0, session.takeover_s)
    waited(batch)
    assert wait_until(lambda: not fake_adapter.lock_state.held)
    session.close()
    again = open_session(fake_adapter, local_address)
    again.click(ScreenPoint(1, 1))
    again.close()
    assert len(thin_factory.made) == 2


def test_a_permission_revoked_during_a_drag_ends_the_session_through_the_takeover_path(
    fake_adapter, thin_factory, local_address, ready
):
    lost = PermissionMissing([ACCESSIBILITY], "Switch Accessibility on again.")
    fake_adapter.fake_desktop.drag_error = lost
    session = open_session(fake_adapter, local_address)
    batch = session.submit([Drag(ScreenPoint(0, 0), ScreenPoint(100, 0)), Type("after")])
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert final.error is lost
    assert wait_until(lambda: not fake_adapter.lock_state.held)
    assert fake_adapter.order[-6:] == ["drag_end", *TEARDOWN]
    assert session.error is lost
    with pytest.raises(PermissionMissing):
        session.type_text("x")
    assert session.close().reason is lost


def test_a_server_that_drops_during_input_ends_the_session_and_frees_the_screen(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    thin = thin_factory.made[0]
    thin.block_play = True
    batch = session.submit([Pointer("Drag it", 1), Type("after")])
    assert thin.play_started.wait(5)
    thin.set_state(SessionState(Phase.FAILED, "the connection dropped"))
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert isinstance(final.error, SessionEnded)
    assert final.error.state.detail == "the connection dropped"
    assert wait_until(lambda: not fake_adapter.lock_state.held)
    assert session.state().detail == "the connection dropped"
    assert isinstance(session.error, SessionEnded)
    assert session.close().state.phase is Phase.FAILED


def test_close_releases_input_the_watch_the_session_the_access_and_the_lock_in_order(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    session.pointer("Click", 1)
    result = session.close()
    assert after_open(fake_adapter) == TEARDOWN
    assert result.pointers_played == 1
    assert result.state.phase is Phase.CLOSED
    assert result.reason is None
    assert fake_adapter.watches[0].stop_count == 1


def test_a_repeated_close_returns_the_same_result_and_releases_nothing_twice(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    session.pointer("Click", 1)
    first = session.close()
    second = session.close()
    assert second is first
    assert thin_factory.made[0].close_count == 1
    assert after_open(fake_adapter) == TEARDOWN
    with pytest.raises(SessionEnded):
        session.click(ScreenPoint(1, 1))


def test_close_cancels_a_running_drag_and_unlocks_only_after_the_button_is_up(
    fake_adapter, thin_factory, local_address, ready
):
    session = open_session(fake_adapter, local_address)
    batch = drag_batch(session, fake_adapter.fake_desktop)
    session.close()
    final = waited(batch)
    assert final.status is BatchStatus.ENDED
    assert final.results[0].status is StepStatus.STOPPED
    assert fake_adapter.order[-6:] == ["drag_end", *TEARDOWN]
    assert fake_adapter.fake_desktop.held_buttons == []


def test_close_frees_the_lock_even_when_the_session_close_raises(fake_adapter, thin_factory, local_address, ready):
    session = open_session(fake_adapter, local_address)
    thin_factory.made[0].close_error = OSError("api unreachable")
    with pytest.raises(ExceptionGroup) as error:
        session.close()
    assert isinstance(error.value.exceptions[0], OSError)
    assert not fake_adapter.lock_state.held
    assert fake_adapter.order[-1] == "lock_release"


def test_the_lock_stays_held_when_input_does_not_stop(fake_adapter, thin_factory, local_address, ready, monkeypatch):
    monkeypatch.setattr(session_module, "STOP_WITHIN_S", 0.1)
    session = open_session(fake_adapter, local_address)
    gate = threading.Event()
    fake_adapter.fake_desktop.type_gate = gate
    session.submit([Type("stuck")])
    assert wait_until(lambda: fake_adapter.fake_desktop.type_started.is_set())
    with pytest.raises(ExceptionGroup, match="closing the session") as error:
        session.close()
    assert any("still running" in str(item) for item in error.value.exceptions)
    assert fake_adapter.lock_state.held
    gate.set()


def test_the_context_manager_closes_the_session(fake_adapter, thin_factory, local_address, ready):
    with connect(fake_adapter, local_address) as session:
        session.click(ScreenPoint(1, 1))
    assert not fake_adapter.lock_state.held
    assert fake_adapter.order[-5:] == TEARDOWN


def test_keepalive_reaches_the_server_only_when_asked(opened, thin_factory):
    thin = thin_factory.made[0]
    assert not wait_until(lambda: thin.keepalives > 0, 0.2)
    opened.keepalive()
    assert thin.keepalives == 1
    opened.close()
    opened.keepalive()
    assert thin.keepalives == 1


def test_displays_windows_and_frames_come_from_the_adapter_desktop(
    thin_factory, local_address, ready
):
    adapter = FakeAdapter(desktop=FakeDesktop(windows=(NOTES,)))
    session = open_session(adapter, local_address)
    assert session.displays() == (DISPLAY,)
    assert session.windows() == (NOTES,)
    frame = session.frame(7)
    assert frame.rect == NOTES.rect
    assert (frame.width, frame.height) == (600, 400)
    assert thin_factory.made[0].frame_views == [NOTES.rect]
    assert frame.point(0, 0) == ScreenPoint(10, 20)
    area = session.frame(Rect(100, 50, 300, 200))
    assert area.rect == Rect(100, 50, 300, 200)
    with pytest.raises(Refused, match="window 9 is not visible.*7: Notes"):
        session.frame(9)
    session.close()
    with pytest.raises(StaleFrame):
        frame.point(0, 0)


def test_a_frame_of_a_window_partly_off_the_display_shows_its_visible_part(thin_factory, local_address, ready):
    editor = WindowInfo(8, "Editor", "", Rect(DISPLAY.x - 50, 40, 500, 300))
    session = open_session(FakeAdapter(desktop=FakeDesktop(windows=(editor,))), local_address)
    try:
        assert session.frame(8).rect == Rect(DISPLAY.x, 40, 450, 300)
    finally:
        session.close()


def test_a_frame_has_no_image_limits_unless_the_caller_gives_them(thin_factory, local_address, ready):
    adapter = FakeAdapter(desktop=FakeDesktop(windows=(NOTES,)))
    session = open_session(adapter, local_address)
    limited = session.frame(7, limits=dexter_client.ImageLimits(1280, 2576, 4784, 28))
    assert limited.width == 1280
    session.close()


def test_the_holder_opens_once_and_reuses_the_session(fake_adapter, thin_factory, local_address, ready):
    holder = SessionHolder(fake_adapter, local_address)
    assert holder.current() is None
    first, opened_now = holder.ensure()
    again, opened_again = holder.ensure()
    assert (opened_now, opened_again) == (True, False)
    assert again is first
    assert len(thin_factory.made) == 1
    assert holder.close().pointers_played == 0
    assert holder.current() is None
    assert holder.close() is None


def test_two_callers_cannot_open_competing_sessions_through_the_holder(
    fake_adapter, thin_factory, local_address, ready
):
    holder = SessionHolder(fake_adapter, local_address)
    results = []
    threads = [threading.Thread(target=lambda: results.append(holder.ensure()), daemon=True) for _ in range(8)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(5)
    assert len(results) == 8
    assert len({id(session) for session, _ in results}) == 1
    assert sum(1 for _, opened_now in results if opened_now) == 1
    assert len(thin_factory.made) == 1
    holder.close()


def test_an_ended_session_stays_until_the_holder_closes_it(fake_adapter, thin_factory, local_address, ready):
    holder = SessionHolder(fake_adapter, local_address)
    session, _ = holder.ensure()
    thin_factory.made[0].set_state(SessionState(Phase.FAILED, "idle time passed"))
    assert wait_until(lambda: not fake_adapter.lock_state.held)
    with pytest.raises(SessionEnded, match="idle time passed"):
        holder.ensure()
    result = holder.close()
    assert result.state.detail == "idle time passed"
    fresh, opened_now = holder.ensure()
    assert opened_now
    assert fresh is not session
    holder.close()


def test_a_holder_close_finishes_before_a_concurrent_ensure_opens_again(
    fake_adapter, thin_factory, local_address, ready
):
    holder = SessionHolder(fake_adapter, local_address)
    holder.ensure()
    thin = thin_factory.made[0]
    thin.close_gate = threading.Event()
    closing = threading.Thread(target=holder.close, daemon=True)
    closing.start()
    assert thin.close_started.wait(5)
    reopened = []
    opening = threading.Thread(target=lambda: reopened.append(holder.ensure()), daemon=True)
    opening.start()
    assert not wait_until(lambda: bool(reopened), 0.2)
    thin.close_gate.set()
    closing.join(5)
    opening.join(5)
    assert len(reopened) == 1
    assert reopened[0][1] is True
    assert len(thin_factory.made) == 2
    holder.close()


def test_no_server_needs_the_local_link_loss_and_builds_a_session_with_no_endpoint(fake_adapter, thin_factory):
    with pytest.raises(ValueError, match="KEEP_LOCAL"):
        open_session(fake_adapter, None)
    assert thin_factory.made == []
    session = open_session(fake_adapter, None, link_loss=LinkLoss.KEEP_LOCAL)
    assert thin_factory.calls[0][1] is None
    assert thin_factory.calls[0][4] is None
    session.close()


def test_the_production_factory_gives_no_endpoint_for_no_server(fake_adapter):
    thin = session_module.make_thin_session(
        fake_adapter, None, fake_adapter.fake_desktop, object(), None, LinkLoss.KEEP_LOCAL
    )
    assert isinstance(thin.endpoint, NoServer)


def test_the_production_factory_builds_a_thin_session_for_the_adapter_and_address(fake_adapter, local_address):
    desktop = fake_adapter.fake_desktop
    frames = object()
    thin = session_module.make_thin_session(
        fake_adapter, local_address, desktop, frames, None, LinkLoss.KEEP_LOCAL
    )
    assert isinstance(thin, ThinSession)
    assert thin.link_loss is LinkLoss.KEEP_LOCAL
    assert isinstance(thin.endpoint, FixedEndpoint)
    assert thin.endpoint.endpoint() == Address(local_address.url, None)
    assert thin.platform is fake_adapter.name
    assert thin.desktop is desktop
    assert thin.frames is frames
    assert thin.package_version == importlib.metadata.version("dexter-client")


def test_the_holder_keeps_the_live_session_alive_on_activity(fake_adapter, thin_factory, local_address, ready):
    holder = SessionHolder(fake_adapter, local_address)
    holder.touch()
    holder.ensure()
    holder.touch()
    assert thin_factory.made[0].keepalives == 1
    holder.close()


def test_a_failed_open_through_the_holder_leaves_it_empty(fake_adapter, thin_factory, local_address):
    fake_adapter.watch_error = RuntimeError("refused the event tap")
    holder = SessionHolder(fake_adapter, local_address)
    with pytest.raises(RuntimeError, match="event tap"):
        holder.ensure()
    assert holder.current() is None
    assert not fake_adapter.lock_state.held


FORBIDDEN = ("dexter_adapter_mac", "dexter_adapter_windows", "dexter_adapter_linux", "dexter_setup", "dexter_mcp", "mcp", "Quartz")


def imported_names(path: Path) -> set[str]:
    names: set[str] = set()
    for node in ast.walk(ast.parse(path.read_text())):
        if isinstance(node, ast.Import):
            names |= {alias.name for alias in node.names}
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
            names |= {f"{node.module}.{alias.name}" for alias in node.names}
    return names


def test_the_client_core_imports_no_adapter_setup_or_plugin_module():
    core = Path(dexter_client.__file__).parent
    for path in core.glob("*.py"):
        for name in imported_names(path):
            assert not name.startswith(FORBIDDEN), f"{path.name} imports {name}"


def test_importing_the_client_leaves_quartz_unloaded():
    done = subprocess.run(
        [sys.executable, "-I", "-c", "import sys, dexter_client; sys.exit('Quartz' in sys.modules)"],
        capture_output=True,
        text=True,
        check=False,
    )
    assert done.returncode == 0, done.stderr


def test_every_error_the_public_api_raises_is_a_session_error():
    assert issubclass(ScreenBusy, SessionError)
    assert issubclass(PermissionMissing, SessionError)
    assert issubclass(KeyRefused, SessionError)
    assert issubclass(KeyRefused, ServerKeyRefused)
    assert issubclass(TakeoverLost, SessionError)


def test_a_failed_watch_during_start_makes_connect_raise_its_reason_and_hold_nothing(
    fake_adapter, thin_factory, local_address
):
    cause = RuntimeError("the watcher died")
    fake_adapter.watch_failure = cause
    with pytest.raises(TakeoverLost) as error:
        connect(fake_adapter, local_address, ready_within_s=5)
    assert error.value.cause is cause
    assert not fake_adapter.lock_state.held
    assert fake_adapter.order[-1] == "lock_release"
    assert fake_adapter.order.count("lock_release") == 1
    assert fake_adapter.order.count("permissions_exit") == 1
    assert fake_adapter.watches[0].stop_count == 1
    assert thin_factory.made == []


def test_watch_failure_during_construction_does_not_open_an_orphan_session(
    fake_adapter, thin_factory, local_address
):
    cause = RuntimeError("watch disconnected while constructing the session")
    thin_factory.configure = lambda thin: fake_adapter.watches[0].fail(cause)

    with pytest.raises(TakeoverLost) as error:
        open_session(fake_adapter, local_address)

    assert error.value.cause is cause
    assert "thin_open" not in fake_adapter.order
    assert fake_adapter.order[-5:] == TEARDOWN
    assert thin_factory.made[0].close_count == 1
    assert fake_adapter.watches[0].stop_count == 1
    assert not fake_adapter.lock_state.held


def test_a_server_key_refusal_reaches_the_caller_as_a_session_error(fake_adapter, thin_factory, local_address):
    def refuse(thin):
        thin.failure = ServerKeyRefused("the session key is wrong", 401)
        thin.set_state(SessionState(Phase.FAILED, "the session key is wrong"))

    thin_factory.configure = refuse
    with pytest.raises(SessionError) as error:
        connect(fake_adapter, local_address, ready_within_s=5)
    assert isinstance(error.value, KeyRefused)
    assert error.value.status_code == 401


def test_unsupported_navigation_rejects_the_whole_batch(opened, fake_adapter):

    with pytest.raises(Refused, match='background'):
        opened.submit([Type('must not type'), OpenUrl('https://example.org/')])
    assert not fake_adapter.fake_desktop.events

def test_unsupported_navigation_cannot_stop_a_batch_on_edit(opened):
    batch = opened.submit([Wait(10)])
    with pytest.raises(Refused, match='background'):
        batch.edit(Change(set=(OpenUrl('https://example.org/', id='go'),)), stop=True)
    assert batch.progress().status is BatchStatus.RUNNING
    opened.stop()
