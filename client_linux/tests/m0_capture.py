"""M0 gate, step 1: app identity + ScreenCast capture through GStreamer."""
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

APP_ID = "io.dsh.ComputerUse"


def main() -> int:
    Gst.init(None)
    portal = Portal()
    print("screencast version:", portal.version("org.freedesktop.portal.ScreenCast"))
    portal.register_identity(APP_ID)
    print("app id:", portal.app_id)

    t0 = time.time()
    cap = portal.open_screencast(SOURCE_MONITOR, multiple=True, cursor_mode=2)
    print(f"session+start: {time.time() - t0:.2f}s")
    print("restore token:", cap.restore_token)
    print("pw fd:", cap.pw_fd)
    for s in cap.streams:
        print("stream:", s.node_id, s.size, s.source_type, s.mapping_id, s.position, s.properties)

    stream = cap.streams[0]
    pipeline = (
        f"pipewiresrc fd={cap.pw_fd} path={stream.node_id} always-copy=false ! "
        "video/x-raw,format=BGRx ! "
        "appsink name=sink max-buffers=4 drop=true sync=false"
    )
    print("pipeline:", pipeline)
    gst = Gst.parse_launch(pipeline)
    sink = gst.get_by_name("sink")
    gst.set_state(Gst.State.PLAYING)

    count, first, last = 0, None, None
    stamps: list[float] = []
    t_end = time.time() + 5.0
    while time.time() < t_end:
        sample = sink.try_pull_sample(200 * Gst.MSECOND)
        if sample is not None:
            buf = sample.get_buffer()
            if first is None:
                first = buf.pts
            last = buf.pts
            count += 1
            stamps.append(time.time())
    gst.set_state(Gst.State.NULL)

    print(f"frames: {count} in 5s -> {count / 5.0:.1f} fps")
    if count > 1 and first is not None and last is not None:
        span = (last - first) / Gst.SECOND
        print(f"pts span {span:.2f}s -> {count / span if span else 0:.1f} fps avg")
    if count:
        s0 = sink.get_static_pad("sink").get_current_caps()
        print("caps:", s0.to_string() if s0 else None)
    return 0 if count else 1


if __name__ == "__main__":
    raise SystemExit(main())
