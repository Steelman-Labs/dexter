import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).parents[2]


def test_the_launcher_overrides_keep_the_extras_the_mcp_asks_for():
    # uv drops the extras of a requirement when its override names none, and Hyprland then has no pywayland.
    project = tomllib.loads((ROOT / "src/mcp/pyproject.toml").read_text())["project"]
    asked = {match[0] for line in project["dependencies"] if (match := re.match(r"dexter-[a-z-]+\[[^]]+\]", line))}
    launcher = (ROOT / "plugins/dexter/bin/run-dexter-mcp.sh").read_text()
    overridden = set(re.findall(r'add_override "?(dexter-[a-z-]+(?:\[[^]]+\])?)', launcher))
    assert asked == {"dexter-adapter-linux[hyprland]"}
    assert asked <= overridden
