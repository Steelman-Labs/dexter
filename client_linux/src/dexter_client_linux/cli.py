"""Command line front end: `dshcu doctor`, `dshcu setup`, `dshcu mcp`, `dshcu selftest`."""
from __future__ import annotations

import argparse
import os
import shutil
import sys
from pathlib import Path

from . import config, doctor


def _desktop_template(exec_path: str, app_id: str) -> str:
    return "\n".join([
        "[Desktop Entry]",
        "Type=Application",
        "Name=DSH Computer Use",
        "Comment=Portal identity for the dshcu computer-use backend",
        f"Exec={exec_path}",
        "NoDisplay=true",
        "Terminal=false",
        "X-DSH-Computer-Use=true",
        f"X-AppId={app_id}",
        "",
    ])


def install_desktop(app_id: str | None = None) -> Path:
    """Install the launcher the portal attributes captures to.

    The portal needs a .desktop whose Exec exists: GLib silently rejects an entry whose
    binary is missing, and then Registry.Register answers "App info not found".
    """
    cfg = config.load()
    app_id = app_id or cfg.app_id
    client_linux = Path(__file__).resolve().parents[2]
    candidates = [
        shutil.which("dshcu-daemon"),
        shutil.which("dshcu"),
        str(client_linux / "bin" / "dshcu-daemon"),
        sys.argv[0],
    ]
    # GLib accepts an entry only when Exec names an executable file: a python module path
    # (what sys.argv[0] is when the launcher runs as `python -m`) fails later with
    # "App info not found" at portal registration time.
    exec_path = next(
        (str(Path(c).resolve()) for c in candidates
         if c and Path(c).exists() and os.access(c, os.X_OK) and not str(c).endswith(".py")),
        "",
    )
    if not exec_path:
        raise SystemExit("dshcu setup: cannot find the dshcu launcher to point the .desktop at")
    target = Path.home() / ".local/share/applications" / f"{app_id}.desktop"
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(_desktop_template(exec_path, app_id), encoding="utf-8")
    target.chmod(0o755)
    cfg.desktop_file = str(target)
    config.save(cfg)
    return target


def cmd_setup(args: argparse.Namespace) -> int:
    """Detect what this machine can do, write the config and install the launcher."""
    checks = doctor.run()
    failing = [check for check in checks if check.status == doctor.FAIL]
    if failing:
        doctor.report(checks)
        print("\nRefusing to configure until the failing checks are fixed.", file=sys.stderr)
        return 1
    cfg = config.load()
    from .kwin import shared

    outputs = shared().outputs()
    screens = outputs.get("outputs") or []
    scale = max((float(screen.get("scale") or 1.0) for screen in screens), default=1.0)
    from .x11 import X11Stream

    capture = "auto"
    note = "native Wayland windows go through the Screenshot portal"
    if shutil.which("Xwayland") or Path("/tmp/.X11-unix/X0").exists():
        note += "; X11 clients are grabbed directly (XGetImage)"
    cfg.scale = scale
    cfg.capture = os.environ.get("DSHCU_CAPTURE", capture)
    cfg.input = os.environ.get("DSHCU_INPUT", "uinput")
    desktop = install_desktop(cfg.app_id)
    config.save(cfg)
    print(f"app id      {cfg.app_id}")
    print(f"launcher    {desktop}")
    print(f"capture     {cfg.capture} ({note})")
    print(f"input       {cfg.input}")
    print(f"scale       {scale}")
    for screen in screens:
        print(f"monitor     {screen.get('name')} {screen.get('w')}x{screen.get('h')} at {screen.get('x')},{screen.get('y')}")
    print(f"config      {config.config_path()}")
    print()
    print("Next: start the model server, then add this MCP server to your agent:")
    print(f'  {{"mcpServers": {{"dexter": {{"command": "{shutil.which("dshcu-mcp") or "dshcu-mcp"}"}}}}}}')
    return 0


def cmd_selftest(args: argparse.Namespace) -> int:
    from . import selftest

    return selftest.run()


def cmd_mcp(args: argparse.Namespace) -> int:
    from . import mcp_server

    return mcp_server.main()


def main(argv: list[str] | None = None) -> int:
    argv = list(sys.argv[1:] if argv is None else argv)
    parser = argparse.ArgumentParser(prog="dshcu", description="Dexter-1 computer use for KDE Plasma on Wayland")
    parser.add_argument("--version", action="store_true", help="print the version and exit")
    sub = parser.add_subparsers(dest="cmd")
    check = sub.add_parser("doctor", help="check this machine and say what is missing")
    check.add_argument("--verbose", action="store_true", help="also dump the DSHCU/XDG environment")
    sub.add_parser("setup", help="detect the machine, write the config, install the portal launcher")
    sub.add_parser("selftest", help="open a portal session and report timings")
    sub.add_parser("mcp", help="run the MCP server on stdio (what the plugin starts)")
    args = parser.parse_args(argv)
    if args.version:
        print(f"dshcu {config.__version__ if hasattr(config, '__version__') else '0.1.0'}")
        return 0
    if args.cmd == "doctor":
        checks = doctor.run(args.verbose)
        return doctor.report(checks)
    if args.cmd == "setup":
        return cmd_setup(args)
    if args.cmd == "selftest":
        return cmd_selftest(args)
    if args.cmd == "mcp":
        return cmd_mcp(args)
    parser.print_help()
    return 2


if __name__ == "__main__":
    sys.exit(main())
