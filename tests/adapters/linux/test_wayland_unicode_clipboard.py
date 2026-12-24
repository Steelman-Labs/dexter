"""Verify the clipboard against a private KWin. No input devices are used."""

import gc
import os
import selectors
import shutil
import signal
import subprocess
import sys
import time
from threading import Event, Thread

import pytest

from dexter_adapter_linux import clipboard
from dexter_adapter_linux.clipboard import owner

pytestmark = [pytest.mark.integration, pytest.mark.skipif(sys.platform != "linux", reason="requires KWin")]


@pytest.fixture
def compositor(tmp_path, monkeypatch):
    for program in ("kwin_wayland", "dbus-run-session", "wl-copy", "wl-paste"):
        if shutil.which(program) is None:
            pytest.skip(f"missing {program}")
    env = {
        "HOME": str(tmp_path),
        "XDG_RUNTIME_DIR": str(tmp_path),
        "PATH": os.environ["PATH"],
        "LANG": "C.UTF-8",
        "LIBGL_ALWAYS_SOFTWARE": "1",
    }
    socket = "wl-test"
    command = [
        "dbus-run-session",
        "--",
        "kwin_wayland",
        "--virtual",
        "--no-lockscreen",
        "--no-kactivities",
        "--no-global-shortcuts",
        "--socket",
        socket,
    ]
    with subprocess.Popen(command, env=env, start_new_session=True) as server:
        try:
            deadline = time.monotonic() + 10
            while not (tmp_path / socket).is_socket():
                assert server.poll() is None, "private KWin failed to start"
                assert time.monotonic() < deadline, "private KWin timed out"
                time.sleep(0.05)
            env["WAYLAND_DISPLAY"] = socket
            monkeypatch.setenv("WAYLAND_DISPLAY", socket)
            monkeypatch.setenv("XDG_RUNTIME_DIR", str(tmp_path))
            monkeypatch.delenv("WAYLAND_SOCKET", raising=False)
            monkeypatch.setattr(clipboard, "RESTORE_DELAY_S", 0.0)
            yield env
        finally:
            if server.poll() is None:
                os.killpg(server.pid, signal.SIGTERM)


def test_unicode_paste_restores_all_mime_bytes_and_respects_new_copies(compositor):
    client = pytest.importorskip("pywayland.client")
    manager = pytest.importorskip("pywayland.protocol.ext_data_control_v1").ExtDataControlManagerV1
    seat = pytest.importorskip("pywayland.protocol.wayland").WlSeat
    text = "Снег ❄\n雪".encode()

    def read(mime="text/plain"):
        return subprocess.run(
            ["wl-paste", "--no-newline", "--type", mime], capture_output=True, timeout=3, env=compositor
        )

    def check(keys, stopped):
        assert keys == ("ctrl", "v")
        assert read().stdout == text

    def replace(keys, stopped):
        assert keys == ("ctrl", "v")
        assert read().stdout == text
        subprocess.run(["wl-copy", "--type", "text/plain"], input=b"new", check=True, timeout=3, env=compositor)

    assert read().returncode != 0
    with pytest.raises(RuntimeError, match="No Wayland client read"):
        clipboard.paste_text(text.decode(), Event(), lambda keys, stopped: None)
    assert read().returncode != 0
    clipboard.paste_text(text.decode(), Event(), check)
    assert read().returncode != 0

    # A history manager can read the offer before the target gets Ctrl+V.
    with clipboard._owner() as pending:
        assert clipboard._publish(pending, text.decode(), Event())
        assert read().stdout == text
        with pytest.raises(RuntimeError, match="No Wayland client read"):
            clipboard._paste(pending, Event(), lambda keys, stopped: None)
    assert read().returncode != 0

    with clipboard._owner() as pending:
        assert clipboard._publish(pending, text.decode(), Event())
        assert read().stdout == text
        clipboard._paste(pending, Event(), check)
    assert read().returncode != 0

    original = {
        "text/plain": b"original",
        "text/html": b"<b>original</b>",
        "application/x-empty": b"",
        "application/octet-stream": bytes(range(256)) * 5000,
    }
    with client.Display() as display, selectors.DefaultSelector() as loop:
        source = owner.Owner(display, loop, manager, seat)
        gc.collect()  # Offer dispatch still needs a live registry after initialization.
        source.set_selection(original)
        loop.register(display.get_fd(), selectors.EVENT_READ, "display")

        done = Event()

        def serve():
            while source.source is not None and not done.is_set():
                for key, _ in loop.select(timeout=0.1):
                    if key.data == "display":
                        display.dispatch(block=True)
                        display.flush()
                    else:
                        owner.write_chunk(loop, key)

        thread = Thread(target=serve, daemon=True)
        thread.start()
        try:
            clipboard.paste_text(text.decode(), Event(), check)
        finally:
            done.set()
            thread.join(timeout=3)
        assert not thread.is_alive()
    for mime, data in original.items():
        restored = read(mime)
        assert restored.returncode == 0
        assert restored.stdout == data
    clipboard.paste_text(text.decode(), Event(), replace)
    assert read().stdout == b"new"

    # A copy between snapshot and publication must also win the race.
    with clipboard._owner() as pending:
        assert clipboard._status(pending) == "saved"
        subprocess.run(["wl-copy", "--type", "text/plain"], input=b"newer", check=True, timeout=3, env=compositor)
        pending.stdin.write(b'"attempt"\n')
        pending.stdin.flush()
        assert "changed" in clipboard._status(pending)
    assert read().stdout == b"newer"
