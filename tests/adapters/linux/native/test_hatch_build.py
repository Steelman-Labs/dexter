import os
import platform
import subprocess
import sys
import zipfile
from pathlib import Path

import pytest

from tests.adapters.linux.native.native_support import LINUX_PACKAGE, requires_pipewire

PYPROJECT = """[build-system]
requires = ["hatchling"]
build-backend = "hatchling.build"

[project]
name = "dexter-linux-hook-test"
version = "0.0.1"
requires-python = ">=3.12"

[tool.hatch.build.targets.wheel]
packages = ["src/dexter_adapter_linux"]

[tool.hatch.build.targets.wheel.hooks.custom]
path = "hatch_build.py"
enable-by-default = false
"""


@pytest.fixture
def project(tmp_path) -> Path:
    root = tmp_path / "linux"
    package = root / "src" / "dexter_adapter_linux" / "wayland"
    package.mkdir(parents=True)
    (root / "src" / "dexter_adapter_linux" / "__init__.py").write_text("")
    (package / "__init__.py").write_text("")
    (root / "pyproject.toml").write_text(PYPROJECT)
    (root / "hatch_build.py").write_text((LINUX_PACKAGE / "hatch_build.py").read_text())
    (root / "native").mkdir()
    (root / "native" / "wayland_capture.c").write_text((LINUX_PACKAGE / "native" / "wayland_capture.c").read_text())
    return root


def build_wheel(project: Path, **environment) -> subprocess.CompletedProcess:
    env = {
        key: value
        for key, value in os.environ.items()
        if key not in ("DEXTER_BUILD_CAPTURE_CHILD", "HATCH_BUILD_HOOKS_ENABLE")
    }
    env["HATCH_BUILD_HOOKS_ENABLE"] = "1"
    env.update(environment)
    return subprocess.run(
        [sys.executable, "-m", "build", "--wheel", "--no-isolation", "--outdir", str(project / "dist"), str(project)],
        env=env,
        capture_output=True,
        text=True,
    )


def only_wheel(project: Path) -> Path:
    (wheel,) = (project / "dist").glob("*.whl")
    return wheel


def test_without_the_variable_the_wheel_is_pure_and_has_no_child(project):
    result = build_wheel(project)
    assert result.returncode == 0, result.stderr
    wheel = only_wheel(project)
    assert wheel.name.endswith("-py3-none-any.whl")
    assert not any("dexter-wayland-capture" in name for name in zipfile.ZipFile(wheel).namelist())


def test_editable_capture_binary_is_excluded_from_the_universal_wheel(tmp_path):
    project = tmp_path / "checkout"
    package = project / "dexter_adapter_linux"
    wayland = package / "wayland"
    wayland.mkdir(parents=True)
    (package / "__init__.py").write_text("")
    (wayland / "dexter-wayland-capture").write_bytes(b"developer build")
    for filename in ("pyproject.toml", "hatch_build.py"):
        (project / filename).write_text((LINUX_PACKAGE / filename).read_text())
    result = build_wheel(project)
    assert result.returncode == 0, result.stderr
    with zipfile.ZipFile(only_wheel(project)) as archive:
        assert "dexter_adapter_linux/wayland/dexter-wayland-capture" not in archive.namelist()


def test_a_disabled_hook_builds_a_pure_wheel_even_with_the_variable(project):
    result = build_wheel(project, DEXTER_BUILD_CAPTURE_CHILD="1", HATCH_BUILD_HOOKS_ENABLE="")
    assert result.returncode == 0, result.stderr
    assert only_wheel(project).name.endswith("-py3-none-any.whl")


def test_a_value_other_than_1_fails_the_build(project):
    result = build_wheel(project, DEXTER_BUILD_CAPTURE_CHILD="yes")
    assert result.returncode != 0
    assert "must be 1 or unset" in result.stderr + result.stdout


@requires_pipewire
def test_with_the_variable_the_wheel_carries_an_executable_child_and_a_platform_tag(project):

    result = build_wheel(project, DEXTER_BUILD_CAPTURE_CHILD="1")
    assert result.returncode == 0, result.stderr + result.stdout
    wheel = only_wheel(project)
    assert wheel.name.endswith(f"-py3-none-manylinux_{glibc_tag()}_{platform.machine()}.whl")
    with zipfile.ZipFile(wheel) as archive:
        info = archive.getinfo("dexter_adapter_linux/wayland/dexter-wayland-capture")
        assert (info.external_attr >> 16) & 0o111 == 0o111
        assert archive.read(info)[:4] == b"\x7fELF"
        wheel_file = archive.read("dexter_linux_hook_test-0.0.1.dist-info/WHEEL").decode()
    assert "Root-Is-Purelib: false" in wheel_file


def glibc_tag() -> str:

    major, minor = platform.libc_ver()[1].split(".")[:2]
    return f"{major}_{minor}"
