import importlib
import os
import sys
from pathlib import Path
from types import ModuleType

import pytest

from dexter_client.permissions import Permission, PermissionMissing
from dexter_mcp.adapters import (
    SessionKind,
    UnsupportedSession,
    make_adapter,
    make_hooks,
    select_system,
    session_kind,
)
from dexter_setup.tokens import KeyringTokenStore


class Importer:
    def __init__(self) -> None:
        self.names: list[str] = []
        self.adapter_args: list[tuple] = []

    def __call__(self, name: str) -> ModuleType:
        self.names.append(name)
        module = ModuleType(name)
        outer = self

        def maker(label: str):
            def make(*args):
                outer.adapter_args.append((label, *args))
                return label

            return make

        for label in ("MacAdapter", "WindowsAdapter", "X11Adapter", "WaylandAdapter", "HyprlandAdapter", "MacHooks", "WindowsHooks", "LinuxHooks"):
            setattr(module, label, maker(label))
        return module


@pytest.mark.parametrize(
    ("system", "environ", "kind"),
    [
        ("darwin", {}, SessionKind.MAC),
        ("win32", {}, SessionKind.WINDOWS),
        ("linux", {"XDG_SESSION_TYPE": "x11", "WAYLAND_DISPLAY": "wayland-0"}, SessionKind.X11),
        ("linux", {"XDG_SESSION_TYPE": "wayland", "DISPLAY": ":0"}, SessionKind.WAYLAND),
        ("linux", {"WAYLAND_DISPLAY": "wayland-0", "DISPLAY": ":0"}, SessionKind.WAYLAND),
        ("linux", {"DISPLAY": ":0"}, SessionKind.X11),
        ("linux", {"XDG_SESSION_TYPE": "", "DISPLAY": ":0"}, SessionKind.X11),
    ],
)
def test_the_session_kind_follows_the_phase_8_rules(system, environ, kind):
    assert session_kind(system, environ) is kind


def test_hyprland_is_chosen_only_for_its_own_wayland_display(tmp_path):
    instance = tmp_path / "hypr" / "sig"
    instance.mkdir(parents=True)
    (instance / "hyprland.lock").write_text("999999999\nwayland-1\n")
    hyprland = {"XDG_RUNTIME_DIR": str(tmp_path), "HYPRLAND_INSTANCE_SIGNATURE": "sig", "WAYLAND_DISPLAY": "wayland-1"}
    assert session_kind("linux", {**hyprland, "XDG_SESSION_TYPE": "wayland"}) is SessionKind.HYPRLAND
    assert session_kind("linux", hyprland) is SessionKind.HYPRLAND
    assert session_kind("linux", {**hyprland, "XDG_SESSION_TYPE": "x11"}) is SessionKind.X11
    # A nested compositor inherits the signature, and a stale one names no live instance.
    assert session_kind("linux", {**hyprland, "WAYLAND_DISPLAY": "wayland-2"}) is SessionKind.WAYLAND
    assert session_kind("linux", {**hyprland, "HYPRLAND_INSTANCE_SIGNATURE": "gone"}) is SessionKind.WAYLAND


def test_a_signature_from_before_hyprland_restarted_is_refused_with_the_way_out(tmp_path):
    instance = tmp_path / "hypr" / "new"
    instance.mkdir(parents=True)
    (instance / "hyprland.lock").write_text(f"{os.getpid()}\nwayland-1\n")
    stale = {"XDG_RUNTIME_DIR": str(tmp_path), "HYPRLAND_INSTANCE_SIGNATURE": "old", "WAYLAND_DISPLAY": "wayland-1"}
    if Path("/proc").exists():
        with pytest.raises(UnsupportedSession, match="Hyprland was restarted"):
            session_kind("linux", stale)
    # Another compositor on its own display keeps its portal.
    assert session_kind("linux", {**stale, "WAYLAND_DISPLAY": "wayland-0"}) is SessionKind.WAYLAND


