"""Environment checks for dshcu: what this machine has, what it needs, how to fix it."""
from __future__ import annotations

import os
import shutil
import socket
import subprocess
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlparse

from . import config

OK, WARN, FAIL = "ok", "warn", "fail"


@dataclass
class Check:
    ident: str
    status: str
    title: str
    detail: str = ""
    fix: str = ""


def _run(args: list[str], timeout: float = 5.0) -> tuple[int, str]:
    try:
        done = subprocess.run(args, capture_output=True, text=True, timeout=timeout)
        return done.returncode, (done.stdout or done.stderr).strip()
    except FileNotFoundError:
        return 127, f"{args[0]}: not found"
    except subprocess.TimeoutExpired:
        return 124, f"{args[0]}: timed out"


def _uid() -> int:
    return os.getuid()


def _runtime() -> str:
    return os.environ.get("XDG_RUNTIME_DIR") or f"/run/user/{_uid()}"


def wayland_display() -> str:
    """The Wayland display name, even when the session did not export it."""
    env = os.environ.get("WAYLAND_DISPLAY")
    if env:
        return env
    runtime = Path(_runtime())
    for candidate in sorted(runtime.glob("wayland-*")):
        if candidate.suffix.isdigit() or candidate.name == "wayland-0":
            return candidate.name
    return ""


def check_session() -> Check:
    display = wayland_display()
    session_type = os.environ.get("XDG_SESSION_TYPE", "")
    kde = "KDE_FULL_SESSION" in os.environ or shutil.which("plasmashell") is not None
    how = f"WAYLAND_DISPLAY={display or '?'} XDG_SESSION_TYPE={session_type or '?'} kde={kde}"
    if display and kde:
        return Check("session", OK, "KDE Plasma on Wayland", how)
    if display:
        return Check("session", WARN, "Wayland without KDE", how, "only KWin is implemented; GNOME needs a different window backend")
    return Check("session", FAIL, "No Wayland session", how, "dshcu drives a KDE Plasma Wayland session; start it from inside that session")


def check_kwin() -> Check:
    code, out = _run(["gdbus", "call", "--session", "--dest", "org.kde.KWin",
                      "--object-path", "/KWin", "--method", "org.freedesktop.DBus.Peer.Ping"])
    if code != 0:
        return Check("kwin", FAIL, "KWin D-Bus", out[:200], "is org.kde.KWin running on this display?")
    code, out = _run(["gdbus", "call", "--session", "--dest", "org.kde.KWin",
                      "--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.loadScript", "/dev/null"])
    if code != 0:
        return Check("kwin", FAIL, "KWin scripting", out[:200], "KWin script loading is disabled in this build")
    _run(["gdbus", "call", "--session", "--dest", "org.kde.KWin",
          "--object-path", "/Scripting", "--method", "org.kde.kwin.Scripting.unloadScript", "/dev/null"])
    return Check("kwin", OK, "KWin D-Bus and scripting")


def check_input() -> Check:
    device = Path("/dev/uinput")
    if not device.exists():
        return Check("input", FAIL, "uinput device", "/dev/uinput missing", "modprobe uinput; add 'uinput' to /etc/modules-load.d/")
    if not os.access(device, os.W_OK):
        group = os.popen("stat -c %G /dev/uinput").read().strip()
        return Check("input", FAIL, "uinput access", f"/dev/uinput is not writable (group {group})",
                     f"sudo usermod -aG {group} $USER, then log in again")
    return Check("input", OK, "uinput pointer and keyboard")


def check_clipboard() -> Check:
    missing = [tool for tool in ("wl-copy", "wl-paste") if shutil.which(tool) is None]
    if missing:
        return Check("clipboard", WARN, "wl-clipboard", "missing: " + ", ".join(missing),
                     "sudo apt install wl-clipboard (typing falls back to keystrokes only)")
    return Check("clipboard", OK, "wl-clipboard")


def check_python_deps() -> list[Check]:
    checks: list[Check] = []
    missing = []
    for module in ("numpy", "PIL", "Xlib", "mcp"):
        try:
            __import__(module)
        except Exception:
            missing.append(module)
    checks.append(Check("python-deps", FAIL if missing else OK, "python packages",
                        "missing: " + ", ".join(missing) if missing else "numpy, Pillow, python-xlib, mcp",
                        "uv sync (or pip install numpy Pillow python-xlib mcp)" if missing else ""))
    try:
        import gi

        gi.require_version("Gio", "2.0")
        gi.require_version("Gst", "1.0")
        from gi.repository import Gio, Gst  # noqa: F401

        gst_app = True
        try:
            gi.require_version("GstApp", "1.0")
            from gi.repository import GstApp  # noqa: F401
        except Exception:
            gst_app = False
        checks.append(Check("pygobject", OK if gst_app else WARN, "PyGObject + GStreamer",
                            "Gio, Gst and GstApp available" if gst_app else "GstApp typelib missing (ScreenCast capture disabled)",
                            "" if gst_app else "sudo apt install gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire"))
    except Exception as exc:
        checks.append(Check("pygobject", FAIL, "PyGObject + GStreamer", str(exc)[:150],
                            "sudo apt install python3-gi gir1.2-glib-2.0 gir1.2-gst-plugins-base-1.0 gstreamer1.0-pipewire"))
    return checks


