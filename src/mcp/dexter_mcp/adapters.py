import importlib
import os
import sys
from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from types import ModuleType

from dexter_client.adapter import Adapter
from dexter_client.permissions import Permission, PermissionMissing
from dexter_mcp.config import (
    NO_RESTART_TEXT,
    RECONNECT_TEXT,
)
from dexter_mcp.local import InstalledRuntime, LocalRuntime, SourceRuntime
from dexter_setup.local_server import LocalServerError, LocalServerHooks

Importer = Callable[[str], ModuleType]


class SessionKind(Enum):
    MAC = "mac"
    WINDOWS = "windows"
    X11 = "x11"
    WAYLAND = "wayland"


class UnsupportedSession(Exception):
    pass


def linux_kind(environ: Mapping[str, str]) -> SessionKind:
    declared = environ.get("XDG_SESSION_TYPE") or None
    if declared == "wayland":
        return SessionKind.WAYLAND
    if declared == "x11":
        return SessionKind.X11
    if declared is not None:
        raise UnsupportedSession(
            f"XDG_SESSION_TYPE is {declared!r}. Dexter-1 needs a graphical X11 or Wayland session."
        )
    if environ.get("WAYLAND_DISPLAY"):
        return SessionKind.WAYLAND
    if environ.get("DISPLAY"):
        return SessionKind.X11
    raise UnsupportedSession(
        "No graphical session was found: XDG_SESSION_TYPE, WAYLAND_DISPLAY and DISPLAY are all unset. "
        "Start Dexter-1 from a desktop session."
    )


def session_kind(system: str, environ: Mapping[str, str]) -> SessionKind:
    if system == "darwin":
        return SessionKind.MAC
    if system == "win32":
        return SessionKind.WINDOWS
    if system.startswith("linux"):
        return linux_kind(environ)
    raise UnsupportedSession(f"Dexter-1 runs on macOS, Windows and Linux, and this system is {system!r}.")


def use_kde(environ: Mapping[str, str]) -> bool:
    backend = environ.get("DEXTER_LINUX_BACKEND", "auto").lower()
    if backend not in ("auto", "kde", "generic"):
        raise ValueError("DEXTER_LINUX_BACKEND must be auto, kde or generic")
    desktop = environ.get("XDG_CURRENT_DESKTOP", "").upper().split(":")
    return backend == "kde" or (backend == "auto" and "KDE" in desktop)


def make_adapter(
    kind: SessionKind, importer: Importer, tokens: Callable[[], object], environ: Mapping[str, str] | None = None
) -> Adapter:
    if kind is SessionKind.MAC:
        return importer("dexter_adapter_mac").MacAdapter()
    if kind is SessionKind.WINDOWS:
        return importer("dexter_adapter_windows").WindowsAdapter()
    if environ is None:
        environ = {}
    kde = use_kde(environ)
    linux = importer("dexter_adapter_linux")
    if kind is SessionKind.X11:
        return linux.KdeX11Adapter() if kde else linux.X11Adapter()
    clipboard = environ.get("DEXTER_WAYLAND_UNICODE", "1" if kde else "0")
    if clipboard not in ("0", "1"):
        raise ValueError("DEXTER_WAYLAND_UNICODE must be 0 or 1")
    if kde:
        backend = environ.get("DEXTER_LINUX_INPUT", "portal")
        if backend == "uinput":
            return linux.KdeWaylandAdapter(
                screencast_token_store=tokens(), input_backend=backend, clipboard_typing=clipboard == "1"
            )
        return linux.KdeWaylandAdapter(tokens(), input_backend=backend, clipboard_typing=clipboard == "1")
    return linux.WaylandAdapter(tokens(), clipboard_typing=True) if clipboard == "1" else linux.WaylandAdapter(tokens())


def make_hooks(system: str, importer: Importer) -> LocalServerHooks:
    if system == "darwin":
        return importer("dexter_setup.mac").MacHooks()
    if system == "win32":
        return importer("dexter_setup.windows").WindowsHooks()
    if system.startswith("linux"):
        return importer("dexter_setup.linux").LinuxHooks()
    raise UnsupportedSession(f"Dexter-1 runs on macOS, Windows and Linux, and this system is {system!r}.")


