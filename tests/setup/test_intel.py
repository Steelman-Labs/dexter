import json
import subprocess
import threading
from pathlib import Path
from unittest.mock import Mock

import pytest

from dexter_setup import install, windows
from dexter_setup.install import InstallCancelled, Installer, InstallError, Layout
from dexter_setup.local_server import LocalServer, LocalServerError
from dexter_setup.settings import INTEL_GPU
from vla_client.session import ProbeOutcome, ProbeResult

LOCK = b"""[[package]]
name = "torch"
version = "2.10.0+cu128"
wheels = [{url="https://invalid.example/torch-2.10.0-cp313-cp313-win_amd64.whl"}]
[[package]]
name = "torchvision"
version = "0.25.0+cu128"
[[package]]
name = "torch"
version = "2.11.0"
"""
VERSION = "0.1.2"
FOLDER = VERSION + "-xpu"


@pytest.mark.parametrize(
    "names, offered",
    [(["Intel UHD Graphics"], False), (["NVIDIA GPU", "Intel(R) Arc(TM) B390 GPU"], True), ([], False)],
)
def test_setup_looks_for_arc_across_windows_adapters(monkeypatch, names, offered):
    def enumerate_device(_display, index, info, _flags):
        if index == len(names):
            return False
        info._obj.DeviceString = names[index]
        return True

    monkeypatch.setattr(windows, "sys", Mock(platform="win32"))
    monkeypatch.setattr(windows.platform, "machine", lambda: "AMD64")
    library = Mock(EnumDisplayDevicesW=enumerate_device)
    monkeypatch.setattr(windows.ctypes, "WinDLL", Mock(return_value=library), raising=False)
    assert windows.intel_arc_available() is offered


@pytest.mark.parametrize("error", [OSError(), subprocess.TimeoutExpired("nvidia-smi", 30)])
def test_bad_nvidia_driver_does_not_hide_intel(monkeypatch, error):
    monkeypatch.setattr(windows.platform, "system", lambda: "Windows")
    monkeypatch.setattr(windows, "intel_arc_available", lambda: True)
    cuda = Mock(side_effect=error)
    with pytest.raises(LocalServerError):
        windows.WindowsHooks(cuda).device()
    assert windows.WindowsHooks(cuda, intel=True).device() == INTEL_GPU
    assert cuda.call_count == 1


@pytest.mark.parametrize("status", [ProbeOutcome.FOUND, ProbeOutcome.BUSY, ProbeOutcome.KEY_REFUSED])
def test_existing_server_is_never_reused_for_intel(tmp_path, status):
    hooks = Mock()
    hooks.device.return_value = INTEL_GPU
    server = LocalServer(hooks, ["unused"], tmp_path, probe=lambda *_: ProbeResult(status, "test"))
    with pytest.raises(LocalServerError, match="Another server"):
        server.ensure_running(1, Mock())
    hooks.spawn.assert_not_called()


@pytest.fixture
def installer(tmp_path, monkeypatch):
    layout = Layout(tmp_path)
    remote = Mock()
    remote.lock.return_value = LOCK
    remote.model_files.return_value = {}
    remote.tree_bytes.return_value = 200
    hooks = Mock()
    hooks.device.return_value = INTEL_GPU
    obj = Installer(hooks, layout, "uv", remote, VERSION, system="Windows", machine="AMD64")
    cuda = layout.release(VERSION)
    cuda.mkdir(parents=True)
    layout.ready_file(VERSION).write_text(json.dumps({"device": "cuda:0", "version": VERSION}))
    layout.current.write_text(VERSION)
    server = layout.release(FOLDER) / "server"
    server.mkdir(parents=True)
    (server / "pyproject.toml").touch()
    (server / install.XPU_REQUIREMENTS).touch()
    (server / "dexter_server").mkdir()
    (server / "dexter_server" / "intel.py").touch()
    (server / "uv.lock").write_bytes(LOCK)
    monkeypatch.setattr(install.httpx, "head", Mock(side_effect=AssertionError("queried CUDA")))
    return obj


def fake_env(server):
    env = server / ".venv"
    (env / "Scripts").mkdir(parents=True)
    (env / "Scripts" / "dexter-server.exe").touch()
    (env / "pyvenv.cfg").touch()


