import importlib
import sys

import pytest

pytestmark = pytest.mark.skipif(sys.platform != "linux", reason="requires the Linux adapters")


@pytest.mark.parametrize("name", ["enter", "Enter", "ENTER", "return", "Return", "RETURN"])
def test_linux_enter_aliases_resolve_to_return(name):
    wayland = importlib.import_module("dexter_adapter_linux.wayland.keysyms")
    x11 = importlib.import_module("dexter_adapter_linux.x11.keys")
    assert wayland.keysym_for_key(name) == 0xFF0D
    assert x11.resolve_keys([name, "A", "a"]) == [0xFF0D, ord("A"), ord("a")]
