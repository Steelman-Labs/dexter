import pytest

from dexter_adapter_linux.keysyms import keysym_for_key


@pytest.mark.parametrize("name", ["enter", "Enter", "ENTER", "return", "Return", "RETURN"])
def test_enter_aliases(name):
    assert keysym_for_key(name) == 0xFF0D


def test_only_named_keys_ignore_case():
    assert keysym_for_key("Ctrl") == keysym_for_key("ctrl")
    assert keysym_for_key("F10") == keysym_for_key("f10")
    assert keysym_for_key("A") == ord("A")
    assert keysym_for_key("a") == ord("a")
