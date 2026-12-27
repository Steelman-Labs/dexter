import importlib

import pytest

from dexter_client.permissions import Permissions
from tests.adapters.linux.x11_support import require_display
from vla_client.screen import InputSurface, PixelFrameSource


@pytest.fixture
def adapter():
    require_display()
    return importlib.import_module("dexter_adapter_linux.x11").X11Adapter()


def test_the_adapter_hands_out_a_working_desktop_and_frame_source(adapter):
    desktop, source = adapter.desktop(), adapter.capture()

    assert isinstance(desktop, InputSurface)
    assert isinstance(source, PixelFrameSource)
    source.start(desktop.display_rects()[0])
    try:
        source.check()
    finally:
        source.stop()


def test_the_permission_context_gives_the_session_its_permissions(adapter):
    with adapter.permissions() as permissions:
        assert isinstance(permissions, Permissions)
        assert permissions.missing() == []


def test_the_watch_the_adapter_hands_out_stops(adapter):
    watch = adapter.watch_mouse(lambda _at: None, lambda _error: None)
    watch.stop()
