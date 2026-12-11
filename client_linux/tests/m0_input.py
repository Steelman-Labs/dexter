"""M0 gate: synthetic input through xdg-desktop-portal RemoteDesktop + libei.

Usage: python3 linux/tests/m0_input.py [--persist] [--move x,y] [--click]
"""
from __future__ import annotations

import argparse
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dexter_client_linux import eis, portal, store  # noqa: E402

STATE_KEY = "remote_desktop"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--app-id", default="io.dsh.ComputerUse")
    ap.add_argument("--move", default="")
    ap.add_argument("--click", action="store_true")
    ap.add_argument("--fresh", action="store_true", help="ignore the stored restore token")
    args = ap.parse_args()

    st = store.Store()
    saved = st.get(STATE_KEY, {})
    token = None if args.fresh else saved.get("restore_token")

    p = portal.Portal()
    p.register_identity(args.app_id)
    print("identity ok:", args.app_id, flush=True)
    t0 = time.monotonic()
    session = p.open_remote_desktop(portal.DEVICE_KEYBOARD | portal.DEVICE_POINTER,
                                    clipboard=False, persist=True,
                                    restore_token=token, timeout_s=180.0)
    print(f"remote desktop session {session} in {time.monotonic() - t0:.1f}s", flush=True)
    fd = p.connect_to_eis(session)
    print("eis fd:", fd, flush=True)

    inp = eis.EisInput(fd)
    ready = inp.wait_ready(15.0)
    print("ready:", ready, "alive:", inp.alive, flush=True)
    for dev in inp.devices:
        print("  device:", dev, flush=True)
    if not ready:
        print("no absolute pointer device from the portal", flush=True)
        return 1

    if args.move:
        x, y = (float(v) for v in args.move.split(","))
        inp.move(x, y)
        time.sleep(0.3)
        print(f"moved to {x},{y}", flush=True)
    if args.click:
        inp.click(1, 1)
        time.sleep(0.2)
        print("clicked", flush=True)
    time.sleep(0.5)
    inp.release_all()
    time.sleep(0.2)
    inp.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())