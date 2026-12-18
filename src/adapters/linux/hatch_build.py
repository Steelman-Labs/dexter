import os
import platform
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from hatchling.builders.hooks.plugin.interface import BuildHookInterface

BUILD_VARIABLE = "DEXTER_BUILD_CAPTURE_CHILD"
SOURCE = Path("native") / "wayland_capture.c"
CHILD_NAME = "dexter-wayland-capture"
CHILD_PACKAGE_PATH = f"dexter_adapter_linux/wayland/{CHILD_NAME}"
WARNINGS = ["-O2", "-Wall", "-Wextra", "-Werror"]


class CaptureChildBuildHook(BuildHookInterface):
    PLUGIN_NAME = "custom"

    def initialize(self, version, build_data):
        requested = os.environ.get(BUILD_VARIABLE)
        if requested is None or self.target_name != "wheel":
            return
        if requested != "1":
            raise RuntimeError(f"{BUILD_VARIABLE} must be 1 or unset, got {requested!r}")
        if sys.platform != "linux":
            raise RuntimeError(f"the capture child builds on Linux only, this is {sys.platform}")
        self.build_directory = tempfile.mkdtemp(prefix="dexter-capture-child-")
        child = Path(self.build_directory) / CHILD_NAME
        compile_child(Path(self.root) / SOURCE, child)
        build_data["force_include"][str(child)] = CHILD_PACKAGE_PATH
        build_data["pure_python"] = False
        build_data["tag"] = f"py3-none-{platform_tag()}"

    def finalize(self, version, build_data, artifact_path):
        directory = getattr(self, "build_directory", None)
        if directory is not None:
            shutil.rmtree(directory)


def platform_tag() -> str:
    library, glibc = platform.libc_ver()
    if library != "glibc":
        raise RuntimeError(f"the capture child wheel needs glibc, this system reports {library!r}")
    # Tag local builds for the actual host. The release workflow checks
    # the exact filename consumed by the packaged plugin.
    major, minor = glibc.split(".")[:2]
    return f"manylinux_{major}_{minor}_{platform.machine()}"


def compile_child(source: Path, output: Path) -> None:
    compiler = os.environ.get("CC", "cc")
    flags = subprocess.run(
        ["pkg-config", "--cflags", "--libs", "libpipewire-0.3"], check=True, capture_output=True, text=True
    ).stdout.split()
    subprocess.run([compiler, *WARNINGS, "-o", str(output), str(source), *flags], check=True)


if __name__ == "__main__":
    # Editable installs have no wheel build step. Build the same helper in place.
    root = Path(__file__).resolve().parent
    destination = root / CHILD_PACKAGE_PATH
    with tempfile.TemporaryDirectory(dir=destination.parent) as temp:
        child = Path(temp) / CHILD_NAME
        compile_child(root / SOURCE, child)
        child.replace(destination)
