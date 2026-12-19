import json
import os
import platform
import shutil
import subprocess
import tarfile
import tempfile
import threading
import time
import tomllib
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from pathlib import Path
from typing import Protocol
from urllib.parse import unquote, urlsplit

import httpx

from dexter_setup.local_server import (
    LOCAL_HOST,
    LOCAL_PORT,
    SERVER_PYTHON,
    UV_VARIABLE,
    LocalServerError,
    LocalServerHooks,
)
from dexter_setup.settings import INTEL_GPU

RELEASE_REPOSITORY = "Steelman-Labs/dexter"
MODEL_REPOSITORY = "SteelmanLabs/Dexter-1-0.8B"
SOURCE_ROOT = "src"
SOURCE_DIRECTORIES = ("server", "interfaces")
ENV_FILE = "server.env"
STOP_WITHIN_S = 10.0
STEP_POLL_S = 0.2
HTTP_TIMEOUT_S = 60.0
NVIDIA_SMI = "nvidia-smi"
NVIDIA_SMI_TIMEOUT_S = 30.0
UNPACKED_PER_DOWNLOADED = 2
PYTHON_TAG = f"cp{SERVER_PYTHON.replace('.', '')}"
GIGABYTE = 1_000_000_000
MEGABYTE = 1_000_000
# The pinned Windows XPU wheels total 1.48 GB compressed and 4.33 GB unpacked.
XPU_DOWNLOAD_BYTES = 1_500 * MEGABYTE
XPU_UNPACKED_BYTES = 4_500 * MEGABYTE
TORCH_PACKAGES = ("torch", "torchvision")
XPU_REQUIREMENTS = "requirements-xpu-win.txt"

XPU_CHECK = "from dexter_server.intel import check_arc; check_arc()"

PROBE_SCRIPT = """
import io
import sys

import torch
from PIL import Image

from dexter_model.episode import format_task_prompt
from dexter_server.config import CAPTURE_SIZES, PROBE_INSTRUCTION, PROMPT_DEVICE
from dexter_server.runner import download_model_dir
from dexter_server.server import load_runner
from dexter_server.session import JpegFrame, build_probe

device = sys.argv[1]
if device == "intel-arc":
    from dexter_server.intel import select_arc
    device, _ = select_arc()
if torch.device(device).type == "cuda" and not torch.cuda.is_available():
    raise SystemExit(f"torch in the server environment cannot use {device}")
runner = load_runner(download_model_dir(), device)
if torch.device(device).type == "xpu":
    actual = {p.device for p in runner.backend.policy.parameters()}
    if actual != {torch.device(device)}:
        raise SystemExit(f"Expected weights on {device}, got {actual}")
    print("model weights on", device)
size = CAPTURE_SIZES[0]
buffer = io.BytesIO()
Image.new("RGB", (size.width, size.height)).save(buffer, "JPEG")
prompt = format_task_prompt(PROBE_INSTRUCTION, PROMPT_DEVICE, size.width, size.height)
fire = build_probe(runner.checkpoint, prompt, JpegFrame.read(buffer.getvalue()))
result = runner.run(fire)
print("prediction on", device, "chunk", result.actions.shape)
"""

DOWNLOAD_SCRIPT = """
from huggingface_hub import snapshot_download

from dexter_server.config import MODEL_REPO

snapshot_download(repo_id=MODEL_REPO)
"""


class InstallError(Exception):
    pass


class InstallCancelled(Exception):
    pass


class Remote(Protocol):
    def lock(self, version: str) -> bytes: ...

    def tree_bytes(self, version: str, directories: tuple[str, ...]) -> int: ...

    def model_files(self) -> dict[str, int]: ...

    def fetch_source(self, version: str, target: Path) -> None: ...


def probe_script() -> str:
    return PROBE_SCRIPT


def format_size(size: int) -> str:
    if size >= GIGABYTE:
        return f"{size / GIGABYTE:.1f} GB"
    return f"{round(size / MEGABYTE)} MB"


def uv_from_environment(environ: Mapping[str, str] = os.environ) -> str:
    uv = environ.get(UV_VARIABLE)
    if uv is None:
        raise LocalServerError(
            "Local inference needs the MCP to run under uv, which names itself in the UV variable. "
            "Install the plugin, or start the MCP with uvx as the README shows."
        )
    return uv


