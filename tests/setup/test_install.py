import io
import json
import stat
import subprocess
import sys
import tarfile
import threading
from pathlib import Path, PureWindowsPath

import httpx
import pytest

from dexter_setup.install import (
    HttpRemote,
    InstallCancelled,
    Installer,
    InstallError,
    Layout,
    cuda_device,
    environment_bytes,
    format_size,
    frozen_server_command,
    probe_script,
    run_command,
    uv_from_environment,
)
from dexter_setup.linux import LinuxHooks
from dexter_setup.local_server import LocalServerError

LOCK = """
version = 1

[[package]]
name = "torch"
version = "2.10.0+cu128"
wheels = [
    { url = "https://download.pytorch.org/whl/cu128/torch-2.10.0%2Bcu128-cp313-cp313-win_amd64.whl", hash = "sha256:aa", size = 3000 },
    { url = "https://download.pytorch.org/whl/cu128/torch-2.10.0%2Bcu128-cp313-cp313-manylinux_2_28_x86_64.whl", hash = "sha256:ab", size = 2000 },
]

[[package]]
name = "numpy"
version = "2.2.0"
wheels = [
    { url = "https://files.pythonhosted.org/numpy-2.2.0-cp313-cp313-win_amd64.whl", hash = "sha256:ba", size = 100 },
    { url = "https://files.pythonhosted.org/numpy-2.2.0-cp312-cp312-win_amd64.whl", hash = "sha256:bb", size = 999 },
    { url = "https://files.pythonhosted.org/numpy-2.2.0-cp313-cp313-manylinux_2_17_x86_64.manylinux2014_x86_64.whl", hash = "sha256:bc", size = 120 },
]

[[package]]
name = "click"
version = "8.1.0"
wheels = [
    { url = "https://files.pythonhosted.org/click-8.1.0-py3-none-any.whl", hash = "sha256:ca", size = 10 },
]

[[package]]
name = "pyabi"
version = "1.0"
wheels = [
    { url = "https://files.pythonhosted.org/pyabi-1.0-cp39-abi3-win_amd64.whl", hash = "sha256:da", size = 5 },
]

[[package]]
name = "sdistonly"
version = "1"
sdist = { url = "https://files.pythonhosted.org/sdistonly-1.tar.gz", hash = "sha256:ea", size = 7 }

[[package]]
name = "dexter-server"
version = "0.1.0"
source = { editable = "." }
"""
WINDOWS_BYTES = 3000 + 100 + 10 + 5 + 7
LINUX_BYTES = 2000 + 120 + 10 + 7
LINUX_AARCH64_BYTES = 10 + 7
SOURCE_BYTES = 4000
MODEL_FILES = {"config.json": 100, "weights/model.safetensors": 5000}
MODEL_BYTES = sum(MODEL_FILES.values())

FAKE_UV = """#!{python}
import json
import os
import sys
import time
from pathlib import Path

args = sys.argv[1:]
env_file = args[args.index("--env-file") + 1] if "--env-file" in args else None
hf_home = None
if env_file:
    for line in Path(env_file).read_text().splitlines():
        if line.startswith("HF_HOME="):
            hf_home = line.split("=", 1)[1].strip("'")
with open(os.environ["FAKE_UV_CALLS"], "a") as calls:
    calls.write(json.dumps({{"args": args, "hf_home": hf_home}}) + "\\n")
if args[0] == "sync":
    time.sleep(float(os.environ.get("FAKE_UV_SYNC_SLEEP", "0")))
    code = int(os.environ.get("FAKE_UV_SYNC_EXIT", "0"))
    if code == 0:
        venv = Path(args[args.index("--project") + 1]) / ".venv"
        venv.mkdir(exist_ok=True)
        (venv / "pyvenv.cfg").write_text("home = fake")
    sys.exit(code)
script = args[args.index("-c") + 1]
if "snapshot_download" in script:
    for name, size in json.loads(os.environ["FAKE_UV_MODEL"]).items():
        target = Path(hf_home) / "hub" / "models--SteelmanLabs--Dexter-1-0.8B" / "snapshots" / "rev" / name
        target.parent.mkdir(parents=True, exist_ok=True)
        with open(target, "wb") as out:
            out.truncate(size)
    sys.exit(0)
print("prediction on", args[-1])
sys.exit(int(os.environ.get("FAKE_UV_PROBE_EXIT", "0")))
"""


class CudaHooks(LinuxHooks):
    def device(self) -> str:
        return "cuda:0"


class BrokenHooks:
    def device(self) -> str:
        raise LocalServerError("no card")


