import re
import tomllib
from pathlib import Path
from urllib.parse import urlparse

import pytest

SERVER_DIR = Path(__file__).resolve().parents[2] / "src" / "server"
CU128_INDEX = "https://download.pytorch.org/whl/cu128"
PYPI_INDEX = "https://pypi.org/simple"
PYTORCH_WHEEL_HOSTS = {"download.pytorch.org", "download-r2.pytorch.org"}
TORCH_VERSION = "2.10.0"
TORCHVISION_VERSION = "0.25.0"
LINUX_ONLY_MARKER = "platform_machine == 'x86_64' and sys_platform == 'linux'"


@pytest.fixture(scope="module")
def lock():
    return tomllib.loads((SERVER_DIR / "uv.lock").read_text())


@pytest.fixture(scope="module")
def pyproject():
    return tomllib.loads((SERVER_DIR / "pyproject.toml").read_text())


def packages(lock, name):
    found = [p for p in lock["package"] if p["name"] == name]
    assert found, f"{name} is missing from uv.lock"
    return found


def package_at(lock, name, index, version):
    found = [p for p in packages(lock, name) if p["source"] == {"registry": index} and p["version"] == version]
    assert len(found) == 1, f"{name} {version} from {index} is not locked exactly once"
    return found[0]


def wheel_names(package):
    return [wheel["url"].rsplit("/", 1)[-1] for wheel in package["wheels"]]


def dependency_markers(package, name):
    return [d.get("marker") for d in package["dependencies"] if d["name"] == name]


def server_package(lock):
    return packages(lock, "dexter-server")[0]


def test_xpu_wheels_are_pinned_and_match_the_windows_pytorch_versions(lock):
    requirements = (SERVER_DIR / "requirements-xpu-win.txt").read_text()
    versions = {}
    for line in requirements.splitlines():
        if not line or line.startswith("#"):
            continue
        match = re.fullmatch(r"([a-z0-9-]+)==([a-z0-9.+]+) --hash=sha256:[0-9a-f]{64}", line)
        assert match, line
        name, version = match.groups()
        assert name not in versions
        versions[name] = version
    for name in ("torch", "torchvision"):
        cuda = server_dependencies_by_index(lock, name)[CU128_INDEX]["version"]
        assert versions[name] == cuda.split("+")[0] + "+xpu"
    assert {"pyelftools", "triton-xpu", "intel-sycl-rt"} <= versions.keys()


@pytest.mark.parametrize(
    "name, version",
    [("torch", TORCH_VERSION), ("torchvision", TORCHVISION_VERSION)],
)
def test_windows_resolves_to_cu128_wheels_at_the_pinned_version(lock, name, version):
    package = package_at(lock, name, CU128_INDEX, f"{version}+cu128")
    assert package["resolution-markers"] == ["sys_platform == 'win32'"]
    names = wheel_names(package)
    assert names
    assert all(n.startswith(f"{name}-{version}%2Bcu128-") for n in names)
    assert all(n.endswith("win_amd64.whl") for n in names)
    assert all(
        urlparse(wheel["url"]).hostname in PYTORCH_WHEEL_HOSTS and urlparse(wheel["url"]).path.startswith("/whl/cu128/")
        for wheel in package["wheels"]
    )


def server_dependencies_by_index(lock, name):
    dependencies = [d for d in server_package(lock)["dependencies"] if d["name"] == name]
    return {d["source"]["registry"]: d for d in dependencies}


def test_server_picks_the_cu128_torch_only_on_windows(lock):
    by_index = server_dependencies_by_index(lock, "torch")
    assert by_index[CU128_INDEX]["marker"] == "sys_platform == 'win32'"
    assert by_index[CU128_INDEX]["version"] == f"{TORCH_VERSION}+cu128"
    assert by_index[PYPI_INDEX]["marker"] == "sys_platform != 'win32'"
    assert set(by_index) == {CU128_INDEX, PYPI_INDEX}


