"""M0 gate, step 2: measure PipeWire capture rate and frame timing.

Uses a pad probe instead of GstApp: the appsink typelib is not installed here, but a probe
sees every buffer that crosses the pad.
"""
from __future__ import annotations

import os
import sys
import time

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))

import gi

gi.require_version("Gst", "1.0")
from gi.repository import Gst

from dexter_client_linux.portal import Portal, SOURCE_MONITOR
from dexter_client_linux.store import Store

APP_ID = "io.dsh.ComputerUse"
TOKEN_KEY = "capture:monitor:multiple"


def main() -> int:
    Gst.init(None)
    store = Store()
    portal = Portal()
    portal.register_identity(APP_ID)

    token = store.get(TOKEN_KEY)
    t0 = time.time()
    cap = portal.open_screencast(SOURCE_MONITOR, multiple=True, cursor_mode=2,
                                 restore_token=token)
    opened = time.time() - t0
    if cap.restore_token:
        store.set(TOKEN_KEY, cap.restore_token)
    st = cap.streams[0]
    print(f"session opened in {opened:.2f}s (token reuse: {bool(token)})", flush=True)
    print("stream", st.node_id, st.size, "fd", cap.pw_fd, flush=True)

    pipeline = (
        f"pipewiresrc fd={cap.pw_fd} path={st.node_id} always-copy=false ! "
        "video/x-raw,format=BGRx ! fakesink name=sink sync=false"
    )
    gst = Gst.parse_launch(pipeline)
    sink = gst.get_by_name("sink")
    pad = sink.get_static_pad("sink")

    count = 0
    pts: list[int] = []
    sizes: dict[int, int] = {}

    def on_buffer(_pad, info):
        nonlocal count
        buf = info.get_buffer()
        count += 1
        pts.append(buf.pts or 0)
        sizes[buf.get_size()] = sizes.get(buf.get_size(), 0) + 1
        return Gst.PadProbeReturn.OK

    pad.add_probe(Gst.PadProbeType.BUFFER, on_buffer)
    gst.set_state(Gst.State.PLAYING)
    time.sleep(10.0)
    gst.set_state(Gst.State.NULL)

    print(f"frames={count} in 10s -> {count / 10.0:.1f} fps", flush=True)
    print("buffer sizes:", sizes, flush=True)
    if len(pts) > 3:
        deltas = sorted((b - a) / 1e6 for a, b in zip(pts, pts[1:]) if b > a)
        print(f"pts delta: p50 {deltas[len(deltas) // 2]:.1f} ms, "
              f"p95 {deltas[int(len(deltas) * 0.95)]:.1f} ms, max {deltas[-1]:.1f} ms", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
