'''Tests for dexter_client_linux.watch: takeover detection, session lock and stuck input.

No /dev/input device and no desktop is touched here: the cursor position and
the evdev events are injected.  Run from the repo root::

    python3 -m pytest client_linux/tests/test_watch.py -q
'''
from __future__ import annotations

import os
import struct
import sys
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
if _SRC not in sys.path:
    sys.path.insert(0, _SRC)

from dexter_client_linux.watch import (  # noqa: E402
    BTN_LEFT,
    BTN_MIDDLE,
    BTN_RIGHT,
    EV_KEY,
    INPUT_EVENT_SIZE,
    InputEvent,
    SessionLock,
    SessionLockError,
    TakeoverWatch,
    lock_path,
    stuck_input_report,
)

# Settle suppression is checked explicitly in its own test, everywhere else a
# note_move must be honoured immediately.
SETTLE = 0.0


def press(code: int = BTN_LEFT) -> InputEvent:
    return InputEvent(0, 0, EV_KEY, code, 1)


def release(code: int = BTN_LEFT) -> InputEvent:
    return InputEvent(0, 0, EV_KEY, code, 0)


class Cursor:
    '''A cursor position the test controls.'''

    def __init__(self, x: float = 100.0, y: float = 100.0) -> None:
        self.position = (x, y)

    def __call__(self) -> tuple[float, float]:
        return self.position

    def set(self, x: float, y: float) -> None:
        self.position = (x, y)


def watch_for(cursor: Cursor, events: list | None = None, **kwargs) -> TakeoverWatch:
    '''A TakeoverWatch fed by a fixed list of synthetic (device, event) pairs.'''
    supplied = list(events or [])
    return TakeoverWatch(cursor, event_source=lambda: list(supplied),
                         settle_s=SETTLE, **kwargs)


# -- TakeoverWatch: cursor signal -----------------------------------------


def test_cursor_offset_fires_takeover() -> None:
    cursor = Cursor(100, 100)
    reasons: list[str] = []
    watch = watch_for(cursor, poll_s=0.01, move_px=40)
    watch.on_takeover(reasons.append)
    watch.note_move(100, 100)
    cursor.set(300, 300)
    assert watch.poll_once() is True
    assert watch.taken_over is True
    assert reasons
    assert 'cursor' in reasons[0]
    # A takeover is reported exactly once.
    assert watch.poll_once() is False
    assert len(reasons) == 1
    watch.stop()


def test_small_cursor_jitter_is_ignored() -> None:
    cursor = Cursor(100, 100)
    watch = watch_for(cursor, move_px=40)
    watch.note_move(100, 100)
    cursor.set(125, 95)
    assert watch.poll_once() is False
    assert watch.taken_over is False
    watch.stop()


def test_own_move_is_not_a_takeover() -> None:
    cursor = Cursor(100, 100)
    watch = watch_for(cursor, move_px=10)
    watch.note_move(420, 320)
    cursor.set(422, 319)
    assert watch.poll_once() is False
    assert watch.taken_over is False
    watch.stop()


def test_settle_window_ignores_an_in_flight_move() -> None:
    cursor = Cursor(100, 100)
    watch = TakeoverWatch(cursor, event_source=lambda: [], settle_s=0.15, move_px=40)
    watch.note_move(500, 500)
    # Still inside the settle window: the uinput correction has not landed yet.
    assert watch.poll_once() is False
    time.sleep(0.2)
    assert watch.poll_once() is True
    watch.stop()


def test_no_events_and_stable_cursor_never_fires() -> None:
    cursor = Cursor(50, 50)
    watch = watch_for(cursor, poll_s=0.01)
    watch.note_move(50, 50)
    for _ in range(5):
        assert watch.poll_once() is False
    assert watch.taken_over is False
    watch.stop()


def test_thread_fires_once_and_stop_is_idempotent() -> None:
    cursor = Cursor(100, 100)
    fired: list[str] = []
    fired_event = threading.Event()

    def callback(reason: str) -> None:
        fired.append(reason)
        fired_event.set()

    watch = TakeoverWatch(cursor, event_source=lambda: [], poll_s=0.01,
                          settle_s=SETTLE, move_px=40)
    watch.on_takeover(callback).start()
    time.sleep(0.05)  # let the first poll establish the baseline
    cursor.set(400, 400)
    assert fired_event.wait(2.0)
    time.sleep(0.05)
    watch.stop()
    watch.stop()  # idempotent
    assert len(fired) == 1
    assert watch.taken_over is True


def test_callback_set_after_firing_runs_immediately() -> None:
    cursor = Cursor(100, 100)
    watch = watch_for(cursor)
    watch.note_move(100, 100)
    cursor.set(300, 300)
    assert watch.poll_once() is True
    reasons: list[str] = []
    watch.on_takeover(reasons.append)
    assert reasons == [watch.reason]
    watch.stop()