def test_windows_builds_and_retry_without_touching_cuda(installer):
    obj = installer
    obj.step = Mock()
    result = obj.install(Mock(), threading.Event())
    assert result.device == INTEL_GPU
    assert obj.layout.current.read_text().strip() == FOLDER
    assert obj.layout.ready_file(VERSION).is_file()
    assert not obj.plan().ready
    fake_env(result.server_dir)
    assert obj.working() == result
    assert obj.plan().ready
    obj.install(Mock(), threading.Event())
    steps = [c.args for c in obj.step.call_args_list]
    assert [s[0] for s in steps] == [
        "server packages",
        "Intel XPU packages",
        "server dependencies",
        "Intel GPU check",
        "model download",
        "prediction",
    ]
    assert steps[0][1][-4:] == ["--no-install-package", "torch", "--no-install-package", "torchvision"]
    assert "--torch-backend=xpu" in steps[1][1]
    assert "--no-deps" in steps[1][1]
    assert "--require-hashes" in steps[1][1]
    assert steps[1][1][-1] == str(result.server_dir / install.XPU_REQUIREMENTS)
    assert steps[2][1][1:3] == ["pip", "check"]
    assert all("--no-sync" in s[1] for s in steps[3:])
    assert steps[-1][1][-1] == INTEL_GPU
    (result.server_dir / ".venv" / "Scripts" / "dexter-server.exe").unlink()
    assert not obj.plan().ready


@pytest.mark.parametrize("failed_step", ["Intel XPU packages", "server dependencies", "Intel GPU check", "prediction"])
def test_failed_xpu_install_keeps_cuda(installer, failed_step):
    steps = []

    def step(name, *_args):
        steps.append(name)
        if name == failed_step:
            raise InstallError(name)

    installer.step = step
    with pytest.raises(InstallError):
        installer.install(Mock(), threading.Event())
    assert not installer.layout.ready_file(FOLDER).exists()
    assert installer.layout.current.read_text() == VERSION
    assert installer.layout.ready_file(VERSION).is_file()
    if failed_step != "prediction":
        assert "model download" not in steps


def test_failed_repair_invalidates_old_ready_file(installer):
    layout = installer.layout
    marker = layout.ready_file(FOLDER)
    marker.write_text(json.dumps({"device": INTEL_GPU, "version": VERSION}))
    assert not installer.plan().ready

    def step(name, *_args):
        if name == "server packages":
            fake_env(layout.release(FOLDER) / "server")
        else:
            raise InstallError(name)

    installer.step = step
    with pytest.raises(InstallError):
        installer.install(Mock(), threading.Event())
    assert not marker.exists()
    assert not installer.plan().ready
    assert layout.current.read_text() == VERSION


def test_cancel_before_packages(installer):
    event = threading.Event()
    event.set()
    with pytest.raises(InstallCancelled):
        installer.install(Mock(), event)
    installer.hooks.spawn.assert_not_called()
    assert installer.layout.current.read_text() == VERSION
    assert not installer.layout.ready_file(FOLDER).exists()


def test_the_xpu_wheels_must_fit_after_unpacking(installer):
    installer.free_space = lambda _path: 4_000_000_000
    with pytest.raises(InstallError, match="free space"):
        installer.install(Mock(), threading.Event())
    installer.hooks.spawn.assert_not_called()


def test_old_release_without_arc_files_fails_before_sync(installer):
    server = installer.layout.release(FOLDER) / "server"
    (server / install.XPU_REQUIREMENTS).unlink()

    def fetch(_version, target):
        (target / "server").mkdir(parents=True)
        (target / "server" / "pyproject.toml").touch()

    installer.remote.fetch_source.side_effect = fetch
    with pytest.raises(InstallError, match="does not include Intel Arc"):
        installer.install(Mock(), threading.Event())
    installer.hooks.spawn.assert_not_called()
    assert installer.layout.current.read_text() == VERSION


@pytest.mark.parametrize("report", [True, False])
def test_server_must_report_the_selected_gpu_on_start(tmp_path, make_hooks, probes, report):
    hooks = make_hooks(INTEL_GPU)
    start = hooks.spawn
    label = "Intel Arc A770 (xpu:1)"

    def spawn(command, log):
        assert command[-2] == "--device-report"
        if report:
            Path(command[-1]).write_text(label, encoding="utf-8")
        return start(command, log)

    hooks.spawn = spawn
    probe = probes(ProbeOutcome.NONE, ProbeOutcome.FOUND)
    server = LocalServer(hooks, ["server"], tmp_path, probe=probe)
    if report:
        assert server.ensure_running(1, Mock()) == label
        assert server.ensure_running(1, Mock()) is None
        assert len(hooks.spawned) == 1
    else:
        with pytest.raises(LocalServerError, match="did not report"):
            server.ensure_running(1, Mock())
        assert hooks.stopped == [server.process]
