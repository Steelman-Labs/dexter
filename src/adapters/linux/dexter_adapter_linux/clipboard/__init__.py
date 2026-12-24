"""Paste text via a temporary Wayland selection, with a single writer per process."""

import json
import os
import select
import subprocess
import sys
import threading
import time
import unicodedata
from collections.abc import Callable, Iterator, Sequence
from contextlib import contextmanager
from pathlib import Path
from threading import Event

OWNER = Path(__file__).with_name("owner.py")
PASTE_LOCK = threading.Lock()
# Clipboard managers read the selection too. A transfer alone cannot confirm
# that the receiving application has handled the keypress.
RESTORE_DELAY_S = 2.0
PASTE_GRACE_S = 0.25
STATUS_TIMEOUT_S = 8.0
STOP_POLL_S = 0.05


class ClipboardUnavailable(RuntimeError):
    """The backend is unavailable. No clipboard or keyboard change was attempted."""


def _status(owner: subprocess.Popen, stopped: Event | None = None) -> str:
    deadline = time.monotonic() + STATUS_TIMEOUT_S
    while time.monotonic() < deadline:
        if stopped is not None and stopped.is_set():
            return "cancelled"
        if select.select([owner.stdout], [], [], STOP_POLL_S)[0]:
            status = owner.stdout.readline().strip()
            if not status:
                raise RuntimeError("Wayland clipboard owner disconnected")
            return status.decode("utf-8")
    raise RuntimeError("Wayland clipboard owner timed out")


@contextmanager
def _owner() -> Iterator[subprocess.Popen]:
    # Never guess a socket or pass unrelated credentials to a process that
    # can outlive the session while serving the restored selection.
    env = {key: os.environ[key] for key in ("WAYLAND_DISPLAY", "XDG_RUNTIME_DIR") if key in os.environ}
    if not env.get("WAYLAND_DISPLAY"):
        raise ClipboardUnavailable("Wayland clipboard typing requires WAYLAND_DISPLAY")
    try:
        owner = subprocess.Popen(
            [sys.executable, "-B", str(OWNER)],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            bufsize=0,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
            env=env,
        )
    except OSError as error:
        raise ClipboardUnavailable("could not start the Wayland clipboard owner") from error
    try:
        yield owner
    finally:
        owner.stdin.close()
        owner.stdout.close()
        if owner.poll() is None:
            threading.Thread(target=owner.wait, daemon=True).start()


def _publish(owner: subprocess.Popen, text: str, stopped: Event) -> bool:
    status = _status(owner, stopped)
    if stopped.is_set():
        return False
    if status.startswith("unavailable: "):
        raise ClipboardUnavailable(status.removeprefix("unavailable: "))
    if status != "saved":
        raise RuntimeError(f"could not preserve the Wayland clipboard: {status}")
    owner.stdin.write(json.dumps(text, ensure_ascii=False).encode() + b"\n")
    owner.stdin.flush()
    if _status(owner) != "ready":
        raise RuntimeError("Wayland clipboard changed before the paste")
    return True


def _after_shortcut(status: str, started: int) -> bool:
    # Ignore reads that began before Ctrl+V, even if a large transfer finished later.
    if not status.startswith("sent "):
        raise RuntimeError("Wayland clipboard owner failed during transfer")
    return int(status[5:]) >= started


def _transfer(owner: subprocess.Popen, stopped: Event, started: int) -> bool:
    deadline = time.monotonic() + RESTORE_DELAY_S
    while not stopped.is_set() and time.monotonic() < deadline:
        if select.select([owner.stdout], [], [], STOP_POLL_S)[0]:
            if not _after_shortcut(_status(owner), started):
                continue
            # A clipboard manager may read the selection before the app does.
            stopped.wait(PASTE_GRACE_S)
            return True
    return False


def _paste(owner: subprocess.Popen, stopped: Event, press_keys) -> None:
    sent = False
    started = time.monotonic_ns()
    try:
        if not stopped.is_set():
            press_keys(("ctrl", "v"), stopped)
            sent = _transfer(owner, stopped, started)
    finally:
        # EOF also requests restoration if Dexter unexpectedly exits.
        owner.stdin.close()
        status = _status(owner)
        while status.startswith("sent "):
            sent |= _after_shortcut(status, started)
            status = _status(owner)
        if status not in ("restored", "changed"):
            raise RuntimeError("could not confirm Wayland clipboard restoration")
    if not sent and not stopped.is_set():
        raise RuntimeError("No Wayland client read the text after Ctrl+V. Check focus and the paste shortcut.")


def paste_text(
    text: str,
    stopped: Event,
    press_keys: Callable[[Sequence[str], Event], None],
) -> None:
    if not text or stopped.is_set():
        return
    if any(unicodedata.category(char) == "Cc" and char not in "\n\t" for char in text):
        raise ValueError("clipboard typing does not accept control characters other than newline and tab")
    while not PASTE_LOCK.acquire(timeout=STOP_POLL_S):
        if stopped.is_set():
            return
    try:
        if stopped.is_set():
            return
        with _owner() as owner:
            if not _publish(owner, text, stopped):
                return
            _paste(owner, stopped, press_keys)
    finally:
        PASTE_LOCK.release()