def test_bad_position_provider_does_not_kill_the_watch() -> None:
    class ExplodingCursor:
        def __call__(self) -> tuple[float, float]:
            raise RuntimeError('bridge is down')

    watch = TakeoverWatch(ExplodingCursor(), event_source=lambda: [], poll_s=0.01)
    assert watch.poll_once() is False
    watch.start()
    time.sleep(0.05)
    watch.stop()
    assert watch.taken_over is False


def test_missing_dev_input_degrades_to_cursor_signal(tmp_path: Path) -> None:
    cursor = Cursor(10, 10)
    watch = TakeoverWatch(cursor, event_source=None,
                          event_root=tmp_path / 'missing', settle_s=SETTLE)
    watch.note_move(10, 10)
    cursor.set(300, 300)
    assert watch.poll_once() is True
    watch.stop()


def test_injected_paths_that_do_not_exist_are_ignored(tmp_path: Path) -> None:
    missing = str(tmp_path / 'event0')
    watch = TakeoverWatch(Cursor(), event_source=lambda: [missing], settle_s=SETTLE)
    assert watch.poll_once() is False
    watch.stop()


# -- TakeoverWatch: evdev signal ------------------------------------------


def test_foreign_button_press_fires_takeover() -> None:
    events = [('Logitech USB Optical Mouse', press(BTN_LEFT))]
    reasons: list[str] = []
    watch = watch_for(Cursor(), events)
    watch.on_takeover(reasons.append)
    assert watch.poll_once() is True
    assert watch.taken_over is True
    assert 'button' in reasons[0]
    watch.stop()


@pytest.mark.parametrize('name', [
    'DSH Computer Use Pointer',
    'DSH Computer Use Wheel',
    'DSH Computer Use Keyboard',
    'dshcu virtual pointer',
])
def test_excluded_names_ignore_our_own_devices(name: str) -> None:
    events = [(name, press(BTN_LEFT))]
    watch = watch_for(Cursor(), events)
    assert watch.poll_once() is False
    assert watch.taken_over is False
    watch.stop()


def test_explicit_excluded_names_are_honoured() -> None:
    events = [('vendor mouse', press(BTN_RIGHT))]
    watch = watch_for(Cursor(), events, excluded_names=('vendor',))
    assert watch.poll_once() is False
    watch.stop()


def test_button_release_and_keyboard_keys_are_ignored() -> None:
    events = [
        ('Logitech USB Optical Mouse', release(BTN_LEFT)),
        ('Logitech Keyboard', InputEvent(0, 0, EV_KEY, 30, 1)),  # KEY_A, not a button
    ]
    watch = watch_for(Cursor(), events)
    assert watch.poll_once() is False
    watch.stop()


@pytest.mark.parametrize('code', [BTN_LEFT, BTN_RIGHT, BTN_MIDDLE])
def test_each_mouse_button_press_fires(code: int) -> None:
    watch = watch_for(Cursor(), [('External Mouse', press(code))])
    assert watch.poll_once() is True
    watch.stop()


def test_bare_event_without_device_name_fires() -> None:
    watch = watch_for(Cursor(), [press(BTN_RIGHT)])
    assert watch.poll_once() is True
    watch.stop()


def test_iterator_event_source_with_tuple_event() -> None:
    events = iter([('Logitech USB Optical Mouse', (0, 0, EV_KEY, BTN_LEFT, 1))])
    watch = TakeoverWatch(Cursor(), event_source=lambda: events, settle_s=SETTLE)
    assert watch.poll_once() is True
    watch.stop()


def test_malformed_events_are_ignored() -> None:
    watch = TakeoverWatch(Cursor(), event_source=lambda: [object(), (1, 2), None],
                          settle_s=SETTLE)
    assert watch.poll_once() is False
    assert watch.taken_over is False
    watch.stop()


def test_input_event_binary_layout() -> None:
    raw = struct.pack('<qqHHi', 1, 2, EV_KEY, BTN_LEFT, 1)
    assert INPUT_EVENT_SIZE == 24
    assert len(raw) == INPUT_EVENT_SIZE
    event = InputEvent.from_bytes(raw)
    assert (event.sec, event.usec, event.type, event.code, event.value) == (
        1, 2, EV_KEY, BTN_LEFT, 1)


# -- SessionLock -----------------------------------------------------------


DEAD_PID = 2 ** 31 - 2


def _dead_pid() -> int:
    try:
        os.kill(DEAD_PID, 0)
    except ProcessLookupError:
        return DEAD_PID
    except OSError:
        return DEAD_PID
    pytest.skip('cannot fabricate a dead pid on this host')


def test_lock_path_prefers_xdg_runtime_dir(monkeypatch: pytest.MonkeyPatch,
                                          tmp_path: Path) -> None:
    monkeypatch.setenv('XDG_RUNTIME_DIR', str(tmp_path))
    assert lock_path() == tmp_path / 'dshcu-session.lock'
    lock = SessionLock()
    assert lock.path == tmp_path / 'dshcu-session.lock'
    assert lock.acquire() is True
    lock.release()


