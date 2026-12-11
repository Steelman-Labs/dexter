"""M1: Dexter-1 on the real desktop through the dshcu stack."""
from __future__ import annotations

import argparse
import faulthandler
import os
import sys
import time

_debug_after = os.environ.get("DSHCU_STACK_AFTER")
if _debug_after:
    faulthandler.dump_traceback_later(float(_debug_after), exit=True)

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))

from vla_client.session import EndRule
from vla_protocol import Rect

from dexter_client_linux.dexter import Stack


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--instruction", required=True)
    parser.add_argument("--seconds", type=float, default=30.0)
    parser.add_argument("--end", choices=["release", "status"], default="status")
    parser.add_argument("--shot", default=None)
    parser.add_argument("--x", type=int, default=200)
    parser.add_argument("--y", type=int, default=700)
    parser.add_argument("--w", type=int, default=1512)
    parser.add_argument("--h", type=int, default=1038)
    parser.add_argument("--title", default="Dexter-1 playground")
    args = parser.parse_args()

    stack = Stack()
    try:
        started = time.time()
        stack.open(window_title=args.title,
                   window_rect=Rect(args.x, args.y, args.w, args.h))
        print("ready in %.2fs %s" % (time.time() - started,
                                     {k: round(v, 2) for k, v in stack.timings.items()}),
              flush=True)
        print("display", stack.display, flush=True)
        began = time.time()
        end = stack.play(args.instruction, args.seconds, EndRule(args.end))
        print(f"END {end} in {time.time() - began:.2f}s", flush=True)
        if args.shot:
            stack.snapshot(args.shot)
    finally:
        stack.close()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())