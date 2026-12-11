'''Watchdogs for a dshcu computer-use session on KDE Wayland.

Three independent safety pieces live here:

TakeoverWatch
    Detects a human taking the pointer back from the agent.  The agent drives
    the desktop through /dev/uinput, so its own events show up in
    /dev/input/event* exactly like a real mouse.  Two signals catch a human:
    the KWin cursor drifting away from the position the agent last asked for,
    and a mouse button press on a device that is not ours.  /dev/input access
    is optional: without it the watch degrades to the cursor signal.

SessionLock
    One agent session per desktop.  The lock file holds the owner pid and a
    timestamp; a dead pid or a file older than 12 hours is taken over.

stuck_input_report
    Reports buttons and keys that a given input object still believes are
    held, so a supervisor can release them after a crash without touching
    other processes.

Typical use::

    watch = TakeoverWatch(lambda: input.position())
    watch.on_takeover(on_human_takeover).start()
    ...
    watch.note_move(x, y)
    input.move(x, y)
'''
from __future__ import annotations

import contextlib
import itertools
import logging
import math
import os
import select
import struct
import threading
import time
from collections.abc import Callable, Iterable, Iterator, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, TypeAlias

log = logging.getLogger(__name__)

# Linux input_event on a 64-bit kernel: struct timeval (two longs) followed by
# __u16 type, __u16 code and __s32 value -- exactly 24 bytes.
INPUT_EVENT = struct.Struct('<qqHHi')
INPUT_EVENT_SIZE = INPUT_EVENT.size

EV_KEY = 0x01
BTN_LEFT = 0x110
BTN_RIGHT = 0x111
BTN_MIDDLE = 0x112
MOUSE_BUTTONS = frozenset({BTN_LEFT, BTN_RIGHT, BTN_MIDDLE})

# Substring matches, case-insensitive: agents name their devices DSH Computer
# Use Pointer / Wheel / Keyboard, and a bare dshcu also covers custom ones.
DEFAULT_EXCLUDED_NAMES: tuple[str, ...] = ('dshcu', 'dsh computer use')

EVENT_READ_CAP = 4096
_READ_CHUNK = INPUT_EVENT_SIZE * 64
_MAX_SOURCE_DEPTH = 3
_MAX_ACQUIRE_ATTEMPTS = 5
_ACQUIRE_POLL_S = 0.05

INPUT_ROOT = '/dev/input'
SYSFS_INPUT_ROOT = '/sys/class/input'

LOCK_NAME = 'dshcu-session.lock'
LOCK_TTL_S = 12 * 60 * 60
LOCK_FILE_MODE = 0o600

BUTTON_LABELS = {
    1: 'left',
    2: 'middle',
    3: 'right',
    BTN_LEFT: 'left',
    BTN_MIDDLE: 'middle',
    BTN_RIGHT: 'right',
}

PosProvider: TypeAlias = Callable[[], 'tuple[float, float] | None']
TakeoverCallback: TypeAlias = Callable[[str], None]
EventSource: TypeAlias = Callable[[], Iterable[Any]]


@dataclass(frozen=True, slots=True)
class InputEvent:
    '''One Linux input_event decoded from an evdev device.'''

    sec: int
    usec: int
    type: int
    code: int
    value: int

    @classmethod
    def from_bytes(cls, data: bytes) -> InputEvent:
        '''Decode one 24-byte input_event record.'''
        return cls(*INPUT_EVENT.unpack(data))


def _as_input_event(value: Any) -> InputEvent | None:
    '''Accept an InputEvent, a 5-tuple, a mapping or a duck-typed event.'''
    if isinstance(value, InputEvent):
        return value
    if isinstance(value, Mapping):
        try:
            return InputEvent(int(value.get('sec', 0)), int(value.get('usec', 0)),
                              int(value['type']), int(value['code']), int(value['value']))
        except (KeyError, TypeError, ValueError):
            return None
    if isinstance(value, (tuple, list)):
        if len(value) != 5:
            return None
        try:
            sec, usec, etype, code, pressed = value
            return InputEvent(int(sec), int(usec), int(etype), int(code), int(pressed))
        except (TypeError, ValueError):
            return None
    try:
        return InputEvent(int(value.sec), int(value.usec), int(value.type),
                          int(value.code), int(value.value))
    except (AttributeError, TypeError, ValueError):
        return None


