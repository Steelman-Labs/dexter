import json
import os
import re
import shutil
import subprocess
import sys
import textwrap
import tomllib
from pathlib import Path

import pytest

REPO_DIR = Path(__file__).resolve().parents[2]
SRC_DIR = REPO_DIR / "src"
MCP_DIR = SRC_DIR / "mcp"
PYTHON_VERSION = "3.11"
INSTALL_TIMEOUT_S = 600
FORBIDDEN = ["torch", "transformers", "lerobot", "peft", "pyarrow", "PySide6"]
PRIVATE_URL = re.compile(r"git\+(ssh|https?)://|@\s*git|ssh://", re.IGNORECASE)
PYPROJECTS = (
    "pyproject.toml",
    "src/interfaces/pyproject.toml",
    "src/client/pyproject.toml",
    "src/adapters/chrome/pyproject.toml",
    "src/adapters/mac/pyproject.toml",
    "src/adapters/windows/pyproject.toml",
    "src/adapters/linux/pyproject.toml",
    "src/setup/pyproject.toml",
    "src/mcp/pyproject.toml",
)

IMPORT_ALL = textwrap.dedent(
    """
    import importlib, importlib.metadata, json, pkgutil, sys
    import dexter_client, dexter_adapter_mac, dexter_mcp, dexter_setup

    names = [m.name for p in (dexter_client, dexter_adapter_mac, dexter_mcp, dexter_setup) for m in pkgutil.walk_packages(p.__path__, p.__name__ + ".")]
    for name in names:
        importlib.import_module(name)
    distributions = sorted(d.metadata["Name"].lower().replace("_", "-") for d in importlib.metadata.distributions())
    top_level = sorted({n.split(".")[0] for n in sys.modules})
    print(json.dumps({"modules": names, "distributions": distributions, "top_level": top_level}))
    """
)


def run(command: list[str], **kwargs) -> subprocess.CompletedProcess:
    return subprocess.run(command, capture_output=True, text=True, timeout=INSTALL_TIMEOUT_S, check=True, **kwargs)


def test_iv2_no_dependency_is_a_url():
    for name in PYPROJECTS:
        project = tomllib.loads((REPO_DIR / name).read_text())["project"]
        requirements = [
            *project.get("dependencies", []),
            *(r for extra in project.get("optional-dependencies", {}).values() for r in extra),
        ]
        assert [r for r in requirements if PRIVATE_URL.search(r) or "@" in r] == [], name


@pytest.mark.integration
def test_iv1_every_module_imports_in_an_empty_environment_without_model_dependencies(tmp_path):
    env_dir = tmp_path / "empty-env"
    run(["uv", "venv", "--python", PYTHON_VERSION, str(env_dir)])
    python = env_dir / "bin" / "python"
    run(
        [
            "uv",
            "pip",
            "install",
            "--python",
            str(python),
            str(MCP_DIR),
            str(SRC_DIR / "client"),
            str(SRC_DIR / "adapters" / "mac"),
            str(SRC_DIR / "setup"),
            str(SRC_DIR / "interfaces"),
        ]
    )
    answer = json.loads(run([str(python), "-I", "-c", IMPORT_ALL], cwd=tmp_path).stdout)
    assert {"dexter-adapter-chrome", "playwright"}.isdisjoint(answer["distributions"])
    assert "dexter_mcp.server" in answer["modules"]
    assert "dexter_setup.local_server" in answer["modules"]
    assert "dexter_mcp.adapters" in answer["modules"]
    assert "dexter_adapter_mac.capture" in answer["modules"]
    assert {"vla_client", "vla_protocol"} <= set(answer["top_level"])
    forbidden_found = [
        name for name in FORBIDDEN if name in answer["top_level"] or name.lower() in answer["distributions"]
    ]
    assert forbidden_found == []


DIRECT_URLS = textwrap.dedent(
    """
    import importlib.metadata, json

    print(json.dumps({name: json.loads(importlib.metadata.distribution(name).read_text("direct_url.json")) for name in ("dexter-client", "dexter-interfaces", "dexter-adapter-chrome", "dexter-adapter-mac", "dexter-setup")}))
    """
)


def snapshot_of_the_working_tree(target: Path) -> tuple[Path, str]:
    target.mkdir()
    listed = run(["git", "ls-files", "-z", "--cached", "--others", "--exclude-standard"], cwd=REPO_DIR).stdout
    for name in filter(None, listed.split("\0")):
        source = REPO_DIR / name
        if source.is_file():
            (target / name).parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target / name)
    identity = ["-c", "user.name=snapshot", "-c", "user.email=snapshot@example.com"]
    run(["git", "init", "-q"], cwd=target)
    run(["git", "add", "-A"], cwd=target)
    run(["git", *identity, "commit", "-q", "-m", "snapshot"], cwd=target)
    return target, run(["git", "rev-parse", "HEAD"], cwd=target).stdout.strip()


