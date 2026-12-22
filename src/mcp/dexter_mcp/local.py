import importlib.metadata
import logging
import threading
from collections.abc import Callable
from pathlib import Path
from typing import Protocol

import httpx

from dexter_mcp.config import DISTRIBUTION
from dexter_setup.install import HttpRemote, Installer, Layout, Remote, frozen_server_command, uv_from_environment
from dexter_setup.local_server import (
    LocalServer,
    LocalServerError,
    LocalServerHooks,
    ServerStart,
    server_command,
    server_source,
)

log = logging.getLogger(__name__)


class LocalRuntime(Protocol):
    def describe(self) -> str | None: ...

    def ensure_running(self, within_s: float, on_wait: Callable[[float], None]) -> ServerStart: ...

    def close(self) -> None: ...


class SourceRuntime:
    def __init__(self, hooks: LocalServerHooks, source: str | None, logs: Path) -> None:
        self.hooks = hooks
        self.source = source
        self.logs = logs
        self.server: LocalServer | None = None

    def describe(self) -> str | None:
        return None

    def ensure_running(self, within_s: float, on_wait: Callable[[float], None]) -> ServerStart:
        if self.server is None:
            source = self.source or server_source(importlib.metadata.version(DISTRIBUTION))
            self.server = LocalServer(self.hooks, server_command(source, self.hooks.device()), self.logs)
        return self.server.ensure_running(within_s, on_wait)

    def close(self) -> None:
        if self.server is not None:
            self.server.close()


class InstalledRuntime:
    def __init__(self, hooks: LocalServerHooks, data_dir: Path, logs: Path, remote: Remote | None = None) -> None:
        self.hooks = hooks
        self.data_dir = data_dir
        self.logs = logs
        self.remote = HttpRemote() if remote is None else remote
        self.cancel = threading.Event()
        self.server: LocalServer | None = None
        self.installer: Installer | None = None

    def installer_for_this_computer(self) -> Installer:
        if self.installer is None:
            self.installer = Installer(
                self.hooks,
                Layout(self.data_dir),
                uv_from_environment(),
                self.remote,
                importlib.metadata.version(DISTRIBUTION),
            )
        return self.installer

    def describe(self) -> str | None:
        try:
            return self.installer_for_this_computer().plan().choice_text()
        except LocalServerError as error:
            return f"Local inference is not ready: {error}"
        except httpx.HTTPError as error:
            return f"The size of the download could not be checked: {error}"

    def ensure_running(self, within_s: float, on_wait: Callable[[float], None]) -> ServerStart:
        if self.server is None:
            installer = self.installer_for_this_computer()
            installed = installer.install(log.info, self.cancel)
            command = frozen_server_command(installer.uv, installed, installed.device)
            self.server = LocalServer(self.hooks, command, self.logs)
        return self.server.ensure_running(within_s, on_wait)

    def close(self) -> None:
        self.cancel.set()
        if self.server is not None:
            self.server.close()