class FakeRemote:
    def __init__(self):
        self.calls: list[str] = []

    def lock(self, version):
        self.calls.append(f"lock {version}")
        return LOCK.encode()

    def tree_bytes(self, version, directories):
        self.calls.append(f"tree {version}")
        return SOURCE_BYTES

    def model_files(self):
        self.calls.append("model")
        return dict(MODEL_FILES)

    def fetch_source(self, version, target):
        self.calls.append(f"fetch {version}")
        for name in ("server", "interfaces"):
            (target / name).mkdir(parents=True)
            (target / name / "pyproject.toml").write_text(f"[project]\nname = '{name}'\n")
        (target / "server" / "uv.lock").write_text(LOCK)


@pytest.fixture
def uv(tmp_path, monkeypatch):
    path = tmp_path / "tools" / "fake uv"
    path.parent.mkdir()
    path.write_text(FAKE_UV.format(python=sys.executable))
    path.chmod(path.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("FAKE_UV_CALLS", str(tmp_path / "calls.jsonl"))
    monkeypatch.setenv("FAKE_UV_MODEL", json.dumps(MODEL_FILES))
    return str(path)


def uv_calls(tmp_path) -> list[dict]:
    path = tmp_path / "calls.jsonl"
    if not path.exists():
        return []
    return [json.loads(line) for line in path.read_text().splitlines()]


def make_installer(tmp_path, uv, remote=None, hooks=None, version="1.0.0", free=10**12, machine="x86_64"):
    return Installer(
        hooks or CudaHooks(stop_within_s=2.0),
        Layout(tmp_path / "data folder"),
        uv,
        remote or FakeRemote(),
        version,
        system="Linux",
        machine=machine,
        free_space=lambda _path: free,
    )


def test_the_environment_size_counts_the_wheels_this_computer_installs():
    assert environment_bytes(LOCK.encode(), "Windows", "AMD64") == WINDOWS_BYTES
    assert environment_bytes(LOCK.encode(), "Linux", "x86_64") == LINUX_BYTES
    assert environment_bytes(LOCK.encode(), "Linux", "aarch64") == LINUX_AARCH64_BYTES


def test_windows_plan_counts_missing_cuda_sizes_from_the_server_lock(tmp_path, monkeypatch):
    lock = (Path(__file__).resolve().parents[2] / "src/server/uv.lock").read_bytes()
    sizes = {"torch": 2_867_408_009, "torchvision": 9_651_102}
    seen = []

    def head(url, **kwargs):
        request = httpx.Request("HEAD", url)
        name = request.url.path.split("/")[-1].split("-")[0]
        assert request.url.path.endswith("-cp313-cp313-win_amd64.whl")
        seen.append(name)
        return httpx.Response(200, headers={"Content-Length": str(sizes[name])}, request=request)

    monkeypatch.setattr(httpx, "head", head)
    remote = FakeRemote()
    monkeypatch.setattr(remote, "lock", lambda version: lock)
    installer = Installer(CudaHooks(), Layout(tmp_path), "uv", remote, "0.1.0", system="Windows", machine="AMD64")
    plan = installer.plan()
    assert sorted(seen) == sorted(sizes)
    assert plan.download_bytes >= sum(sizes.values()) + MODEL_BYTES + SOURCE_BYTES
    assert plan.required_bytes >= 2 * sum(sizes.values())


@pytest.mark.parametrize("length", [None, "bad", "-1"])
def test_missing_size_never_silently_counts_as_zero(monkeypatch, length):
    def head(url, **kwargs):
        headers = {} if length is None else {"Content-Length": length}
        return httpx.Response(200, headers=headers, request=httpx.Request("HEAD", url))

    monkeypatch.setattr(httpx, "head", head)
    lock = LOCK.replace(", size = 3000", "").encode()
    assert environment_bytes(lock, "Linux", "x86_64") == LINUX_BYTES
    with pytest.raises(LocalServerError, match="size"):
        environment_bytes(lock, "Windows", "AMD64")


def test_an_unsupported_system_has_no_environment_size():
    with pytest.raises(LocalServerError, match="Darwin"):
        environment_bytes(LOCK.encode(), "Darwin", "arm64")


def test_sizes_read_in_plain_units():
    assert format_size(4_300_000_000) == "4.3 GB"
    assert format_size(250_000_000) == "250 MB"


def test_the_plan_reports_the_missing_downloads_and_writes_nothing(tmp_path, uv):
    installer = make_installer(tmp_path, uv)
    plan = installer.plan()
    assert plan.device == "cuda:0"
    assert not plan.ready
    assert {item.name: item.bytes for item in plan.missing} == {
        "server source": SOURCE_BYTES,
        "server packages": LINUX_BYTES,
        "model": MODEL_BYTES,
    }
    assert plan.download_bytes == SOURCE_BYTES + LINUX_BYTES + MODEL_BYTES
    assert plan.enough_space
    assert "Install" in plan.choice_text()
    assert format_size(plan.download_bytes) in plan.choice_text()
    assert not (tmp_path / "data folder").exists()
    assert uv_calls(tmp_path) == []


def test_the_plan_fails_loud_when_the_computer_has_no_device(tmp_path, uv):
    installer = make_installer(tmp_path, uv, hooks=BrokenHooks())
    with pytest.raises(LocalServerError, match="no card"):
        installer.plan()


def test_the_plan_flags_too_little_free_space(tmp_path, uv):
    plan = make_installer(tmp_path, uv, free=1000).plan()
    assert not plan.enough_space
    assert "free space" in plan.choice_text()


def test_nothing_downloads_when_there_is_too_little_space(tmp_path, uv):
    remote = FakeRemote()
    installer = make_installer(tmp_path, uv, remote=remote, free=1000)
    with pytest.raises(InstallError, match="free space"):
        installer.install(lambda _text: None, threading.Event())
    assert not any(call.startswith("fetch") for call in remote.calls)
    assert uv_calls(tmp_path) == []


def test_an_install_syncs_the_frozen_lock_downloads_the_model_and_proves_a_prediction(tmp_path, uv):
    installer = make_installer(tmp_path, uv)
    messages: list[str] = []
    installed = installer.install(messages.append, threading.Event())
    layout = installer.layout
    assert installed.device == "cuda:0"
    assert installed.server_dir == layout.release("1.0.0") / "server"
    assert (layout.release("1.0.0") / "interfaces" / "pyproject.toml").is_file()
    calls = uv_calls(tmp_path)
    assert [call["args"][0] for call in calls] == ["sync", "run", "run"]
    sync = calls[0]["args"]
    assert "--frozen" in sync
    assert sync[sync.index("--project") + 1] == str(installed.server_dir)
    assert calls[1]["hf_home"] == (layout.data_dir / "models").as_posix()
    assert calls[2]["args"][-1] == "cuda:0"
    assert messages
    assert installer.working() == installed
    assert (layout.current).read_text().strip() == "1.0.0"


def test_a_failed_prediction_leaves_the_install_unusable_and_names_the_log(tmp_path, uv, monkeypatch):
    monkeypatch.setenv("FAKE_UV_PROBE_EXIT", "3")
    installer = make_installer(tmp_path, uv)
    with pytest.raises(InstallError, match="prediction") as raised:
        installer.install(lambda _text: None, threading.Event())
    assert "code 3" in str(raised.value)
    log = Path(str(raised.value).split("Its log is ")[1].rstrip("."))
    assert "prediction on cuda:0" in log.read_text()
    assert installer.working() is None
    assert not installer.layout.current.exists()


def test_a_card_without_a_prediction_is_never_ready_by_its_listing_alone(tmp_path, uv):
    installer = make_installer(tmp_path, uv)
    assert installer.working() is None
    assert not installer.plan().ready


def test_a_second_run_downloads_and_runs_nothing(tmp_path, uv):
    installer = make_installer(tmp_path, uv)
    installer.install(lambda _text: None, threading.Event())
    remote = FakeRemote()
    again = make_installer(tmp_path, uv, remote=remote)
    calls_before = len(uv_calls(tmp_path))
    plan = again.plan()
    assert plan.ready
    assert plan.missing == ()
    assert again.install(lambda _text: None, threading.Event()).version == "1.0.0"
    assert remote.calls == []
    assert len(uv_calls(tmp_path)) == calls_before


def test_a_changed_device_is_not_ready(tmp_path, uv):
    make_installer(tmp_path, uv).install(lambda _text: None, threading.Event())

    class OtherCard(CudaHooks):
        def device(self) -> str:
            return "cuda:1"

    plan = make_installer(tmp_path, uv, hooks=OtherCard(stop_within_s=2.0)).plan()
    assert not plan.ready
    assert plan.missing == ()


def test_a_failed_upgrade_keeps_the_working_version(tmp_path, uv, monkeypatch):
    make_installer(tmp_path, uv, version="1.0.0").install(lambda _text: None, threading.Event())
    monkeypatch.setenv("FAKE_UV_SYNC_EXIT", "1")
    upgrade = make_installer(tmp_path, uv, version="1.1.0")
    with pytest.raises(InstallError, match="server packages"):
        upgrade.install(lambda _text: None, threading.Event())
    working = upgrade.working()
    assert working is not None
    assert working.version == "1.0.0"
    assert (working.server_dir / "pyproject.toml").is_file()
    assert upgrade.layout.current.read_text().strip() == "1.0.0"


def test_a_good_upgrade_moves_the_pointer_and_the_next_install_removes_the_old_version(tmp_path, uv):
    make_installer(tmp_path, uv, version="1.0.0").install(lambda _text: None, threading.Event())
    upgrade = make_installer(tmp_path, uv, version="1.1.0")
    installed = upgrade.install(lambda _text: None, threading.Event())
    assert installed.version == "1.1.0"
    assert upgrade.layout.current.read_text().strip() == "1.1.0"
    assert upgrade.layout.release("1.0.0").is_dir()
    make_installer(tmp_path, uv, version="1.2.0").install(lambda _text: None, threading.Event())
    assert not upgrade.layout.release("1.0.0").exists()
    assert upgrade.layout.release("1.1.0").is_dir()


def test_cancelling_stops_the_step_and_keeps_what_was_downloaded(tmp_path, uv, monkeypatch):
    monkeypatch.setenv("FAKE_UV_SYNC_SLEEP", "30")
    installer = make_installer(tmp_path, uv)
    cancel = threading.Event()
    timer = threading.Timer(1.0, cancel.set)
    timer.start()
    try:
        with pytest.raises(InstallCancelled):
            installer.install(lambda _text: None, cancel)
    finally:
        timer.cancel()
    assert (installer.layout.release("1.0.0") / "server" / "pyproject.toml").is_file()
    assert installer.working() is None
    monkeypatch.setenv("FAKE_UV_SYNC_SLEEP", "0")
    remote = FakeRemote()
    resumed = make_installer(tmp_path, uv, remote=remote)
    resumed.install(lambda _text: None, threading.Event())
    assert not any(call.startswith("fetch") for call in remote.calls)
    assert resumed.working() is not None


def test_a_remote_server_needs_no_download_and_no_install(tmp_path, uv):
    remote = FakeRemote()
    installer = make_installer(tmp_path, uv, remote=remote)
    assert installer.ensure(runs_here=False, progress=lambda _text: None, cancel=threading.Event()) is None
    assert remote.calls == []
    assert uv_calls(tmp_path) == []
    assert not (tmp_path / "data folder").exists()


def test_a_local_choice_installs(tmp_path, uv):
    installer = make_installer(tmp_path, uv)
    installed = installer.ensure(runs_here=True, progress=lambda _text: None, cancel=threading.Event())
    assert installed is not None
    assert installed.version == "1.0.0"


def test_windows_env_file_uses_forward_slashes_for_uv():
    root = PureWindowsPath("C:/Local Data/Dexter/server")
    command = run_command("uv", root / "0.1.0/server", root / "server.env", "python")
    assert command[command.index("--env-file") + 1] == "C:/Local Data/Dexter/server/server.env"


def test_the_server_command_runs_the_installed_environment_on_loopback(tmp_path, uv):
    installer = make_installer(tmp_path, uv)
    installed = installer.install(lambda _text: None, threading.Event())
    command = frozen_server_command(uv, installed, "cuda:0")
    assert command[:2] == [uv, "run"]
    assert "--frozen" in command
    assert "--no-sync" in command
    assert command[command.index("--project") + 1] == str(installed.server_dir)
    assert command[command.index("--env-file") + 1] == installer.layout.env_file.as_posix()
    assert command[command.index("--host") + 1] == "127.0.0.1"
    assert command[-4:] == ["--device", "cuda:0", "--idle-stop-min", "15"]
    assert "git+" not in " ".join(command)


def test_the_environment_file_keeps_the_model_cache_inside_the_data_folder(tmp_path, uv):
    installer = make_installer(tmp_path, uv)
    installer.install(lambda _text: None, threading.Event())
    assert installer.layout.env_file.read_text() == f"HF_HOME='{(installer.layout.data_dir / 'models').as_posix()}'\n"


def test_uv_comes_from_the_environment_that_started_the_plugin(monkeypatch):
    monkeypatch.setenv("UV", "C:/uv.exe")
    assert uv_from_environment() == "C:/uv.exe"
    monkeypatch.delenv("UV")
    with pytest.raises(LocalServerError, match="UV"):
        uv_from_environment()


def test_the_prediction_script_is_valid_python_and_names_the_device_check():
    script = probe_script()
    compile(script, "probe", "exec")
    assert "torch.cuda.is_available()" in script
    assert "build_probe" in script
    assert "runner.run" in script


def smi(output="0, NVIDIA GeForce RTX 4090\n", code=0):
    def run(command, **options):
        assert command[0] == "nvidia-smi"
        return subprocess.CompletedProcess(command, code, stdout=output, stderr="driver mismatch")

    return run


def test_the_first_listed_card_is_the_cuda_device():
    assert cuda_device(which=lambda _name: "nvidia-smi", run=smi("1, Card A\n0, Card B\n")) == "cuda:1"


@pytest.mark.parametrize(
    ("which", "run", "message"),
    [
        (lambda _name: None, smi(), "nvidia-smi"),
        (lambda _name: "nvidia-smi", smi(code=9), "driver mismatch"),
        (lambda _name: "nvidia-smi", smi(output=""), "lists no card"),
    ],
)
def test_a_missing_or_broken_card_listing_raises(which, run, message):
    with pytest.raises(LocalServerError, match=message):
        cuda_device(which=which, run=run)


def routes(handler):
    return httpx.Client(transport=httpx.MockTransport(handler))


def test_the_model_size_comes_from_the_hugging_face_listing():
    def handler(request):
        assert request.url.path == "/api/models/SteelmanLabs/Dexter-1-0.8B/tree/main"
        return httpx.Response(
            200,
            json=[
                {"type": "file", "path": "a.json", "size": 10},
                {"type": "directory", "path": "dir"},
                {"type": "file", "path": "dir/b.bin", "size": 90},
            ],
        )

    assert HttpRemote(routes(handler)).model_files() == {"a.json": 10, "dir/b.bin": 90}


def test_the_source_size_sums_the_server_and_interfaces_files():
    def handler(request):
        assert request.url.path == "/repos/Steelman-Labs/dexter/git/trees/v1.2.3"
        tree = [
            {"path": "src/server/a", "type": "blob", "size": 5},
            {"path": "src/server", "type": "tree"},
            {"path": "README.md", "type": "blob", "size": 9},
            {"path": "src/client/c", "type": "blob", "size": 11},
            {"path": "src/interfaces/x", "type": "blob", "size": 7},
        ]
        return httpx.Response(200, json={"tree": tree, "truncated": False})

    assert HttpRemote(routes(handler)).tree_bytes("1.2.3", ("server", "interfaces")) == 12


def test_a_cut_off_tree_listing_raises():
    remote = HttpRemote(routes(lambda _request: httpx.Response(200, json={"tree": [], "truncated": True})))
    with pytest.raises(InstallError, match="too long"):
        remote.tree_bytes("1.2.3", ("server",))


def test_the_lock_comes_from_the_server_folder_of_the_release_tag():
    def handler(request):
        assert request.url.host == "raw.githubusercontent.com"
        assert request.url.path == "/Steelman-Labs/dexter/v1.2.3/src/server/uv.lock"
        return httpx.Response(200, content=b"lock")

    assert HttpRemote(routes(handler)).lock("1.2.3") == b"lock"


def test_a_failed_request_raises():
    remote = HttpRemote(routes(lambda _request: httpx.Response(404)))
    with pytest.raises(httpx.HTTPStatusError):
        remote.lock("1.2.3")


def archive(*members: tuple[str, bytes]) -> bytes:
    buffer = io.BytesIO()
    with tarfile.open(fileobj=buffer, mode="w:gz") as tar:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            tar.addfile(info, io.BytesIO(data))
    return buffer.getvalue()


def test_the_source_download_keeps_only_the_server_and_its_sibling_interfaces(tmp_path):
    data = archive(
        ("dexter-1.2.3/src/server/pyproject.toml", b"s"),
        ("dexter-1.2.3/src/interfaces/pyproject.toml", b"i"),
        ("dexter-1.2.3/src/client/pyproject.toml", b"c"),
        ("dexter-1.2.3/README.md", b"r"),
        ("dexter-1.2.3/plugins/dexter/x", b"p"),
    )

    def handler(request):
        assert request.url.host == "codeload.github.com"
        return httpx.Response(200, content=data)

    target = tmp_path / "tree"
    HttpRemote(routes(handler)).fetch_source("1.2.3", target)
    assert sorted(path.relative_to(target).as_posix() for path in target.rglob("*") if path.is_file()) == [
        "interfaces/pyproject.toml",
        "server/pyproject.toml",
    ]


def test_a_source_archive_that_escapes_its_folder_raises(tmp_path):
    data = archive(("dexter-1.2.3/src/server/../../escape.txt", b"x"))
    remote = HttpRemote(routes(lambda _request: httpx.Response(200, content=data)))
    with pytest.raises(tarfile.FilterError):
        remote.fetch_source("1.2.3", tmp_path / "tree")
    assert not (tmp_path / "escape.txt").exists()