def cuda_device(
    which: Callable[[str], str | None] = shutil.which,
    run: Callable[..., subprocess.CompletedProcess] = subprocess.run,
) -> str:
    if which(NVIDIA_SMI) is None:
        raise LocalServerError("Local inference needs an NVIDIA card, and nvidia-smi was not found.")
    listing = run(
        [NVIDIA_SMI, "--query-gpu=index,name", "--format=csv,noheader"],
        capture_output=True,
        text=True,
        timeout=NVIDIA_SMI_TIMEOUT_S,
    )
    if listing.returncode != 0:
        raise LocalServerError(f"nvidia-smi failed with code {listing.returncode}: {listing.stderr.strip()}")
    lines = [line for line in listing.stdout.splitlines() if line.strip()]
    if not lines:
        raise LocalServerError("nvidia-smi lists no card.")
    return f"cuda:{lines[0].split(',')[0].strip()}"


def wheel_fits(filename: str, system: str, machine: str) -> bool:
    python, abi, platforms = filename.removesuffix(".whl").split("-")[-3:]
    python_ok = python in (PYTHON_TAG, "py3", f"py{PYTHON_TAG[2:]}") or (
        abi == "abi3" and python.startswith("cp3") and int(python[2:]) <= int(PYTHON_TAG[2:])
    )
    abi_ok = abi in (PYTHON_TAG, "abi3", "none")
    if not (python_ok and abi_ok):
        return False
    return any(platform_fits(tag, system, machine) for tag in platforms.split("."))


def platform_fits(tag: str, system: str, machine: str) -> bool:
    if tag == "any":
        return True
    if system == "Windows":
        return tag == "win_amd64" and machine.lower() in ("amd64", "x86_64")
    if system == "Linux":
        arch = {"x86_64": "x86_64", "amd64": "x86_64", "aarch64": "aarch64", "arm64": "aarch64"}[machine.lower()]
        return tag.startswith(("manylinux", "linux")) and tag.endswith(f"_{arch}")
    raise LocalServerError(f"Local inference installs on Windows and Linux, not on {system}.")


def artifact_bytes(artifact: dict) -> int:
    if "size" in artifact:
        return artifact["size"]
    # uv can omit the size for wheels from the PyTorch CUDA index.
    url = artifact["url"]
    response = httpx.head(url, follow_redirects=True, timeout=HTTP_TIMEOUT_S, headers={"Accept-Encoding": "identity"})
    response.raise_for_status()
    length = response.headers.get("Content-Length", "")
    if not length.isdecimal() or int(length) <= 0:
        raise LocalServerError(f"Cannot determine the download size of {url}.")
    return int(length)


def environment_bytes(lock: bytes, system: str, machine: str, *, xpu: bool = False) -> int:
    if system not in ("Windows", "Linux"):
        raise LocalServerError(f"Local inference installs on Windows and Linux, not on {system}.")
    total = XPU_DOWNLOAD_BYTES if xpu else 0
    for package in tomllib.loads(lock.decode())["package"]:
        if xpu and package["name"] in TORCH_PACKAGES:
            continue
        wheels = package.get("wheels")
        if wheels is None:
            sdist = package.get("sdist")
            total += artifact_bytes(sdist) if sdist else 0
            continue
        fitting = [
            artifact_bytes(wheel)
            for wheel in wheels
            if wheel_fits(unquote(Path(urlsplit(wheel["url"]).path).name), system, machine)
        ]
        total += max(fitting, default=0)
    return total


def release_folder(version: str, device: str) -> str:
    return f"{version}-xpu" if device == INTEL_GPU else version


def has_source(server: Path, device: str) -> bool:
    if not (server / "pyproject.toml").is_file():
        return False
    if device == INTEL_GPU:
        return (server / XPU_REQUIREMENTS).is_file() and (server / "dexter_server" / "intel.py").is_file()
    return True


@dataclass(frozen=True)
class Layout:
    data_dir: Path

    @property
    def servers(self) -> Path:
        return self.data_dir / "server"

    @property
    def models(self) -> Path:
        return self.data_dir / "models"

    @property
    def logs(self) -> Path:
        return self.data_dir / "logs"

    @property
    def env_file(self) -> Path:
        return self.servers / ENV_FILE

    @property
    def current(self) -> Path:
        return self.servers / "current"

    def release(self, version: str) -> Path:
        return self.servers / version

    def ready_file(self, version: str) -> Path:
        return self.release(version) / "ready.json"

    def model_snapshots(self) -> Path:
        return self.models / "hub" / f"models--{MODEL_REPOSITORY.replace('/', '--')}" / "snapshots"


