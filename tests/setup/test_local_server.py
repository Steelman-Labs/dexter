import os
import sys
import time

import pytest

from dexter_setup.local_server import (
    LocalServer,
    LocalServerError,
    LocalServerHooks,
    ServerStart,
    server_command,
    server_source,
)
from dexter_setup.mac import MLX_DEVICE, MacHooks
from vla_client.session import ProbeOutcome, ProbeResult

FOUND, NONE = ProbeOutcome.FOUND, ProbeOutcome.NONE
COMMAND = ["server", "--flag"]


class MacHooksOnAppleSilicon(MacHooks):
    def device(self) -> str:
        return MLX_DEVICE


def make(hooks, probe, logs, **extra):
    return LocalServer(hooks, COMMAND, logs, probe, "ws://127.0.0.1:9/ws", poll_s=0.01, **extra)


def test_fake_hooks_satisfy_the_protocol(hooks):
    assert isinstance(hooks, LocalServerHooks)
    assert isinstance(MacHooks(), LocalServerHooks)


def test_the_server_starts_on_demand_and_logs_to_a_file(hooks, probes, tmp_path, log_files):
    server = make(hooks, probes(NONE, NONE, FOUND), tmp_path / "logs")
    waits = []
    assert server.ensure_running(5.0, waits.append) is ServerStart.STARTED
    assert [command for command, _ in hooks.spawned] == [COMMAND]
    assert hooks.log_was_open == [True]
    [log] = log_files(tmp_path / "logs")
    assert log.read_bytes() == b"server output\n"
    assert server.log_path == log
    assert len(waits) == 1


def test_a_server_that_was_already_running_is_used_and_never_stopped(hooks, probes, tmp_path):
    server = make(hooks, probes(FOUND), tmp_path)
    assert server.ensure_running(5.0, lambda waited: None) is ServerStart.REUSED
    server.close()
    assert hooks.spawned == []
    assert hooks.stopped == []


def test_a_busy_server_counts_as_running(hooks, probes, tmp_path):
    server = make(hooks, probes(ProbeOutcome.BUSY), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    assert hooks.spawned == []


def test_close_stops_the_server_this_object_started(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE, FOUND), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    server.close()
    assert hooks.stopped == [hooks.spawned[0][1]]


def test_close_twice_stops_once(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE, FOUND), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    server.close()
    server.close()
    assert len(hooks.stopped) == 1


def test_close_before_any_start_does_nothing(hooks, probes, tmp_path):
    make(hooks, probes(NONE), tmp_path).close()
    assert hooks.stopped == []


def test_a_running_server_of_ours_is_not_started_again(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE, FOUND), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    assert server.ensure_running(5.0, lambda waited: None) is ServerStart.ALREADY_OURS
    assert len(hooks.spawned) == 1


@pytest.mark.parametrize("code", [0, 1])
def test_a_server_that_exited_is_started_again(hooks, probes, tmp_path, code):
    server = make(hooks, probes(NONE, FOUND, NONE, FOUND), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    hooks.spawned[0][1].exit(code)
    assert server.ensure_running(5.0, lambda waited: None) is ServerStart.STARTED
    assert len(hooks.spawned) == 2
    assert hooks.stopped == []


def test_a_restart_in_the_same_second_preserves_the_previous_log(hooks, probes, tmp_path, monkeypatch):
    monkeypatch.setattr("dexter_setup.local_server.stamp", lambda: "20261222T040000Z")
    server = make(hooks, probes(NONE, FOUND, NONE, FOUND), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    first_log = server.log_path
    assert first_log is not None
    with first_log.open("ab") as out:
        out.write(b"first server failed\n")
    hooks.spawned[0][1].exit(1)

    assert server.ensure_running(5.0, lambda waited: None) is ServerStart.STARTED
    assert server.log_path != first_log
    assert first_log.read_bytes() == b"server output\nfirst server failed\n"
    assert server.log_path.read_bytes() == b"server output\n"


def test_a_server_of_ours_that_is_stopping_is_replaced(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE, FOUND, NONE, FOUND), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    assert server.ensure_running(5.0, lambda waited: None) is ServerStart.STARTED
    assert len(hooks.spawned) == 2
    assert hooks.stopped == [hooks.spawned[0][1]]


def test_after_ours_exited_a_server_someone_else_started_is_used_and_never_stopped(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE, FOUND), tmp_path)
    server.ensure_running(5.0, lambda waited: None)
    hooks.spawned[0][1].exit(0)
    assert server.ensure_running(5.0, lambda waited: None) is ServerStart.REUSED
    server.close()
    assert len(hooks.spawned) == 1
    assert hooks.stopped == []


def test_a_server_that_exits_while_starting_reports_its_code_and_log(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE), tmp_path)

    def exit_on_wait(waited):
        hooks.spawned[0][1].exit(3)

    with pytest.raises(LocalServerError, match=r"code 3.*dexter-server-.*\.log"):
        server.ensure_running(5.0, exit_on_wait)


def test_a_server_that_never_answers_is_stopped_and_reported(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE), tmp_path)
    with pytest.raises(LocalServerError, match=r"did not answer within 0 s.*\.log"):
        server.ensure_running(0.05, lambda waited: None)
    assert hooks.stopped == [hooks.spawned[0][1]]