def _read_device_name(path: str | os.PathLike[str],
                      sysfs_root: str | os.PathLike[str] = SYSFS_INPUT_ROOT) -> str | None:
    '''Human name of an evdev node, for example DSH Computer Use Pointer.'''
    node = Path(os.fspath(sysfs_root)) / Path(os.fspath(path)).name / 'device' / 'name'
    try:
        name = node.read_text(encoding='utf-8', errors='replace').strip()
    except OSError:
        return None
    return name or None


def _is_excluded(name: str | None, excluded_names: Iterable[str]) -> bool:
    '''True for one of our own devices: case-insensitive substring match.'''
    if not name:
        return False
    lowered = name.lower()
    return any(fragment.lower() in lowered for fragment in excluded_names)


def _event_index(path: Path) -> tuple[int, str]:
    digits = ''.join(char for char in path.name if char.isdigit())
    return (int(digits) if digits else 0, path.name)


class TakeoverWatch:
    '''Watches for a human taking the pointer back from the agent.

    The watch is inert until :meth:`start` (or a direct :meth:`poll_once`).
    It never blocks the caller: a daemon thread polls the cursor and drains
    input events.  :meth:`on_takeover` registers a callback that fires once,
    with a short reason string, on the first detected takeover.

    Position signal: the cursor must stay within ``move_px`` of the last
    position the agent noted with :meth:`note_move`.  A position read within
    ``settle_s`` after a note is ignored, because the uinput move is still
    converging through the KWin round trip.

    Event signal: a BTN_LEFT/BTN_RIGHT/BTN_MIDDLE press (value 1) from any
    evdev device whose sysfs name does not match ``excluded_names``.

    ``event_source`` replaces device discovery for tests.  It is called once
    and may return either an iterable of device paths or an iterable of
    synthetic events; a synthetic event is an :class:`InputEvent`, a
    ``(sec, usec, type, code, value)`` tuple, or a ``(device_name, event)``
    pair.  Missing devices, unreadable sysfs nodes and the absence of
    /dev/input are logged and ignored, so the cursor signal keeps working.
    '''

    def __init__(
        self,
        pos_provider: PosProvider,
        excluded_names: Iterable[str] = DEFAULT_EXCLUDED_NAMES,
        poll_s: float = 0.25,
        move_px: float = 40.0,
        *,
        event_source: EventSource | None = None,
        event_root: str | os.PathLike[str] = INPUT_ROOT,
        sysfs_root: str | os.PathLike[str] = SYSFS_INPUT_ROOT,
        settle_s: float | None = None,
    ) -> None:
        self.pos_provider = pos_provider
        self.excluded_names = tuple(excluded_names)
        self.poll_s = max(0.01, float(poll_s))
        self.move_px = max(0.0, float(move_px))
        self.settle_s = self.poll_s * 2.0 if settle_s is None else max(0.0, float(settle_s))
        self.event_root = Path(event_root)
        self.sysfs_root = Path(sysfs_root)
        self._event_source = event_source
        self._lock = threading.Lock()
        self._fd_lock = threading.Lock()
        self._prepare_lock = threading.Lock()
        self._expected: tuple[float, float] | None = None
        self._last_note = 0.0
        self._taken = False
        self._reason: str | None = None
        self._callback: TakeoverCallback | None = None
        self._fired = threading.Event()
        self._stop = threading.Event()
        self._thread: threading.Thread | None = None
        self._prepared = False
        self._mode = 'none'
        self._event_iterator: Iterator[Any] | None = None
        self._devices: dict[int, str] = {}
        self._buffers: dict[int, bytes] = {}

    # -- observation state --------------------------------------------------
    @property
    def taken_over(self) -> bool:
        '''True once the watch has detected a human takeover.'''
        with self._lock:
            return self._taken

    @property
    def reason(self) -> str | None:
        '''Short description of the first takeover, or None.'''
        with self._lock:
            return self._reason

    def on_takeover(self, callback: TakeoverCallback) -> TakeoverWatch:
        '''Register the one-shot takeover callback; returns self for chaining.

        The callback receives a short reason string.  When the watch already
        fired, the callback is invoked immediately.
        '''
        self._callback = callback
        if self._fired.is_set():
            self._invoke(callback, self.reason or 'takeover')
        return self

    def note_move(self, x: float, y: float) -> None:
        '''Record the position the agent is about to move the pointer to.

        Call this immediately before the uinput move.  The expected position
        is what the cursor position is compared against, so an unexpected
        offset means somebody else moved the mouse.
        '''
        with self._lock:
            self._expected = (float(x), float(y))
            self._last_note = time.monotonic()

    # -- lifecycle ----------------------------------------------------------
    def start(self) -> TakeoverWatch:
        '''Start the daemon polling thread; safe to call more than once.'''
        if self._thread is not None and self._thread.is_alive():
            return self
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name='dshcu-takeover', daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        '''Ask the thread to stop, wait for it and close every device fd.'''
        self._stop.set()
        thread = self._thread
        if thread is not None and thread.is_alive() and thread is not threading.current_thread():
            thread.join(timeout=max(1.0, self.poll_s * 4.0))
        self._close_all()

    def close(self) -> None:
        '''Alias for :meth:`stop`.'''
        self.stop()

    def wait(self, timeout_s: float | None = None) -> bool:
        '''Block until a takeover fires; returns False on timeout.'''
        return self._fired.wait(timeout_s)

    def __enter__(self) -> TakeoverWatch:
        return self.start()

    def __exit__(self, *exc_info: object) -> None:
        self.stop()

    def poll_once(self, timeout_s: float = 0.0) -> bool:
        '''Run one synchronous detection step.

        Prepares the event sources, drains the events that are available
        (waiting at most ``timeout_s``) and checks the cursor once.  Returns
        True when this call detected a takeover.  Useful before :meth:`start`
        and in tests instead of sleeping on the background thread.
        '''
        self._ensure_prepared()
        fired = False
        for name, event in self._read_events(max(0.0, float(timeout_s))):
            if self._handle_event(name, event):
                fired = True
                break
        if self._check_position():
            fired = True
        return fired

    # -- event sources ------------------------------------------------------
    def _ensure_prepared(self) -> None:
        if self._prepared:
            return
        with self._prepare_lock:
            if self._prepared:
                return
            self._prepared = True
            try:
                source = self._event_source
                iterable = self._discover_event_paths() if source is None else source()
                iterator = iter(iterable or ())
                first = next(iterator)
            except StopIteration:
                self._mode = 'none'
                return
            except Exception:  # noqa: BLE001 - a bad source must not kill the watch
                log.exception('input event source failed; watching the cursor only')
                self._mode = 'none'
                return
            try:
                if isinstance(first, (str, os.PathLike)):
                    self._open_paths([first, *list(iterator)])
                else:
                    self._event_iterator = itertools.chain([first], iterator)
                    self._mode = 'events'
            except Exception:  # noqa: BLE001 - same rule: never fail the watch
                log.exception('cannot prepare input event source; watching the cursor only')
                self._mode = 'none'
                self._event_iterator = None

    def _discover_event_paths(self) -> list[str]:
        '''Readable /dev/input/event* nodes, or an empty list when unavailable.'''
        try:
            candidates = sorted(self.event_root.glob('event*'), key=_event_index)
        except OSError:
            log.debug('cannot list %s', self.event_root)
            return []
        return [str(path) for path in candidates if os.access(path, os.R_OK)]

    def _open_paths(self, paths: Iterable[str | os.PathLike[str]]) -> None:
        opened = 0
        for raw_path in paths:
            path = Path(os.fspath(raw_path))
            name = _read_device_name(path, self.sysfs_root)
            if name is None and not path.exists():
                log.debug('skipping missing input device %s', path)
                continue
            if _is_excluded(name, self.excluded_names):
                log.debug('skipping agent input device %s (%r)', path, name)
                continue
            try:
                fd = os.open(path, os.O_RDONLY | os.O_NONBLOCK)
            except OSError as exc:
                log.debug('cannot open input device %s: %s', path, exc)
                continue
            with self._fd_lock:
                self._devices[fd] = name or ''
                self._buffers[fd] = b''
            opened += 1
        self._mode = 'paths' if opened else 'none'
        if opened:
            log.debug('watching %d input device(s) for human takeover', opened)

    def _read_events(self, timeout_s: float) -> list[tuple[str, InputEvent]]:
        if self._mode == 'paths':
            return self._read_device_events(timeout_s)
        if self._mode == 'events':
            return self._read_injected_events(timeout_s)
        if timeout_s > 0 and not self._stop.is_set():
            self._stop.wait(timeout_s)
        return []

    def _read_injected_events(self, timeout_s: float) -> list[tuple[str, InputEvent]]:
        events: list[tuple[str, InputEvent]] = []
        iterator = self._event_iterator
        if iterator is not None:
            consumed = 0
            try:
                while consumed < EVENT_READ_CAP:
                    consumed += 1
                    pair = self._normalize_event(next(iterator))
                    if pair is not None:
                        events.append(pair)
            except StopIteration:
                self._event_iterator = None
            except Exception:  # noqa: BLE001 - an injected source must not kill the watch
                log.exception('injected input event source failed')
                self._event_iterator = None
        if not events and timeout_s > 0 and not self._stop.is_set():
            self._stop.wait(timeout_s)
        return events

    def _read_device_events(self, timeout_s: float) -> list[tuple[str, InputEvent]]:
        fds = list(self._devices)
        if not fds:
            if timeout_s > 0 and not self._stop.is_set():
                self._stop.wait(timeout_s)
            return []
        try:
            ready, _, _ = select.select(fds, [], [], timeout_s)
        except (OSError, ValueError):
            log.warning('select over input devices failed; closing them', exc_info=True)
            self._close_all()
            return []
        events: list[tuple[str, InputEvent]] = []
        for fd in ready:
            name = self._devices.get(fd)
            if name is None:
                continue
            try:
                chunk = os.read(fd, _READ_CHUNK)
            except BlockingIOError:
                continue
            except OSError:
                log.debug('input device fd %d went away', fd, exc_info=True)
                self._close_fd(fd)
                continue
            if not chunk:
                self._close_fd(fd)
                continue
            buffer = self._buffers.get(fd, b'') + chunk
            complete = len(buffer) - len(buffer) % INPUT_EVENT_SIZE
            for offset in range(0, complete, INPUT_EVENT_SIZE):
                record = buffer[offset:offset + INPUT_EVENT_SIZE]
                events.append((name, InputEvent.from_bytes(record)))
            self._buffers[fd] = buffer[complete:]
        return events

    def _normalize_event(self, item: Any) -> tuple[str, InputEvent] | None:
        if isinstance(item, InputEvent):
            return '', item
        if (isinstance(item, (tuple, list)) and len(item) >= 2
                and isinstance(item[0], (str, os.PathLike))):
            raw_name = os.fspath(item[0])
            event = _as_input_event(item[1])
            if event is None:
                return None
            if '/' in raw_name or os.path.exists(raw_name):
                name = _read_device_name(raw_name, self.sysfs_root)
                if name is None:
                    name = Path(raw_name).name
            else:
                name = raw_name
            return name, event
        event = _as_input_event(item)
        if event is None:
            log.debug('ignoring malformed injected input event %r', item)
            return None
        return '', event

    def _handle_event(self, name: str, event: InputEvent) -> bool:
        if event.type != EV_KEY or event.code not in MOUSE_BUTTONS or event.value != 1:
            return False
        if _is_excluded(name, self.excluded_names):
            log.debug('ignoring mouse button from agent device %r', name)
            return False
        button = BUTTON_LABELS.get(event.code, event.code)
        return self._fire(f'mouse button {button} pressed on {name or "unknown device"}')

    # -- position signal ----------------------------------------------------
    def _check_position(self) -> bool:
        try:
            position = self.pos_provider()
        except Exception:  # noqa: BLE001 - a failing bridge must not kill the watch
            log.debug('cursor provider failed', exc_info=True)
            return False
        if position is None:
            return False
        try:
            x, y = float(position[0]), float(position[1])
        except (TypeError, ValueError, IndexError):
            log.debug('cursor provider returned %r', position)
            return False
        with self._lock:
            expected = self._expected
            noted_at = self._last_note
            if expected is None:
                self._expected = (x, y)
                return False
        if time.monotonic() - noted_at < self.settle_s:
            return False
        dx = x - expected[0]
        dy = y - expected[1]
        distance = math.hypot(dx, dy)
        if distance <= self.move_px:
            return False
        return self._fire(f'cursor moved {distance:.0f}px from ({expected[0]:.0f}, '
                          f'{expected[1]:.0f}) to ({x:.0f}, {y:.0f})')

    # -- shared plumbing ----------------------------------------------------
    def _fire(self, reason: str) -> bool:
        with self._lock:
            if self._taken:
                return False
            self._taken = True
            self._reason = reason
        log.info('human takeover detected: %s', reason)
        self._fired.set()
        callback = self._callback
        if callback is not None:
            self._invoke(callback, reason)
        return True

    def _invoke(self, callback: TakeoverCallback, reason: str) -> None:
        try:
            callback(reason)
        except Exception:  # noqa: BLE001 - a bad callback must not kill the watcher
            log.exception('takeover callback failed')

    def _run(self) -> None:
        try:
            self._ensure_prepared()
            next_position = 0.0
            while not self._stop.is_set():
                now = time.monotonic()
                if next_position > now:
                    wait_s = min(self.poll_s, next_position - now)
                else:
                    wait_s = 0.0
                for name, event in self._read_events(wait_s):
                    if self._handle_event(name, event):
                        return
                    if self._stop.is_set():
                        return
                now = time.monotonic()
                if now >= next_position:
                    if self._check_position():
                        return
                    next_position = now + self.poll_s
        except Exception:  # noqa: BLE001 - the watchdog thread must never die loudly
            log.exception('takeover watch stopped unexpectedly')
        finally:
            self._close_all()

    def _close_fd(self, fd: int) -> None:
        with self._fd_lock:
            if self._devices.pop(fd, None) is None:
                return
            self._buffers.pop(fd, None)
        with contextlib.suppress(OSError):
            os.close(fd)

    def _close_all(self) -> None:
        with self._fd_lock:
            fds = list(self._devices)
        for fd in fds:
            self._close_fd(fd)