@dataclass(frozen=True)
class Installed:
    version: str
    device: str
    server_dir: Path


@dataclass(frozen=True)
class Download:
    name: str
    bytes: int


@dataclass(frozen=True)
class InstallPlan:
    version: str
    device: str
    free_bytes: int
    missing: tuple[Download, ...]
    required_bytes: int
    ready: bool

    @property
    def download_bytes(self) -> int:
        return sum(item.bytes for item in self.missing)

    @property
    def enough_space(self) -> bool:
        return self.free_bytes >= self.required_bytes

    def choice_text(self) -> str:
        if self.ready:
            return "Use the installed server on this computer"
        if not self.enough_space:
            return (
                f"Install the server on this computer: needs {format_size(self.required_bytes)} of free space, "
                f"and {format_size(self.free_bytes)} is free"
            )
        return f"Install the server on this computer: download {format_size(self.download_bytes)}"


def run_command(uv: str, server_dir: Path, env_file: Path, *program: str) -> list[str]:
    return [
        uv,
        "run",
        "--frozen",
        "--no-dev",
        "--no-sync",
        "--project",
        str(server_dir),
        "--env-file",
        env_file.as_posix(),  # uv treats backslashes in --env-file as escapes.
        *program,
    ]


def frozen_server_command(uv: str, installed: Installed, device: str) -> list[str]:
    return run_command(
        uv,
        installed.server_dir,
        installed.server_dir.parents[1] / ENV_FILE,
        "dexter-server",
        "serve",
        "--host",
        LOCAL_HOST,
        "--port",
        str(LOCAL_PORT),
        "--device",
        device,
    )


class HttpRemote:
    def __init__(self, client: httpx.Client | None = None) -> None:
        self.client = client or httpx.Client(timeout=HTTP_TIMEOUT_S, follow_redirects=True)

    def get(self, url: str) -> httpx.Response:
        response = self.client.get(url)
        response.raise_for_status()
        return response

    def lock(self, version: str) -> bytes:
        return self.get(f"https://raw.githubusercontent.com/{RELEASE_REPOSITORY}/v{version}/{SOURCE_ROOT}/server/uv.lock").content

    def tree_bytes(self, version: str, directories: tuple[str, ...]) -> int:
        listing = self.get(f"https://api.github.com/repos/{RELEASE_REPOSITORY}/git/trees/v{version}?recursive=1").json()
        if listing["truncated"]:
            raise InstallError(f"The file list of release v{version} is too long for GitHub to return whole.")
        return sum(
            entry["size"]
            for entry in listing["tree"]
            if entry["type"] == "blob" and in_source_directory(entry["path"].split("/"), directories)
        )

    def model_files(self) -> dict[str, int]:
        listing = self.get(f"https://huggingface.co/api/models/{MODEL_REPOSITORY}/tree/main?recursive=true").json()
        return {entry["path"]: entry["size"] for entry in listing if entry["type"] == "file"}

    def fetch_source(self, version: str, target: Path) -> None:
        url = f"https://codeload.github.com/{RELEASE_REPOSITORY}/tar.gz/refs/tags/v{version}"
        target.mkdir(parents=True)
        with tempfile.TemporaryDirectory(dir=target.parent, prefix="download-") as scratch:
            archive = Path(scratch) / "release.tar.gz"
            with self.client.stream("GET", url) as response:
                response.raise_for_status()
                with open(archive, "wb") as out:
                    for chunk in response.iter_bytes():
                        out.write(chunk)
            unpacked = Path(scratch) / "tree"
            with tarfile.open(archive) as tar:
                members = [
                    member
                    for member in tar.getmembers()
                    if in_source_directory(member.name.split("/")[1:], SOURCE_DIRECTORIES)
                ]
                for member in members:
                    member.name = member.name.split("/", 2)[2]
                tar.extractall(unpacked, members=members, filter="data")
            for name in SOURCE_DIRECTORIES:
                shutil.move(str(unpacked / name), target / name)


