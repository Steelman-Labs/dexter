"""M1: capture through the portal, measure frames, dump a JPEG."""
from __future__ import annotations

import os
import sys
import time

_SRC = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "src")
_REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, _SRC)
sys.path.insert(0, os.path.join(_REPO, "interfaces", "src"))

from vla_client.screen import encode_jpeg
from vla_protocol import Rect

from dexter_client_linux.capture import CaptureTarget, PortalStream


def main() -> int:
    stream = PortalStream(CaptureTarget(multiple=True), max_fps=30.0)
    display = Rect(x=0, y=0, w=5360, h=1762)
    t0 = time.time()
    stream.start(display)
    stream.slot.wait_for_first(30.0)
    frame = stream.latest()
    print(f"first frame after {time.time() - t0:.2f}s shape {frame.pixels.shape}"
          f" display {frame.display}", flush=True)
    marks = []
    start = time.time()
    last = frame.number
    while time.time() - start < 5.0:
        time.sleep(0.02)
        now = stream.latest()
        if now.number != last:
            marks.append(time.time())
            last = now.number
    stats = stream.stats
    print(f"delivered {len(marks)} frames in 5s -> {len(marks) / 5.0:.1f} fps "
          f"(probe saw {stats['frames']}, copied {stats['copied']})", flush=True)
    stamp = time.time()
    data = encode_jpeg(stream.latest(), stream.latest().display)
    print(f"jpeg {len(data)} bytes in {(time.time() - stamp) * 1000:.0f} ms", flush=True)
    open("/tmp/capture-full.jpg", "wb").write(data)
    stream.stop()
    return 0


if __name__ == "__main__":
    raise SystemExit(main())