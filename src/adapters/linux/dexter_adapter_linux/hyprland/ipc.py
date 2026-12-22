"""Hyprland's request socket, the monitor layout and the external tools."""

import importlib.util
import json
import math
import os
import shutil
import socket
import subprocess
from collections.abc import Mapping
from pathlib import Path

from dexter_adapter_linux.hyprland import config
from vla_protocol import Rect


def run_tool(args: list[str], data: bytes = b"") -> bytes:
    result = subprocess.run(args, input=data, capture_output=True, timeout=config.TOOL_TIMEOUT_S, check=False)
    if result.returncode:
        raise RuntimeError(f"{args[0]} failed: {result.stderr.decode(errors='replace').strip()}")
    return result.stdout


def instance_display(environ: Mapping[str, str] = os.environ) -> str | None:
    """Return the Wayland socket of the Hyprland instance the signature names, from its lock file."""
    path = Path(environ["XDG_RUNTIME_DIR"]) / "hypr" / environ["HYPRLAND_INSTANCE_SIGNATURE"] / "hyprland.lock"
    try:
        lines = path.read_text().splitlines()
    except OSError:
        return None
    return lines[1].strip() if len(lines) > 1 else None


def session_problem(environ: Mapping[str, str] = os.environ) -> str | None:
    if not all(environ.get(name) for name in config.SESSION_VARIABLES):
        return "Start Dexter inside your Hyprland session: " + ", ".join(config.SESSION_VARIABLES) + " must be set."
    display = instance_display(environ)
    if display != environ["WAYLAND_DISPLAY"]:
        # A nested compositor inherits the signature: the cursor and the input would be on different desktops.
        return (
            f"HYPRLAND_INSTANCE_SIGNATURE names a Hyprland on {display or 'no live display'}, "
            f"but WAYLAND_DISPLAY is {environ['WAYLAND_DISPLAY']}. Start Dexter from that Hyprland session."
        )
    missing = [tool for tool in config.TOOLS if not shutil.which(tool)]
    if missing:
        return f"Install {' and '.join(missing)}, for example with sudo dnf install {' '.join(missing)}."
    if importlib.util.find_spec("pywayland") is None:
        return (
            "Install pywayland, for example with the hyprland extra of dexter-adapter-linux. "
            "Where it has no wheel it builds from source, with the Wayland development headers."
        )
    return None


def socket_path() -> Path:
    return Path(os.environ["XDG_RUNTIME_DIR"]) / "hypr" / os.environ["HYPRLAND_INSTANCE_SIGNATURE"] / ".socket.sock"


def query(command: str):
    # The socket answers faster than hyprctl, and the mouse watch polls it.
    with socket.socket(socket.AF_UNIX) as client:
        client.settimeout(config.TOOL_TIMEOUT_S)
        client.connect(str(socket_path()))
        client.sendall(f"j/{command}".encode())
        with client.makefile("rb") as response:
            # Window titles are the apps' own bytes, and Hyprland passes on those that are not UTF-8.
            return json.loads(response.read().decode(errors="replace"))


def scale_checks_disabled() -> bool:
    """Whether debug:disable_scale_checks lets Hyprland take any scale and round the logical size."""
    try:
        reply = query("getoption debug:disable_scale_checks")
    except (OSError, ValueError):
        # An unknown option answers in plain text: this Hyprland checks its scales.
        return False
    if not isinstance(reply, dict):
        return False
    # Hyprland 0.57 answers with "bool", earlier versions with "int".
    return bool(reply.get("bool", reply.get("int", False)))


def logical_size(width: int, height: int, scale: float, *, checked: bool = True) -> tuple[int, int]:
    """Return the logical size of a monitor whose scale Hyprland reports rounded to two decimals.

    Hyprland's scales are steps of 1/120, the fractional-scale protocol's unit, chosen to
    divide the mode into a whole logical size. So 1.33 stands for 160/120: 2560x1440 is
    1920x1080 and 2560x1600 is 1920x1200. Among the steps the rounding allows, the one that
    divides both sides most exactly wins, then the one nearest the reported scale.
    Unchecked, as debug:disable_scale_checks allows, any scale goes and Hyprland rounds the size.
    """
    if not checked or ((width / scale).is_integer() and (height / scale).is_integer()):
        return round(width / scale), round(height / scale)
    steps = config.SCALE_STEPS
    low = math.ceil((scale - config.SCALE_ROUNDING) * steps - 1e-9)
    high = math.floor((scale + config.SCALE_ROUNDING) * steps + 1e-9)

    def leftover(step: int) -> tuple[float, float]:
        sides = (width * steps / step, height * steps / step)
        return max(abs(side - round(side)) for side in sides), abs(step / steps - scale)

    best = min(range(max(low, 1), max(high, low, 1) + 1), key=leftover)
    return round(width * steps / best), round(height * steps / best)


def monitor_rect(monitor: dict, *, checked: bool = True) -> Rect:
    width, height = monitor["width"], monitor["height"]
    if monitor["transform"] % 2:
        width, height = height, width
    return Rect(monitor["x"], monitor["y"], *logical_size(width, height, monitor["scale"], checked=checked))


def monitor_rects() -> tuple[Rect, ...]:
    checked = not scale_checks_disabled()
    return tuple(
        monitor_rect(monitor, checked=checked)
        for monitor in query("monitors")
        if not monitor["disabled"] and monitor.get("mirrorOf") in ("none", "", None)
    )


def layout(rects: tuple[Rect, ...]) -> Rect:
    if not rects:
        raise RuntimeError("Hyprland has no active monitor")
    x, y = min(r.x for r in rects), min(r.y for r in rects)
    return Rect(x, y, max(r.x + r.w for r in rects) - x, max(r.y + r.h for r in rects) - y)