def app_target(app: str | None) -> str:
    return f"the app {app}" if app is not None else "the app that started this MCP, such as your terminal or Claude"


def mac_prompt(permission: Permission, app: str | None) -> str:
    target = app_target(app)
    text = (
        f"Dexter-1 needs {permission.value} for {target}. I opened System Settings at {permission.value}. "
        f"Switch it on for {target}, then press Done here."
    )
    if permission is Permission.SCREEN_RECORDING:
        text += f" {NO_RESTART_TEXT}"
    return text


def generic_prompt(permission: Permission, _app: str | None) -> str:
    return f"Dexter-1 needs {permission.value}. Grant it in your system settings, then press Done here."


def mac_refusal(error: PermissionMissing, stale_trust_text: str, app: str | None) -> str:
    if error.recovery == stale_trust_text:
        return RECONNECT_TEXT
    names = " and ".join(permission.value for permission in error.missing)
    target = app_target(app)
    return (
        f"{names} {'is' if len(error.missing) == 1 else 'are'} off for {target}. I opened System Settings. "
        f"Switch {names} on for {target}. {NO_RESTART_TEXT} Then call act again."
    )


@dataclass(frozen=True)
class System:
    adapter: Callable[[], Adapter]
    launcher_app: Callable[[], str | None]
    prompt_text: Callable[[Permission, str | None], str]
    refusal_text: Callable[[PermissionMissing, str | None], str]
    local: Callable[[], LocalRuntime] | None
    change_display: Callable[[], None] | None


def local_runtime_factory(
    system: str, importer: Importer, data_dir: Path, logs: Path, local_server_from: str | None
) -> Callable[[], LocalRuntime] | None:
    hooks = make_hooks(system, importer)
    try:
        hooks.device()
    except LocalServerError:
        return None

    def local() -> LocalRuntime:
        if system == "darwin":
            return SourceRuntime(hooks, local_server_from, logs)
        return InstalledRuntime(hooks, data_dir, logs)

    return local


def display_changer(
    system: str, environ: Mapping[str, str], token_store: Callable[[], object]
) -> Callable[[], None] | None:
    try:
        wayland = session_kind(system, environ) is SessionKind.WAYLAND
    except UnsupportedSession:
        return None
    if not wayland:
        return None

    def change_display() -> None:
        token_store().clear()

    return change_display


def mac_system(importer: Importer, adapter, local, change_display) -> System:
    permissions = importer("dexter_adapter_mac.permissions")

    def launcher_app() -> str | None:
        return permissions.find_launcher_app(os.getpid())

    def refusal_text(error: PermissionMissing, app: str | None) -> str:
        return mac_refusal(error, permissions.STALE_TRUST_TEXT, app)

    return System(adapter, launcher_app, mac_prompt, refusal_text, local, change_display)


def select_system(
    system: str = sys.platform,
    environ: Mapping[str, str] = os.environ,
    *,
    importer: Importer = importlib.import_module,
    data_dir: Path,
    logs: Path,
    local_server_from: str | None = None,
) -> System:
    tokens: list[object] = []

    def token_store() -> object:
        if not tokens:
            store = importer("dexter_setup.tokens").KeyringTokenStore
            screencast = use_kde(environ) and environ.get("DEXTER_LINUX_INPUT") == "uinput"
            tokens.append(store(screencast=True) if screencast else store())
        return tokens[0]

    def adapter() -> Adapter:
        return make_adapter(session_kind(system, environ), importer, token_store, environ)

    local = local_runtime_factory(system, importer, data_dir, logs, local_server_from)
    change_display = display_changer(system, environ, token_store)
    if system == "darwin":
        return mac_system(importer, adapter, local, change_display)
    return System(adapter, lambda: None, generic_prompt, lambda error, _app: str(error), local, change_display)