@pytest.mark.parametrize(
    ("system", "environ", "message"),
    [
        ("linux", {}, "No graphical session"),
        ("linux", {"XDG_SESSION_TYPE": "tty", "DISPLAY": ":0"}, "'tty'"),
        ("freebsd", {}, "'freebsd'"),
    ],
)
def test_a_missing_or_unsupported_session_is_refused_by_name(system, environ, message):
    with pytest.raises(UnsupportedSession, match=message):
        session_kind(system, environ)


@pytest.mark.parametrize(
    ("kind", "package", "label"),
    [
        (SessionKind.MAC, "dexter_adapter_mac", "MacAdapter"),
        (SessionKind.WINDOWS, "dexter_adapter_windows", "WindowsAdapter"),
        (SessionKind.X11, "dexter_adapter_linux", "X11Adapter"),
        (SessionKind.WAYLAND, "dexter_adapter_linux", "WaylandAdapter"),
        (SessionKind.HYPRLAND, "dexter_adapter_linux", "HyprlandAdapter"),
    ],
)
def test_only_the_selected_adapter_package_is_imported(kind, package, label):
    importer = Importer()
    assert make_adapter(kind, importer, lambda: "store") == label
    assert importer.names == [package]


def test_wayland_gets_the_token_store_and_x11_gets_none():
    importer = Importer()
    make_adapter(SessionKind.WAYLAND, importer, lambda: "store")
    make_adapter(SessionKind.X11, importer, lambda: "store")
    assert importer.adapter_args == [("WaylandAdapter", "store"), ("X11Adapter",)]


@pytest.mark.parametrize(
    ("system", "module", "label"),
    [
        ("darwin", "dexter_setup.mac", "MacHooks"),
        ("win32", "dexter_setup.windows", "WindowsHooks"),
        ("linux", "dexter_setup.linux", "LinuxHooks"),
    ],
)
def test_the_local_server_hooks_come_from_the_module_of_the_system(system, module, label):
    importer = Importer()
    assert make_hooks(system, importer) == label
    assert importer.names == [module]


def test_a_headless_linux_selects_a_system_and_refuses_only_when_the_adapter_is_asked_for(tmp_path):
    system = select_system("linux", {}, data_dir=tmp_path, logs=tmp_path)
    assert system.change_display is None
    with pytest.raises(UnsupportedSession):
        system.adapter()


def test_a_wayland_session_offers_the_display_change_and_clears_the_saved_token(tmp_path, memory_keyring):
    system = select_system("linux", {"XDG_SESSION_TYPE": "wayland"}, data_dir=tmp_path, logs=tmp_path)
    KeyringTokenStore().replace("token")
    assert system.change_display is not None
    system.change_display()
    assert KeyringTokenStore().load() is None


def test_an_x11_session_offers_no_display_change(tmp_path):
    system = select_system("linux", {"XDG_SESSION_TYPE": "x11"}, data_dir=tmp_path, logs=tmp_path)
    assert system.change_display is None


@pytest.mark.skipif(sys.platform != "darwin", reason="loads the native macOS permissions adapter")
def test_a_mac_names_the_app_in_its_prompt_and_tells_a_stale_process_to_reconnect(tmp_path):
    system = select_system("darwin", {}, data_dir=tmp_path, logs=tmp_path)
    assert "for the app Terminal" in system.prompt_text(Permission.ACCESSIBILITY, "Terminal")
    stale = importlib.import_module("dexter_adapter_mac.permissions").STALE_TRUST_TEXT
    text = system.refusal_text(PermissionMissing([Permission.ACCESSIBILITY], stale), None)
    assert "choose Reconnect" in text
    assert "are off" in system.refusal_text(
        PermissionMissing([Permission.SCREEN_RECORDING, Permission.ACCESSIBILITY], "x"), "Terminal"
    )

