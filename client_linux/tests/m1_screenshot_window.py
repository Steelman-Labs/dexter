"""M1: capture a Wayland-native window with the Screenshot portal (no consent)."""
from __future__ import annotations

import argparse, sys, time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from PIL import Image
from vla_protocol import Rect

from dexter_client_linux.capture import ScreenshotStream
from dexter_client_linux.kwin import KwinBridge


def frame_rect(bridge, title):
    for window in bridge.windows().get("windows", []):
        if title.lower() in (window.get("title") or "").lower():
            return Rect(x=int(window["x"]), y=int(window["y"]),
                        w=int(window["w"]), h=int(window["h"]))
    raise SystemExit(f"no window titled {title!r}")


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--title", default="Konsole")
    parser.add_argument("--shot", default="/tmp/shot-window.png")
    parser.add_argument("--seconds", type=float, default=3.0)
    args = parser.parse_args()

    bridge = KwinBridge()
    bridge.load()
    bridge.wait_ready(10.0)
    rect = frame_rect(bridge, args.title)
    print("frame", rect, flush=True)
    stream = ScreenshotStream(rect, interval_s=0.8,
                              cursor=lambda: (lambda c: (c["x"], c["y"]))(
                                  bridge.call("list")["cursor"]))
    started = time.time()
    stream.start(rect)
    stream.slot.wait_for_first(30.0)
    print("first frame in", round(time.time() - started, 2), "s",
          stream.slot.display, flush=True)
    time.sleep(args.seconds)
    frame = stream.latest()
    print("shape", frame.pixels.shape, "stats", stream.stats, flush=True)
    Image.fromarray(frame.pixels[:, :, :3][:, :, ::-1], "RGB").save(args.shot)
    stream.stop()
    bridge.close()
    print("saved", args.shot, flush=True)


if __name__ == "__main__":
    main()