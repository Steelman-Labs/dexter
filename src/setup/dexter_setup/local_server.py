import os
import subprocess
import time
from collections.abc import Callable
from datetime import UTC, datetime
from enum import Enum
from pathlib import Path
from tempfile import NamedTemporaryFile
from typing import BinaryIO, Protocol, runtime_checkable

from dexter_setup.settings import DEFAULT_OWN_URL
from vla_client.session import ProbeResult, probe_server

Probe = Callable[[str, str | None], ProbeResult]

SERVER_SOURCE = "git+https://github.com/Steelman-Labs/dexter@v{version}#subdirectory=src/server"
SERVER_PYTHON = "3.13"
UV_VARIABLE = "UV"
LOCAL_HOST = "127.0.0.1"
LOCAL_PORT = 8765
LOCAL_IDLE_STOP_MIN = 15
LOCAL_SERVER_POLL_S = 2.0


class LocalServerError(Exception):
    pass


class ServerStart(Enum):
    STARTED = "started"
    REUSED = "reused"
    ALREADY_OURS = "already ours"


@runtime_checkable
class LocalServerHooks(Protocol):
    def device(self) -> str: ...

    def spawn(self, command: list[str], log: BinaryIO) -> subprocess.Popen[bytes]: ...

    def stop(self, process: subprocess.Popen[bytes]) -> None: ...


def server_source(version: str) -> str:
    return SERVER_SOURCE.format(version=version)


def server_command(source: str, device: str) -> list[str]:
    uv = os.environ.get(UV_VARIABLE)
    if uv is None:
        raise LocalServerError(
            "Local inference needs the MCP to run under uv, which names itself in the UV variable. "
            "Install the plugin, or start the MCP with uvx as the README shows."
        )
    return [
        uv,
        "tool",
        "run",
        "--python",
        SERVER_PYTHON,
        "--from",
        source,
        "dexter-server",
        "serve",
        "--host",
        LOCAL_HOST,
        "--port",
        str(LOCAL_PORT),
        "--device",
        device,
        "--idle-stop-min",
        str(LOCAL_IDLE_STOP_MIN),
    ]


def stamp() -> str:
    return datetime.now(UTC).strftime("%Y%m%dT%H%M%SZ")


class LocalServer:
    def __init__(
        self,
        hooks: LocalServerHooks,
        command: list[str],
        logs: Path,
        probe: Probe = probe_server,
        url: str = DEFAULT_OWN_URL,
        *,
        poll_s: float = LOCAL_SERVER_POLL_S,
    ) -> None:
        self.hooks = hooks
        self.command = command
        self.logs = logs
        self.probe = probe
        self.url = url
        self.poll_s = poll_s
        self.process: subprocess.Popen[bytes] | None = None
        self.log_path: Path | None = None

    def ensure_running(self, within_s: float, on_wait: Callable[[float], None]) -> ServerStart:
        self.hooks.device()
        if self.probe(self.url, None).found:
            return ServerStart.ALREADY_OURS if self.owns_running_process() else ServerStart.REUSED
        self.close()
        self.start()
        self.wait_ready(within_s, on_wait)
        return ServerStart.STARTED

    def owns_running_process(self) -> bool:
        return self.process is not None and self.process.poll() is None

    def start(self) -> None:
        self.logs.mkdir(parents=True, exist_ok=True)
        with NamedTemporaryFile(
            mode="wb", prefix=f"dexter-server-{stamp()}-", suffix=".log", dir=self.logs, delete=False
        ) as out:
            self.log_path = Path(out.name)
            self.process = self.hooks.spawn(self.command, out)

    def wait_ready(self, within_s: float, on_wait: Callable[[float], None]) -> None:
        assert self.process is not None
        started = time.monotonic()
        while True:
            code = self.process.poll()
            if code is not None:
                raise LocalServerError(
                    f"The Dexter-1 server on this computer stopped with code {code}. Its log is {self.log_path}."
                )
            if self.probe(self.url, None).found:
                return
            waited = time.monotonic() - started
            if waited > within_s:
                self.close()
                raise LocalServerError(
                    f"The Dexter-1 server on this computer did not answer within {within_s:.0f} s. "
                    f"Its log is {self.log_path}."
                )
            try:
                on_wait(waited)
            except BaseException:
                self.close()
                raise
            time.sleep(self.poll_s)

    def close(self) -> None:
        if self.owns_running_process():
            self.hooks.stop(self.process)