def test_cancelling_during_the_wait_stops_the_server_and_raises(hooks, probes, tmp_path):
    server = make(hooks, probes(NONE), tmp_path)

    def cancel(waited):
        raise KeyboardInterrupt

    with pytest.raises(KeyboardInterrupt):
        server.ensure_running(5.0, cancel)
    assert hooks.stopped == [hooks.spawned[0][1]]


def test_a_device_error_is_raised_before_anything_starts(make_hooks, probes, tmp_path):
    hooks = make_hooks(device=None)
    server = make(hooks, probes(NONE), tmp_path / "logs")
    with pytest.raises(LocalServerError, match="no supported device"):
        server.ensure_running(5.0, lambda waited: None)
    assert hooks.spawned == []
    assert not (tmp_path / "logs").exists()


def test_a_device_error_is_raised_even_when_a_server_answers(make_hooks, probes, tmp_path):
    server = make(make_hooks(device=None), probes(FOUND), tmp_path)
    with pytest.raises(LocalServerError):
        server.ensure_running(5.0, lambda waited: None)


def test_the_server_command_names_the_device_the_loopback_address_and_the_idle_stop(monkeypatch):
    monkeypatch.setenv("UV", "/bin/uv")
    command = server_command("src", "mlx")
    assert command[:3] == ["/bin/uv", "tool", "run"]
    assert command[command.index("--from") + 1] == "src"
    assert command[-8:] == ["--host", "127.0.0.1", "--port", "8765", "--device", "mlx", "--idle-stop-min", "15"]


def test_the_server_command_needs_uv(monkeypatch):
    monkeypatch.delenv("UV", raising=False)
    with pytest.raises(LocalServerError, match="UV"):
        server_command("src", "mlx")


def test_the_server_source_pins_the_version():
    assert server_source("1.2.3").endswith("@v1.2.3#subdirectory=src/server")


def test_mac_device_is_mlx_on_apple_silicon(monkeypatch):
    monkeypatch.setattr("platform.system", lambda: "Darwin")
    monkeypatch.setattr("platform.machine", lambda: "arm64")
    monkeypatch.setattr("platform.mac_ver", lambda: ("14.2.1", ("", "", ""), ""))
    assert MacHooks().device() == "mlx"


@pytest.mark.parametrize(
    ("system", "machine", "version"),
    [("Linux", "arm64", "14.0"), ("Darwin", "x86_64", "14.0"), ("Darwin", "arm64", "13.6")],
)
def test_mac_device_refuses_other_computers(monkeypatch, system, machine, version):
    monkeypatch.setattr("platform.system", lambda: system)
    monkeypatch.setattr("platform.machine", lambda: machine)
    monkeypatch.setattr("platform.mac_ver", lambda: (version, ("", "", ""), ""))
    with pytest.raises(LocalServerError, match="Apple silicon"):
        MacHooks().device()


def alive(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    return True


def wait_for_file(path, seconds=10.0):
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        if path.exists() and path.read_text().strip():
            return path.read_text().strip()
        time.sleep(0.02)
    raise AssertionError(f"{path} stayed empty")


def test_mac_spawn_starts_a_new_session_and_stop_ends_the_whole_group(tmp_path):
    marker = tmp_path / "child.pid"
    script = f"sleep 60 & echo $! > {marker}; wait"
    hooks = MacHooks()
    with open(tmp_path / "log", "wb") as log:
        process = hooks.spawn(["sh", "-c", script], log)
    grandchild = int(wait_for_file(marker))
    assert os.getpgid(process.pid) == process.pid
    hooks.stop(process)
    assert process.poll() is not None
    deadline = time.monotonic() + 5
    while alive(grandchild) and time.monotonic() < deadline:
        time.sleep(0.02)
    assert not alive(grandchild)


def test_mac_stop_kills_a_process_that_ignores_sigterm(tmp_path):
    ready = tmp_path / "ready"
    script = f"import signal, time, pathlib; signal.signal(signal.SIGTERM, signal.SIG_IGN); pathlib.Path({str(ready)!r}).write_text('1'); time.sleep(60)"
    hooks = MacHooks(stop_within_s=0.3)
    with open(tmp_path / "log", "wb") as log:
        process = hooks.spawn([sys.executable, "-c", script], log)
    wait_for_file(ready)
    started = time.monotonic()
    hooks.stop(process)
    assert process.returncode == -9
    assert time.monotonic() - started < 5


def test_mac_stop_ignores_a_process_that_already_exited(tmp_path):
    hooks = MacHooks()
    with open(tmp_path / "log", "wb") as log:
        process = hooks.spawn([sys.executable, "-c", "pass"], log)
    process.wait()
    hooks.stop(process)


def test_a_real_server_process_starts_and_stops_through_local_server(tmp_path):
    ready = tmp_path / "ready"
    def probe(url, key):
        found = ready.exists()
        return ProbeResult(FOUND if found else NONE, "x")

    script = f"import pathlib, time; pathlib.Path({str(ready)!r}).write_text('1'); time.sleep(60)"
    server = LocalServer(MacHooksOnAppleSilicon(), [sys.executable, "-c", script], tmp_path / "logs", probe, "ws://x/ws", poll_s=0.02)
    server.ensure_running(10.0, lambda waited: None)
    process = server.process
    assert process.poll() is None
    server.close()
    assert process.poll() is not None