def check_portal() -> Check:
    code, out = _run(["gdbus", "call", "--session", "--dest", "org.freedesktop.portal.Desktop",
                      "--object-path", "/org/freedesktop/portal/desktop",
                      "--method", "org.freedesktop.DBus.Properties.Get",
                      "org.freedesktop.portal.ScreenCast", "version"])
    if code != 0:
        return Check("portal", WARN, "xdg-desktop-portal", out[:150],
                     "ScreenCast unavailable: native Wayland capture falls back to the Screenshot portal")
    version = out.strip().strip("()").replace("uint32 ", "").strip()
    return Check("portal", OK, "xdg-desktop-portal ScreenCast", f"version {version}")


def check_app_id() -> Check:
    cfg = config.load()
    desktop = Path.home() / ".local/share/applications" / f"{cfg.app_id}.desktop"
    if not desktop.exists():
        return Check("app-id", WARN, "portal app id", f"{desktop} not installed",
                     "dshcu setup (registers the app id and installs the launcher)")
    exec_line = ""
    for line in desktop.read_text(encoding="utf-8", errors="replace").splitlines():
        if line.startswith("Exec="):
            exec_line = line.split("=", 1)[1].strip()
    if exec_line and not Path(exec_line.split()[0]).exists():
        return Check("app-id", WARN, "portal app id", f"Exec target does not exist: {exec_line}",
                     "dshcu setup rewrites the launcher for this checkout")
    return Check("app-id", OK, "portal app id", f"{cfg.app_id} -> {exec_line}")


def check_model() -> Check:
    cfg = config.load()
    parsed = urlparse(cfg.model_url)
    host = parsed.hostname or "127.0.0.1"
    port = parsed.port or 8765
    try:
        with socket.create_connection((host, port), timeout=1.5):
            return Check("model", OK, "Dexter-1 server", f"{host}:{port} reachable")
    except OSError as exc:
        return Check("model", WARN, "Dexter-1 server", f"{host}:{port} - {exc}",
                     "cd server && uv run dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0")


def check_outputs() -> Check:
    try:
        from .kwin import shared

        outputs = shared().outputs()
    except Exception as exc:
        return Check("outputs", WARN, "monitors", str(exc)[:150], "window geometry comes from KWin; check the session")
    parts = [f"{out.get('name')} {out.get('w')}x{out.get('h')} at {out.get('x')},{out.get('y')} scale {out.get('scale')}"
             for out in outputs.get("outputs", [])]
    return Check("outputs", OK, "monitors", "; ".join(parts) or "no outputs")


def check_xwayland() -> Check:
    if shutil.which("Xwayland") is None and not Path("/tmp/.X11-unix/X0").exists():
        return Check("xwayland", WARN, "Xwayland", "not running",
                     "X11 clients cannot be captured; native Wayland windows still work")
    display = os.environ.get("DISPLAY") or ":0"
    auth = ""
    for candidate in sorted(Path(_runtime()).glob("xauth_*")):
        auth = str(candidate)
        break
    return Check("xwayland", OK, "Xwayland", f"DISPLAY={display} XAUTHORITY={auth or 'not found (X11 capture may fail)'}")


def run(verbose: bool = False) -> list[Check]:
    checks = [check_session(), check_kwin(), check_input(), check_clipboard(), *check_python_deps(),
              check_portal(), check_app_id(), check_model(), check_outputs(), check_xwayland()]
    if verbose:
        checks.append(Check("env", OK, "environment", " ".join(f"{k}={v}" for k, v in sorted(os.environ.items())
                                                               if k.startswith(("DSHCU", "XDG", "WAYLAND", "DISPLAY")))))
    return checks


def report(checks: list[Check]) -> int:
    width = max(len(check.ident) for check in checks)
    for check in checks:
        print(f"{check.status:4} {check.ident:<{width}}  {check.title}")
        if check.detail:
            print(f"     {'':<{width}}  {check.detail}")
        if check.fix and check.status != OK:
            print(f"     {'':<{width}}  fix: {check.fix}")
    failed = [check for check in checks if check.status == FAIL]
    print()
    print(f"{len(checks) - len(failed)} checks, {len(failed)} failing")
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    verbose = bool(argv and "--verbose" in argv)
    return report(run(verbose))


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