class SessionLockError(RuntimeError):
    '''Raised when the context-manager form cannot take the session lock.'''


def lock_path() -> Path:
    '''Path of the per-desktop session lock file.

    Preferred location is XDG_RUNTIME_DIR; when that is unset or missing the
    file goes to /tmp.
    '''
    runtime_dir = os.environ.get('XDG_RUNTIME_DIR')
    base = Path(runtime_dir) if runtime_dir and Path(runtime_dir).is_dir() else Path('/tmp')
    return base / LOCK_NAME


def _pid_alive(pid: int) -> bool:
    if pid <= 0:
        return False
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    except OSError:
        return False
    return True


class SessionLock:
    '''One dshcu session per desktop, claimed through a small pid file.

    The file contains ``<pid> <timestamp>``.  :meth:`acquire` refuses a live
    owner, but takes over a lock whose pid is dead or whose timestamp is more
    than 12 hours old (a machine that rebooted or a process that was killed).
    The context-manager form raises :class:`SessionLockError` instead of
    returning False.
    '''

    def __init__(
        self,
        path: str | os.PathLike[str] | None = None,
        *,
        stale_after_s: float = LOCK_TTL_S,
    ) -> None:
        self.path = Path(path) if path is not None else lock_path()
        self.stale_after_s = max(0.0, float(stale_after_s))
        self._held = False
        self._inode: int | None = None

    @property
    def held(self) -> bool:
        '''True while this instance owns the lock file.'''
        return self._held

    def read_holder(self) -> tuple[int, float] | None:
        '''Return (pid, timestamp) of the current owner, or None if unreadable.'''
        try:
            text = self.path.read_text(encoding='utf-8', errors='replace')
        except OSError:
            return None
        parts = text.split()
        if not parts:
            return None
        try:
            pid = int(parts[0])
        except ValueError:
            return None
        stamp: float | None = None
        if len(parts) >= 2:
            try:
                stamp = float(parts[1])
            except ValueError:
                stamp = None
        if stamp is None:
            with contextlib.suppress(OSError):
                stamp = self.path.stat().st_mtime
        return pid, (stamp if stamp is not None else time.time())

    def _is_stale(self, holder: tuple[int, float] | None) -> bool:
        if holder is None:
            return True
        pid, stamp = holder
        if not _pid_alive(pid):
            return True
        return time.time() - stamp > self.stale_after_s

    def acquire(self, timeout_s: float = 0.0) -> bool:
        '''Take the lock, waiting up to ``timeout_s`` for a live owner to exit.'''
        if self._held:
            return True
        deadline = time.monotonic() + max(0.0, float(timeout_s))
        while True:
            if self._try_acquire():
                return True
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            time.sleep(min(_ACQUIRE_POLL_S, remaining))

    def _try_acquire(self) -> bool:
        with contextlib.suppress(OSError):
            self.path.parent.mkdir(parents=True, exist_ok=True)
        for _ in range(_MAX_ACQUIRE_ATTEMPTS):
            try:
                before = self.path.stat()
            except FileNotFoundError:
                before = None
            except OSError:
                return False
            holder = self.read_holder()
            if holder is not None and not self._is_stale(holder):
                log.debug('session lock %s is held by pid %d', self.path, holder[0])
                return False
            if holder is not None:
                log.warning('taking over stale session lock %s (pid %d)', self.path, holder[0])
            elif before is not None:
                # The file exists but carries no usable pid/time (corrupt or
                # truncated): nobody can own it, so treat it like a stale lock.
                log.warning('removing unreadable session lock %s', self.path)
            if before is not None:
                try:
                    after = self.path.stat()
                except FileNotFoundError:
                    after = None
                except OSError:
                    return False
                if (after is not None
                        and (after.st_ino != before.st_ino
                             or after.st_mtime_ns != before.st_mtime_ns)):
                    continue
                try:
                    self.path.unlink()
                except FileNotFoundError:
                    pass
                except OSError as exc:
                    log.warning('cannot remove stale session lock %s: %s', self.path, exc)
                    return False
            try:
                fd = os.open(self.path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, LOCK_FILE_MODE)
            except FileExistsError:
                continue
            except OSError as exc:
                log.warning('cannot create session lock %s: %s', self.path, exc)
                return False
            inode: int | None = None
            try:
                payload = f'{os.getpid()} {time.time():.3f}\n'.encode('ascii')
                os.write(fd, payload)
                inode = os.fstat(fd).st_ino
            except OSError as exc:
                log.warning('cannot write session lock %s: %s', self.path, exc)
                with contextlib.suppress(OSError):
                    self.path.unlink()
                return False
            finally:
                with contextlib.suppress(OSError):
                    os.close(fd)
            self._inode = inode
            self._held = True
            log.info('session lock %s acquired by pid %d', self.path, os.getpid())
            return True
        return False

    def release(self) -> None:
        '''Drop the lock if this instance still owns the file.'''
        if not self._held:
            return
        self._held = False
        inode, self._inode = self._inode, None
        try:
            info = self.path.stat()
        except FileNotFoundError:
            return
        except OSError as exc:
            log.warning('cannot stat session lock %s: %s', self.path, exc)
            return
        if inode is not None and info.st_ino != inode:
            log.warning('session lock %s was replaced; leaving it alone', self.path)
            return
        try:
            self.path.unlink()
        except FileNotFoundError:
            return
        except OSError as exc:
            log.warning('cannot remove session lock %s: %s', self.path, exc)
            return
        log.info('session lock %s released', self.path)

    def __enter__(self) -> SessionLock:
        if not self.acquire():
            holder = self.read_holder()
            detail = f'pid {holder[0]}' if holder is not None else 'unknown owner'
            raise SessionLockError(f'a dshcu session already owns {self.path} ({detail})')
        return self

    def __exit__(self, *exc_info: object) -> None:
        self.release()

    def __del__(self) -> None:
        with contextlib.suppress(Exception):
            self.release()