def test_server_picks_the_cu128_torchvision_only_on_windows(lock):
    by_index = server_dependencies_by_index(lock, "torchvision")
    assert by_index[CU128_INDEX]["marker"] == "sys_platform == 'win32'"
    assert by_index[CU128_INDEX]["version"] == f"{TORCHVISION_VERSION}+cu128"
    assert set(by_index) == {CU128_INDEX}


def test_torchvision_cu128_uses_the_cu128_torch(lock):
    torchvision = package_at(lock, "torchvision", CU128_INDEX, f"{TORCHVISION_VERSION}+cu128")
    torch_dependencies = [d for d in torchvision["dependencies"] if d["name"] == "torch"]
    assert len(torch_dependencies) == 1
    assert torch_dependencies[0]["source"] == {"registry": CU128_INDEX}
    assert torch_dependencies[0]["version"] == f"{TORCH_VERSION}+cu128"


def test_pyproject_pins_windows_builds_to_the_explicit_cu128_index(pyproject):
    dependencies = pyproject["project"]["dependencies"]
    assert f"torch=={TORCH_VERSION} ; sys_platform == 'win32'" in dependencies
    assert f"torchvision=={TORCHVISION_VERSION} ; sys_platform == 'win32'" in dependencies
    indexes = pyproject["tool"]["uv"]["index"]
    assert indexes == [{"name": "pytorch-cu128", "url": CU128_INDEX, "explicit": True}]
    sources = pyproject["tool"]["uv"]["sources"]
    for name in ("torch", "torchvision"):
        assert sources[name] == {
            "index": "pytorch-cu128",
            "marker": "sys_platform == 'win32'",
        }


def test_linux_and_mac_keep_the_pypi_builds(lock):
    torch = package_at(lock, "torch", PYPI_INDEX, TORCH_VERSION)
    torchvision = package_at(lock, "torchvision", PYPI_INDEX, TORCHVISION_VERSION)
    torch_wheels = wheel_names(torch)
    assert any("manylinux_2_28_x86_64" in n for n in torch_wheels)
    assert any("manylinux_2_28_aarch64" in n for n in torch_wheels)
    assert any("macosx_11_0_arm64" in n for n in torch_wheels)
    assert not any("win_amd64" in n for n in torch_wheels)
    torchvision_wheels = wheel_names(torchvision)
    assert any("manylinux_2_28_x86_64" in n for n in torchvision_wheels)
    assert any("macosx_12_0_arm64" in n for n in torchvision_wheels)
    assert not any("win_amd64" in n for n in torchvision_wheels)


def test_linux_cuda_stack_stays_with_the_pypi_torch(lock):
    torch = package_at(lock, "torch", PYPI_INDEX, TORCH_VERSION)
    for name in ("triton", "cuda-bindings", "nvidia-cudnn-cu12", "nvidia-nccl-cu12"):
        assert dependency_markers(torch, name) == [LINUX_ONLY_MARKER]
    cu128 = package_at(lock, "torch", CU128_INDEX, f"{TORCH_VERSION}+cu128")
    assert not [d for d in cu128["dependencies"] if d["name"].startswith("nvidia-")]


def test_platform_specific_server_dependencies_are_unchanged(pyproject):
    dependencies = pyproject["project"]["dependencies"]
    assert "flash-linear-attention>=0.5.0,<1; sys_platform == 'linux'" in dependencies
    assert "mlx>=0.32.5 ; sys_platform == 'darwin'" in dependencies


def test_dev_group_keeps_dexter_interfaces_without_the_mac_extra(pyproject, lock):
    assert "dexter-interfaces" in pyproject["dependency-groups"]["dev"]
    assert not any("[mac]" in d for d in pyproject["dependency-groups"]["dev"])
    package = server_package(lock)
    assert {"name": "dexter-interfaces"} in package["dev-dependencies"]["dev"]
    interfaces = packages(lock, "dexter-interfaces")[0]
    assert "optional-dependencies" not in interfaces
