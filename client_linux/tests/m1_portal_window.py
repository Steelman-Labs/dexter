"""M1: capture a Wayland-native window through the portal stream, cropped to its frame."""
from __future__ import annotations

import argparse, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import numpy as np
from PIL import Image
from vla_protocol import Rect

from dexter_client_linux.capture import CaptureTarget, PortalStream
from dexter_client_linux.kwin import KwinBridge


def frame_rect(bridge, title):
    for window in bridge.windows().get("windows", []):
        if title.lower() in (window.get("title") or "").lower():
            return Rect(x=window["x"], y=window["y"], w=window["w"], h=window["h"])
    raise SystemExit(f"no window titled {title!r}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--title", default="Konsole")
    parser.add_argument("--shot", default="/tmp/portal-window.png")
    parser.add_argument("--seconds", type=float, default=1.5)
    args = parser.parse_args()

    bridge = KwinBridge()
    bridge.load()
    bridge.wait_ready(10.0)
    rect = frame_rect(bridge, args.title)
    print("frame", rect, flush=True)
    stream = PortalStream(CaptureTarget(multiple=False), max_fps=15, crop=rect)
    started = time.time()
    stream.start(rect)
    stream.slot.wait_for_first(30.0)
    print("first frame in", round(time.time() - started, 2), "s display",
          stream.slot.display, flush=True)
    time.sleep(args.seconds)
    frame = stream.latest()
    print("frame", frame.pixels.shape, "at", round(frame.captured_at, 3),
          "stats", stream.stats, flush=True)
    Image.fromarray(frame.pixels[:, :, :3][:, :, ::-1], "RGB").save(args.shot)
    stream.stop()
    bridge.close()
    print("saved", args.shot, flush=True)


if __name__ == "__main__":
    main()