_KEY_NAMES: dict[int, str] | None = None


def _key_names() -> dict[int, str]:
    '''Best-effort evdev code -> keyboard.KEYS label map, cached.'''
    global _KEY_NAMES
    if _KEY_NAMES is None:
        names: dict[int, str] = {}
        try:
            from .keyboard import KEYS  # noqa: PLC0415 - keep watch importable on its own
        except Exception:  # noqa: BLE001 - the report must work without the keyboard backend
            KEYS = {}
        for label, code in KEYS.items():
            names.setdefault(int(code), label)
        _KEY_NAMES = names
    return _KEY_NAMES


def _button_label(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        number = int(value)
    except (TypeError, ValueError):
        return str(value)
    return BUTTON_LABELS.get(number, f'BTN_{number}')


def _key_label(value: Any) -> str:
    if isinstance(value, str):
        return value
    try:
        code = int(value)
    except (TypeError, ValueError):
        return str(value)
    return _key_names().get(code, f'KEY_{code}')


def _iter_held_values(state: Any) -> Iterable[Any]:
    '''Yield the pressed entries of a set/list/mapping tracked by an input object.'''
    if isinstance(state, Mapping):
        for key, pressed in state.items():
            if pressed:
                yield key
        return
    if isinstance(state, (set, frozenset, list, tuple)):
        yield from state


def _safe_getattr(obj: Any, name: str) -> Any:
    try:
        return getattr(obj, name)
    except Exception:  # noqa: BLE001 - properties of foreign objects may raise
        return None


def _collect_state(obj: Any, buttons: set[str], keys: set[str], seen: set[int],
                   depth: int) -> None:
    if obj is None or depth > _MAX_SOURCE_DEPTH:
        return
    if isinstance(obj, (list, tuple, set, frozenset)):
        for item in obj:
            _collect_state(item, buttons, keys, seen, depth + 1)
        return
    marker = id(obj)
    if marker in seen:
        return
    seen.add(marker)
    for attribute, label in (('_left', 'left'), ('_right', 'right'),
                             ('_middle', 'middle'), ('_middle_down', 'middle')):
        if _safe_getattr(obj, attribute):
            buttons.add(label)
    for attribute in ('_buttons', 'pressed_buttons'):
        for value in _iter_held_values(_safe_getattr(obj, attribute)):
            buttons.add(_button_label(value))
    for attribute in ('_down', '_keys', 'pressed_keys'):
        for value in _iter_held_values(_safe_getattr(obj, attribute)):
            keys.add(_key_label(value))
    # Input state usually lives one level down: Desktop.keyboard,
    # Desktop.input_device, Stack.desktop.
    for attribute in ('keyboard', 'input_device', 'pointer', 'desktop'):
        child = _safe_getattr(obj, attribute)
        if child is not None and child is not obj:
            _collect_state(child, buttons, keys, seen, depth + 1)


def stuck_input_report(source: object | Iterable[object] | None = None) -> dict[str, list[str]]:
    '''Report buttons and keys an input object still believes are held.

    ``source`` is any dshcu input backend or aggregate (UinputInput,
    UinputKeyboard, DshcuDesktop, Stack), a list of them, or None for an empty
    report.  The object is only inspected, never touched: the report exists
    so a supervisor can decide to call release_all after a crash without
    reaching into another process.
    '''
    buttons: set[str] = set()
    keys: set[str] = set()
    _collect_state(source, buttons, keys, set(), 0)
    return {'buttons': sorted(buttons), 'keys': sorted(keys)}
