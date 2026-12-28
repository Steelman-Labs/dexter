from contextlib import contextmanager
from threading import Event

import pytest

from dexter_client.adapter import Adapter, MouseWatch, ScreenLock
from dexter_client.permissions import Permission, Permissions
from dexter_client.session import open_session
from tests.client.fake_desktop import DISPLAY, FakeDesktop
from vla_client.screen import InputSurface, ScreenPoint
from vla_protocol import Platform


class GrantAll:
    def missing(self) -> list[Permission]:
        return []

    def request(self, permission: Permission) -> None:
        raise AssertionError("nothing is missing")


class NoLock:
    def acquire(self) -> None:
        pass

    def release(self) -> None:
        pass


class NoWatch:
    def stop(self) -> None:
        pass


class FakeAdapter:
    name = Platform.MACOS

    def __init__(self) -> None:
        self.fake_desktop = FakeDesktop()

    def desktop(self) -> InputSurface:
        return self.fake_desktop

    def capture(self):
        raise NotImplementedError

    def watch_mouse(self, callback, on_failure) -> MouseWatch:
        return NoWatch()

    def screen_lock(self) -> ScreenLock:
        return NoLock()

    @contextmanager
    def permissions(self):
        yield GrantAll()


def test_fake_adapter_satisfies_the_contract():
    adapter = FakeAdapter()
    assert isinstance(adapter, Adapter)
    assert isinstance(adapter.fake_desktop, InputSurface)
    with adapter.permissions() as permissions:
        assert isinstance(permissions, Permissions)
        assert permissions.missing() == []
    assert adapter.name is Platform.MACOS


def test_a_plain_object_is_not_a_adapter():
    assert not isinstance(object(), Adapter)


@pytest.mark.parametrize("count", [1, 2, 3])
def test_click_count_sends_that_many_press_and_release_pairs(count):
    desktop = FakeDesktop()
    desktop.click(ScreenPoint(10, 20), "left", count, Event())
    assert desktop.events[0] == ("move", ScreenPoint(10, 20))
    assert desktop.events[1:] == [
        event for state in range(1, count + 1) for event in (("down", "left", state), ("up", "left", state))
    ]


@pytest.mark.parametrize("count", [0, 4])
def test_click_count_outside_the_range_is_refused(count):
    with pytest.raises(ValueError, match="count"):
        FakeDesktop().click(ScreenPoint(1, 1), "left", count, Event())


def test_cancel_after_button_down_releases_the_button():
    desktop = FakeDesktop()
    stopped = Event()
    stopped.set()
    desktop.drag(ScreenPoint(0, 0), ScreenPoint(100, 100), stopped)
    assert desktop.held_buttons == []
    assert desktop.events[-1] == ("up", "left", ScreenPoint(0, 0))


def test_failure_halfway_through_typing_names_the_position_and_types_the_rest_nowhere():
    desktop = FakeDesktop(fail_after_chars=3)
    with pytest.raises(ValueError, match="position 3"):
        desktop.type_text("abcdef", Event())
    assert [event[1] for event in desktop.events] == ["a", "b", "c"]


def test_cancel_between_key_presses_releases_the_pressed_keys():
    desktop = FakeDesktop()
    stopped = Event()
    stopped.set()
    desktop.press_keys(["cmd", "a"], stopped)
    assert desktop.held_keys == []


def test_the_display_is_one_rect():
    assert FakeDesktop().display_rects() == (DISPLAY,)


def test_session_start_walks_a_adapter_in_the_documented_order(fake_adapter, thin_factory, local_address):
    session = open_session(fake_adapter, local_address)
    try:
        assert fake_adapter.order[:4] == ["lock_acquire", "permissions_enter", "watch_start", "thin_open"]
        assert fake_adapter.inside_permissions
    finally:
        session.close()
    assert not fake_adapter.inside_permissions


@pytest.mark.parametrize("operation", ["desktop", "capture", "watch_mouse"])
def test_the_strict_fake_refuses_an_operation_outside_the_permissions_context(fake_adapter, operation):
    call = getattr(fake_adapter, operation)
    arguments = (lambda at: None, lambda error: None) if operation == "watch_mouse" else ()
    with pytest.raises(RuntimeError, match=r"adapter\.permissions\(\) first"):
        call(*arguments)