def test_lock_path_falls_back_to_tmp(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv('XDG_RUNTIME_DIR', '/nonexistent-dshcu-runtime')
    assert lock_path() == Path('/tmp/dshcu-session.lock')
    monkeypatch.delenv('XDG_RUNTIME_DIR', raising=False)
    assert lock_path() == Path('/tmp/dshcu-session.lock')


def test_acquire_and_release(tmp_path: Path) -> None:
    path = tmp_path / 'session.lock'
    lock = SessionLock(path)
    assert lock.held is False
    assert lock.acquire() is True
    assert lock.held is True
    text = path.read_text(encoding='utf-8').split()
    assert int(text[0]) == os.getpid()
    assert abs(float(text[1]) - time.time()) < 60
    # A second owner cannot take a live lock.
    other = SessionLock(path)
    assert other.acquire() is False
    assert other.held is False
    assert other.acquire(timeout_s=0.1) is False
    assert path.exists()
    lock.release()
    assert lock.held is False
    assert not path.exists()
    assert other.acquire() is True
    other.release()


def test_release_without_acquire_is_a_noop(tmp_path: Path) -> None:
    lock = SessionLock(tmp_path / 'session.lock')
    lock.release()
    assert not lock.path.exists()


def test_dead_pid_is_taken_over(tmp_path: Path) -> None:
    path = tmp_path / 'session.lock'
    path.write_text(f'{_dead_pid()} {time.time():.3f}\n', encoding='utf-8')
    lock = SessionLock(path)
    assert lock.acquire() is True
    holder = lock.read_holder()
    assert holder is not None
    assert holder[0] == os.getpid()
    lock.release()
    assert not path.exists()


def test_old_timestamp_is_taken_over(tmp_path: Path) -> None:
    path = tmp_path / 'session.lock'
    old = time.time() - 13 * 3600
    path.write_text(f'{os.getpid()} {old:.3f}\n', encoding='utf-8')
    lock = SessionLock(path)
    assert lock.acquire() is True
    lock.release()


def test_live_recent_lock_is_refused(tmp_path: Path) -> None:
    path = tmp_path / 'session.lock'
    path.write_text(f'{os.getpid()} {time.time():.3f}\n', encoding='utf-8')
    lock = SessionLock(path)
    assert lock.acquire() is False
    assert path.exists()
    # A refused instance must never delete somebody else's lock.
    lock.release()
    assert path.exists()


def test_malformed_lock_file_is_stale(tmp_path: Path) -> None:
    path = tmp_path / 'session.lock'
    path.write_text('not a pid\n', encoding='utf-8')
    lock = SessionLock(path)
    assert lock.acquire() is True
    lock.release()


def test_context_manager_releases_and_raises_when_busy(tmp_path: Path) -> None:
    path = tmp_path / 'session.lock'
    with SessionLock(path) as lock:
        assert lock.held is True
        with pytest.raises(SessionLockError):
            with SessionLock(path):
                pass
    assert not path.exists()
    with SessionLock(path) as lock:
        assert lock.held is True
    assert not path.exists()


def test_release_keeps_a_replaced_lock(tmp_path: Path) -> None:
    path = tmp_path / 'session.lock'
    lock = SessionLock(path)
    assert lock.acquire() is True
    # Somebody replaced the file while we held it (stale takeover in reverse).
    path.unlink()
    path.write_text(f'{os.getpid()} {time.time():.3f}\n', encoding='utf-8')
    lock.release()
    assert path.exists()


# -- stuck_input_report ----------------------------------------------------


class FakePointer:
    def __init__(self, left: bool = False, right: bool = False,
                 middle: bool = False) -> None:
        self._left = left
        self._right = right
        self._middle = middle


class FakeKeyboard:
    def __init__(self, codes: list[int]) -> None:
        self._down = set(codes)


def test_stuck_input_report_none_is_empty() -> None:
    assert stuck_input_report(None) == {'buttons': [], 'keys': []}
    assert stuck_input_report([]) == {'buttons': [], 'keys': []}
    assert stuck_input_report(object()) == {'buttons': [], 'keys': []}


def test_stuck_input_report_lists_buttons_and_keys() -> None:
    report = stuck_input_report([FakePointer(left=True, right=True),
                                 FakeKeyboard([29, 42])])
    assert report == {'buttons': ['left', 'right'], 'keys': ['ctrl', 'shift']}


def test_stuck_input_report_middle_button() -> None:
    assert stuck_input_report(FakePointer(middle=True)) == {
        'buttons': ['middle'], 'keys': []}


def test_stuck_input_report_follows_nested_objects() -> None:
    desktop = SimpleNamespace(_left=False, _right=True, keyboard=FakeKeyboard([30]))
    assert stuck_input_report(desktop) == {'buttons': ['right'], 'keys': ['a']}


def test_stuck_input_report_unknown_key_code() -> None:
    assert stuck_input_report(FakeKeyboard([250])) == {
        'buttons': [], 'keys': ['KEY_250']}


def test_stuck_input_report_ignores_released_state() -> None:
    assert stuck_input_report([FakePointer(), FakeKeyboard([])]) == {
        'buttons': [], 'keys': []}
