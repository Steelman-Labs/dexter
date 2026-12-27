import subprocess
import sys
from pathlib import Path

import pytest

import dexter_adapter_mac
from dexter_adapter_mac import MacAdapter
from dexter_adapter_mac import adapter as adapter_module
from dexter_adapter_mac.desktop import MacDesktop
from dexter_adapter_mac.frames import SckFrameSource
from dexter_adapter_mac.permissions import MacPermissions
from dexter_client.adapter import Adapter
from dexter_client.file_lock import FileScreenLock
from dexter_client.permissions import Permissions
from vla_client.screen import InputSurface
from vla_protocol import Platform


@pytest.fixture(scope="module")
def mac() -> MacAdapter:
    return MacAdapter()


def test_the_mac_adapter_satisfies_the_adapter_contract(mac):
    assert isinstance(mac, Adapter)
    assert mac.name is Platform.MACOS


def test_the_desktop_is_one_shared_mac_desktop(mac):
    assert isinstance(mac.desktop(), MacDesktop)
    assert isinstance(mac.desktop(), InputSurface)
    assert mac.desktop() is mac.desktop()


def test_capture_is_a_fresh_unstarted_child_frame_source_each_time(mac):
    first, second = mac.capture(), mac.capture()
    assert isinstance(first, SckFrameSource)
    assert first is not second
    assert first.stream.hidden_app_pid is None


def test_capture_hides_the_app_the_adapter_names():
    assert MacAdapter(hidden_app_pid=4242).capture().stream.hidden_app_pid == 4242


def test_the_screen_lock_is_the_file_the_plugin_has_always_used(mac):
    lock = mac.screen_lock()
    assert isinstance(lock, FileScreenLock)
    assert lock.path == Path.home() / "Library" / "Application Support" / "Dexter" / "screen.lock"


def test_the_permissions_context_yields_the_mac_permissions(mac):
    with mac.permissions() as permissions:
        assert isinstance(permissions, MacPermissions)
        assert isinstance(permissions, Permissions)


def test_the_mouse_watch_starts_on_the_callback_and_is_returned_running(monkeypatch, mac):
    log: list = []

    class FakeWatch:
        def __init__(self, callback, on_failure) -> None:
            log.append(("made", callback, on_failure))

        def start(self) -> None:
            log.append("started")

        def stop(self) -> None:
            log.append("stopped")

    monkeypatch.setattr(adapter_module, "MacUserMouse", FakeWatch)

    def callback(at: float) -> None:
        return None

    def on_failure(error: Exception) -> None:
        return None

    watch = mac.watch_mouse(callback, on_failure)
    assert log == [("made", callback, on_failure), "started"]
    watch.stop()
    assert log[-1] == "stopped"


def test_importing_the_package_loads_no_native_library():
    probe = "import sys, dexter_adapter_mac; print([m for m in ('Quartz', 'ScreenCaptureKit', 'pynput') if m in sys.modules])"
    loaded = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True)
    assert loaded.stdout.strip() == "[]"


def test_the_package_refuses_a_name_it_does_not_export():
    with pytest.raises(AttributeError, match="no attribute"):
        dexter_adapter_mac.__getattr__("Nothing")
