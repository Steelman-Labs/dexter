"""Probe which ScreenCast option sets actually answer on this KDE build."""
from __future__ import annotations

import os
import sys
import time
import traceback

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))

from dexter_client_linux.portal import Portal, PortalError, SOURCE_MONITOR, SOURCE_WINDOW, CURSOR_EMBEDDED, CURSOR_METADATA, CURSOR_HIDDEN

APP_ID = "io.dsh.ComputerUse"

CONFIGS = [
    ("monitor multiple=false embedded persist", dict(sources=SOURCE_MONITOR, multiple=False, cursor_mode=CURSOR_EMBEDDED, persist=True)),
    ("monitor multiple=true embedded persist", dict(sources=SOURCE_MONITOR, multiple=True, cursor_mode=CURSOR_EMBEDDED, persist=True)),
    ("monitor multiple=false metadata nopersist", dict(sources=SOURCE_MONITOR, multiple=False, cursor_mode=CURSOR_METADATA, persist=False)),
    ("window multiple=false embedded persist", dict(sources=SOURCE_WINDOW, multiple=False, cursor_mode=CURSOR_EMBEDDED, persist=True)),
]


def main() -> int:
    portal = Portal()
    portal.register_identity(APP_ID)
    for name, kw in CONFIGS:
        print(f"=== {name}", flush=True)
        t0 = time.time()
        try:
            cap = portal.open_screencast(timeout_s=15.0, **kw)
            print(f"  ok in {time.time() - t0:.2f}s restore={cap.restore_token} fd={cap.pw_fd}", flush=True)
            for s in cap.streams:
                print("  stream", s.node_id, s.size, s.source_type, s.mapping_id, s.position, flush=True)
        except PortalError as exc:
            print(f"  FAIL in {time.time() - t0:.2f}s: {exc}", flush=True)
        except Exception:
            print(f"  ERROR in {time.time() - t0:.2f}s", flush=True)
            traceback.print_exc()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
