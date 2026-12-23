from types import SimpleNamespace

from dexter_mcp.adapters import select_system
from dexter_setup.tokens import KeyringTokenStore


def test_select_kde_only_for_kde(tmp_path):
    made = []

    def build(**kwargs):
        made.append(kwargs)
        return "KDE"

    platform = SimpleNamespace(
        KdeWaylandAdapter=lambda *args, **kw: build(**kw), WaylandAdapter=lambda *args: "generic"
    )
    modules = {
        "dexter_adapter_linux": platform,
        "dexter_setup.linux": SimpleNamespace(LinuxHooks=lambda: SimpleNamespace(device=lambda: "cpu")),
        "dexter_setup.tokens": SimpleNamespace(KeyringTokenStore=object),
    }
    env = {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE"}
    system = select_system("linux", env, importer=modules.__getitem__, data_dir=tmp_path, logs=tmp_path)
    assert system.adapter() == "KDE"
    assert made[-1]["clipboard_typing"]
    assert made[-1]["input_backend"] == "portal"
    env["DEXTER_LINUX_BACKEND"] = "generic"
    assert system.adapter() == "generic"


def test_changing_kde_screencast_never_removes_the_remote_desktop_grant(tmp_path, memory_keyring):
    env = {"XDG_SESSION_TYPE": "wayland", "XDG_CURRENT_DESKTOP": "KDE", "DEXTER_LINUX_INPUT": "uinput"}
    system = select_system("linux", env, data_dir=tmp_path, logs=tmp_path)
    KeyringTokenStore().replace("remote")
    KeyringTokenStore(screencast=True).replace("screen")
    system.change_display()
    assert KeyringTokenStore(screencast=True).load() is None
    assert KeyringTokenStore().load() == "remote"
