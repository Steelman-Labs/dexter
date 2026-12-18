import subprocess
import sys

import pytest

import dexter_adapter_linux


def test_importing_the_package_loads_no_backend():
    subprocess.run(
        [
            sys.executable,
            "-c",
            "import dexter_adapter_linux, sys; "
            "assert not any(f'dexter_adapter_linux.{name}' in sys.modules for name in ('x11', 'wayland', 'kde'))",
        ],
        check=True,
    )


def test_the_package_exports_all_adapters():
    assert dexter_adapter_linux.__all__ == ["KdeWaylandAdapter", "KdeX11Adapter", "WaylandAdapter", "X11Adapter"]


def test_an_unknown_name_raises_attribute_error():
    with pytest.raises(AttributeError, match="Nothing"):
        dexter_adapter_linux.__getattr__("Nothing")
