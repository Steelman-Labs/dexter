"""Hyprland's request socket, the monitor layout and the external tools."""

import importlib.util
import json
import os
import shutil
import socket
import subprocess
import time
from collections.abc import Mapping
from pathlib import Path
from threading import Event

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
        return "Install pywayland, which builds from source with the Wayland development headers where it has no wheel."
    return None


def type_chunk(chunk: str, stopped: Event) -> bool:
    """Type one chunk with wtype. Return False when stopped, after ending wtype."""
    process = subprocess.Popen(
        [*config.WTYPE, "-"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE
    )
    deadline = time.monotonic() + config.TOOL_TIMEOUT_S + len(chunk) * config.TYPE_S_PER_CHAR
    try:
        assert process.stdin is not None
        process.stdin.write(chunk.encode())
        process.stdin.close()
        while process.poll() is None:
            if stopped.is_set():
                return False
            if time.monotonic() > deadline:
                raise RuntimeError("wtype did not finish in time")
            stopped.wait(config.TYPE_POLL_S)
    finally:
        if process.poll() is None:
            process.kill()
            process.wait()
    if process.returncode:
        assert process.stderr is not None
        raise RuntimeError(f"wtype failed: {process.stderr.read().decode(errors='replace').strip()}")
    return True


def type_text(text: str, stopped: Event) -> None:
    """Type text in chunks and stop between and within them when the action is stopped."""
    size = config.TYPE_CHUNK_CHARS
    for start in range(0, len(text), size):
        if stopped.is_set():
            return
        try:
            if not type_chunk(text[start : start + size], stopped):
                return
        except (OSError, RuntimeError) as error:
            raise RuntimeError(
                f"{error}. Characters {start} to {min(start + size, len(text))} may be typed in part, "
                "so check the field before typing again"
            ) from error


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