@pytest.mark.integration
def test_installing_the_mcp_from_a_git_subdirectory_takes_its_siblings_from_the_same_commit(tmp_path):
    repo, commit = snapshot_of_the_working_tree(tmp_path / "snapshot")
    env_dir = tmp_path / "empty-env"
    run(["uv", "venv", "--python", PYTHON_VERSION, str(env_dir)])
    python = env_dir / "bin" / "python"
    run(["uv", "pip", "install", "--python", str(python), f"dexter-mcp[chrome] @ git+file://{repo}@{commit}#subdirectory=src/mcp"])
    run([str(python), "-I", "-c", "import dexter_adapter_chrome, playwright"], cwd=tmp_path)
    sources = json.loads(run([str(python), "-I", "-c", DIRECT_URLS], cwd=tmp_path).stdout)
    assert {name: (source["vcs_info"]["commit_id"], source["subdirectory"]) for name, source in sources.items()} == {
        "dexter-client": (commit, "src/client"),
        "dexter-interfaces": (commit, "src/interfaces"),
        "dexter-adapter-chrome": (commit, "src/adapters/chrome"),
        "dexter-adapter-mac": (commit, "src/adapters/mac"),
        "dexter-setup": (commit, "src/setup"),
    }


INSTALLED_CAPTURE = textwrap.dedent(
    """
    import json
    import dexter_adapter_mac
    from dexter_adapter_mac.desktop import MacDesktop
    from dexter_adapter_mac.frames import ChildCapture

    stream = ChildCapture()
    stream.start(MacDesktop().display_rects()[0])
    first = stream.latest()
    first_pid = stream.child.process.pid
    stream.child.process.kill()
    stream.child.process.wait()
    second = stream.latest()
    second_pid = stream.child.process.pid
    restarts = [note.shown() for note in stream.restarts()]
    stream.stop()
    print(json.dumps({
        "package": dexter_adapter_mac.__file__,
        "shape": first.pixels.shape,
        "nonblank": bool(first.pixels.any()),
        "numbers": [first.number, second.number],
        "pids": [first_pid, second_pid],
        "restarts": restarts,
    }))
    """
)


def screen_recording_is_granted() -> bool:
    probe = "import Quartz; print(Quartz.CGPreflightScreenCaptureAccess())"
    return run([sys.executable, "-c", probe]).stdout.strip() == "True"


@pytest.mark.integration
@pytest.mark.skipif(sys.platform != "darwin", reason="the capture child runs on macOS")
def test_the_installed_capture_child_launches_and_restarts_after_it_is_killed(tmp_path):
    if not screen_recording_is_granted():
        pytest.skip("Screen Recording is not granted to this terminal")
    wheels = tmp_path / "wheels"
    for package in ("dexter-interfaces", "dexter-client", "dexter-adapter-mac"):
        run(["uv", "build", "--wheel", "--package", package, "--out-dir", str(wheels)], cwd=REPO_DIR)
    env_dir = tmp_path / "empty-env"
    run(["uv", "venv", "--python", PYTHON_VERSION, str(env_dir)])
    python = env_dir / "bin" / "python"
    run(
        ["uv", "pip", "install", "--python", str(python), "--find-links", str(wheels)]
        + ["dexter-interfaces", "dexter-client", "dexter-adapter-mac"]
    )
    answer = json.loads(run([str(python), "-I", "-c", INSTALLED_CAPTURE], cwd=tmp_path).stdout)
    assert Path(answer["package"]).is_relative_to(env_dir)
    assert answer["nonblank"]
    assert answer["numbers"][1] > answer["numbers"][0]
    assert answer["pids"][0] != answer["pids"][1]
    assert len(answer["restarts"]) == 1


EXAMPLES = REPO_DIR / "tests" / "mcp" / "clean_install_examples.py"
FAKE_SERVER = REPO_DIR / "tests" / "interfaces" / "protocol_fakes.py"


@pytest.mark.integration
@pytest.mark.skipif(sys.platform != "darwin", reason="the examples run on the Mac adapter")
def test_a_clean_install_of_the_client_and_the_mac_package_runs_both_examples_against_a_fake_server(tmp_path):
    wheels = tmp_path / "wheels"
    for package in ("dexter-interfaces", "dexter-client", "dexter-adapter-mac"):
        run(["uv", "build", "--wheel", "--package", package, "--out-dir", str(wheels)], cwd=REPO_DIR)
    env_dir = tmp_path / "clean-env"
    run(["uv", "venv", "--python", PYTHON_VERSION, str(env_dir)])
    python = env_dir / "bin" / "python"
    run(
        ["uv", "pip", "install", "--python", str(python), "--find-links", str(wheels)]
        + ["dexter-interfaces", "dexter-client", "dexter-adapter-mac"]
    )
    home = tmp_path / "home"
    home.mkdir()
    work = tmp_path / "work"
    work.mkdir()
    done = run(
        [str(python), "-I", str(EXAMPLES), str(FAKE_SERVER)],
        cwd=work,
        env={"HOME": str(home), "PATH": os.environ["PATH"]},
    )
    answer = json.loads(done.stdout.strip().splitlines()[-1])
    if "skipped" in answer:
        pytest.skip(answer["skipped"])
    assert Path(answer["package"]).is_relative_to(env_dir)
    assert answer["gesture"] == "released"
    assert answer["batch"] == "complete"
    assert answer["batch_pointers"] == ["released", "released"]
    assert answer["recorded_input"][1] > answer["recorded_input"][0] > 0


def test_chrome_is_an_optional_plugin_dependency():
    project = tomllib.loads((MCP_DIR / 'pyproject.toml').read_text())['project']
    assert 'dexter-adapter-chrome' not in project['dependencies']
    assert project['optional-dependencies']['chrome'] == ['dexter-adapter-chrome']