def in_source_directory(parts: list[str], directories: tuple[str, ...]) -> bool:
    root, directory, *inside = [*parts, "", ""]
    return root == SOURCE_ROOT and directory in directories and any(inside)


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


def nearest_existing(path: Path) -> Path:
    while not path.exists():
        path = path.parent
    return path


def free_bytes_at(path: Path) -> int:
    return shutil.disk_usage(nearest_existing(path)).free


class Installer:
    def __init__(
        self,
        hooks: LocalServerHooks,
        layout: Layout,
        uv: str,
        remote: Remote,
        version: str,
        *,
        system: str | None = None,
        machine: str | None = None,
        free_space: Callable[[Path], int] = free_bytes_at,
    ) -> None:
        self.hooks = hooks
        self.layout = layout
        self.uv = uv
        self.remote = remote
        self.version = version
        self.system = system or platform.system()
        self.machine = machine or platform.machine()
        self.free_space = free_space

    def working(self) -> Installed | None:
        if not self.layout.current.exists():
            return None
        return self.ready(self.layout.current.read_text().strip(), self.hooks.device())

    def ready(self, folder: str, device: str) -> Installed | None:
        path = self.layout.ready_file(folder)
        if not path.exists():
            return None
        record = json.loads(path.read_text())
        if record["device"] != device:
            return None
        server = self.layout.release(folder) / "server"
        if device == INTEL_GPU:
            env = server / ".venv"
            if (
                not has_source(server, device)
                or not (env / "pyvenv.cfg").is_file()
                or not (env / "Scripts" / "dexter-server.exe").is_file()
            ):
                return None
        return Installed(record["version"], device, server)

    def plan(self) -> InstallPlan:
        device = self.hooks.device()
        free = self.free_space(self.layout.data_dir)
        folder = release_folder(self.version, device)
        if self.ready(folder, device) is not None:
            return InstallPlan(self.version, device, free, (), 0, ready=True)
        release = self.layout.release(folder)
        missing: list[Download] = []
        required = 0
        if has_source(release / "server", device):
            lock = (release / "server" / "uv.lock").read_bytes()
        else:
            size = self.remote.tree_bytes(self.version, SOURCE_DIRECTORIES)
            missing.append(Download("server source", size))
            required += size
            lock = self.remote.lock(self.version)
        if device == INTEL_GPU or not (release / "server" / ".venv" / "pyvenv.cfg").is_file():
            size = environment_bytes(lock, self.system, self.machine, xpu=device == INTEL_GPU)
            missing.append(Download("server packages", size))
            if device == INTEL_GPU:
                required += XPU_UNPACKED_BYTES + (size - XPU_DOWNLOAD_BYTES) * UNPACKED_PER_DOWNLOADED
            else:
                required += size * UNPACKED_PER_DOWNLOADED
        model = self.missing_model_bytes()
        if model:
            missing.append(Download("model", model))
            required += model
        return InstallPlan(self.version, device, free, tuple(missing), required, ready=False)

    def missing_model_bytes(self) -> int:
        wanted = self.remote.model_files()
        snapshots = self.layout.model_snapshots()
        for snapshot in snapshots.glob("*") if snapshots.is_dir() else ():
            if all((snapshot / name).is_file() and (snapshot / name).stat().st_size == size for name, size in wanted.items()):
                return 0
        return sum(wanted.values())

    def ensure(self, *, runs_here: bool, progress: Callable[[str], None], cancel: threading.Event) -> Installed | None:
        if not runs_here:
            return None
        return self.install(progress, cancel)

    def install(self, progress: Callable[[str], None], cancel: threading.Event) -> Installed:
        plan = self.plan()
        folder = release_folder(self.version, plan.device)
        release = self.layout.release(folder)
        server_dir = release / "server"
        if plan.ready:
            return self.finish(Installed(self.version, plan.device, server_dir))
        if not plan.enough_space:
            raise InstallError(
                f"Local inference needs {format_size(plan.required_bytes)} of free space in {self.layout.data_dir}, "
                f"and {format_size(plan.free_bytes)} is free."
            )
        self.layout.logs.mkdir(parents=True, exist_ok=True)
        log = self.layout.logs / f"install-{stamp()}.log"
        self.remove_stale_releases()
        if not has_source(server_dir, plan.device):
            progress("Downloading the server source")
            self.fetch_source(release, cancel, plan.device)
        self.layout.env_file.parent.mkdir(parents=True, exist_ok=True)
        self.layout.env_file.write_text(f"HF_HOME='{self.layout.models.as_posix()}'\n")
        sync = [self.uv, "sync", "--frozen", "--no-dev", "--python", SERVER_PYTHON, "--project", str(server_dir)]
        if plan.device == INTEL_GPU:
            # A repair can recreate the launcher before the XPU packages are installed.
            self.layout.ready_file(folder).unlink(missing_ok=True)
            for package in TORCH_PACKAGES:
                sync.extend(["--no-install-package", package])
        progress("Installing the server packages")
        self.step("server packages", sync, log, cancel)
        if plan.device == INTEL_GPU:
            progress("Installing PyTorch for Intel Arc")
            python = str(server_dir / ".venv")
            # Only replace the skipped CUDA builds and add their pinned XPU runtime.
            install = [
                self.uv,
                "pip",
                "install",
                "--python",
                python,
                "--torch-backend=xpu",
                "--only-binary=:all:",
                "--no-deps",
                "--require-hashes",
                "-r",
                str(server_dir / XPU_REQUIREMENTS),
            ]
            self.step("Intel XPU packages", install, log, cancel)
            self.step("server dependencies", [self.uv, "pip", "check", "--python", python], log, cancel)
            check = run_command(self.uv, server_dir, self.layout.env_file, "python", "-I", "-c", XPU_CHECK)
            try:
                self.step("Intel GPU check", check, log, cancel)
            except InstallError as error:
                raise InstallError(f"Check the Intel graphics driver or choose another server. {error}") from error
        progress("Downloading the model")
        download = run_command(self.uv, server_dir, self.layout.env_file, "python", "-I", "-c", DOWNLOAD_SCRIPT)
        self.step("model download", download, log, cancel)
        progress(f"Running a prediction on {'Intel Arc' if plan.device == INTEL_GPU else plan.device}")
        probe = run_command(self.uv, server_dir, self.layout.env_file, "python", "-I", "-c", PROBE_SCRIPT, plan.device)
        self.step("prediction", probe, log, cancel)
        self.layout.ready_file(folder).write_text(json.dumps({"version": self.version, "device": plan.device}))
        return self.finish(Installed(self.version, plan.device, server_dir))

    def finish(self, installed: Installed) -> Installed:
        pointer = self.layout.current.with_name("current.tmp")
        pointer.write_text(release_folder(installed.version, installed.device) + "\n")
        os.replace(pointer, self.layout.current)
        return installed

    def remove_stale_releases(self) -> None:
        keep = {self.version, release_folder(self.version, INTEL_GPU)}
        if self.layout.current.exists():
            keep.add(self.layout.current.read_text().strip())
        for child in self.layout.servers.glob("*") if self.layout.servers.is_dir() else ():
            if child.is_dir() and child.name not in keep:
                shutil.rmtree(child)

    def fetch_source(self, release: Path, cancel: threading.Event, device: str) -> None:
        if cancel.is_set():
            raise InstallCancelled("The install was cancelled.")
        staging = release.with_name(f"{release.name}.partial")
        if staging.exists():
            shutil.rmtree(staging)
        staging.parent.mkdir(parents=True, exist_ok=True)
        self.remote.fetch_source(self.version, staging)
        if device == INTEL_GPU and not has_source(staging / "server", device):
            raise InstallError(f"Server release {self.version} does not include Intel Arc support. Update the plugin.")
        if release.exists():
            shutil.rmtree(release)
        os.replace(staging, release)

    def step(self, name: str, command: list[str], log: Path, cancel: threading.Event) -> None:
        if cancel.is_set():
            raise InstallCancelled("The install was cancelled.")
        with open(log, "ab") as out:
            out.write(f"== {name}: {' '.join(command)}\n".encode())
            out.flush()
            process = self.hooks.spawn(command, out)
            try:
                while process.poll() is None:
                    if cancel.is_set():
                        raise InstallCancelled(f"The install was cancelled during {name}.")
                    time.sleep(STEP_POLL_S)
            except BaseException:
                self.hooks.stop(process)
                raise
        if process.returncode != 0:
            raise InstallError(f"The step {name} failed with code {process.returncode}. Its log is {log}.")
