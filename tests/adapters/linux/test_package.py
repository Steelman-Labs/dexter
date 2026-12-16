import subprocess
import sys

import pytest

import dexter_adapter_linux


def test_importing_the_package_loads_no_backend():
    # A fresh interpreter: other test modules import the backends into this one.
    probe = "import sys, dexter_adapter_linux; print(sorted(m for m in sys.modules if m.count('.') == 1 and m.startswith('dexter_adapter_linux.')))"
    result = subprocess.run([sys.executable, "-I", "-c", probe], capture_output=True, text=True, check=True)
    assert result.stdout.strip() == "[]"


def test_the_package_exports_every_adapter():
    assert dexter_adapter_linux.__all__ == ["HyprlandAdapter", "WaylandAdapter", "X11Adapter"]


def test_an_unknown_name_raises_attribute_error():
    with pytest.raises(AttributeError, match="Nothing"):
        dexter_adapter_linux.__getattr__("Nothing")
