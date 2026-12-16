"""Hyprland's request socket, the monitor layout and the external tools."""

import json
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


def session_problem(environ: Mapping[str, str] = os.environ) -> str | None:
    if not all(environ.get(name) for name in config.SESSION_VARIABLES):
        return "Start Dexter inside your Hyprland session: " + ", ".join(config.SESSION_VARIABLES) + " must be set."
    missing = [tool for tool in config.TOOLS if not shutil.which(tool)]
    if missing:
        return f"Install {' and '.join(missing)}, for example with sudo dnf install {' '.join(missing)}."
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
            return json.load(response)


def monitor_rect(monitor: dict) -> Rect:
    width, height = monitor["width"], monitor["height"]
    if monitor["transform"] % 2:
        width, height = height, width
    scale = monitor["scale"]
    return Rect(monitor["x"], monitor["y"], round(width / scale), round(height / scale))


def monitor_rects() -> tuple[Rect, ...]:
    return tuple(
        monitor_rect(monitor)
        for monitor in query("monitors")
        if not monitor["disabled"] and monitor.get("mirrorOf") in ("none", "", None)
    )


def layout(rects: tuple[Rect, ...]) -> Rect:
    if not rects:
        raise RuntimeError("Hyprland has no active monitor")
    x, y = min(r.x for r in rects), min(r.y for r in rects)
    return Rect(x, y, max(r.x + r.w for r in rects) - x, max(r.y + r.h for r in rects) - y)
