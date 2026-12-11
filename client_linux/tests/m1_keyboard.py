"""M1 keyboard check: focus a point, paste text, read the page back.

    export PYTHONPATH=$PWD/interfaces/src
    python3 tests/m1_keyboard.py --x 884 --y 435 --text "recipes"
        --verify-js /tmp/act.js --cdp-port 9223

The --verify-js expression must return a string; it is evaluated through
tests/cdp_eval.py with the server venv (which has websockets).
"""
from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from dexter_client_linux.input import UinputInput
from dexter_client_linux.keyboard import Keyboard, get_clipboard
from dexter_client_linux.kwin import KwinBridge
from dexter_client_linux.x11 import _open_display, find_window, window_rect


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--title", default="Dexter-1 playground")
    parser.add_argument("--x", type=int, required=True, help="frame x to focus")
    parser.add_argument("--y", type=int, required=True, help="frame y to focus")
    parser.add_argument("--text", required=True)
    parser.add_argument("--paste", default="ctrl+v")
    parser.add_argument("--enter", action="store_true")
    parser.add_argument("--verify-js", help="JS file returning a string")
    parser.add_argument("--cdp-port", default="9223")
    args = parser.parse_args()

    bridge = KwinBridge()
    bridge.load()
    if not bridge.wait_ready(10.0):
        raise SystemExit("the KWin bridge did not come up")
    window = next((w for w in bridge.windows()["windows"]
                   if args.title.lower() in (w.get("title") or "").lower()), None)
    if window is None:
        raise SystemExit(f"no window matching {args.title!r}")
    bridge.activate(window["uuid"])
    time.sleep(0.3)

    display = _open_display()
    rect = window_rect(display, find_window(display, args.title))
    mouse = UinputInput(bridge, *virtual_size(bridge))
    before = get_clipboard()
    mouse.move(rect.x + args.x, rect.y + args.y)
    mouse.click(1)
    time.sleep(0.3)
    keyboard = Keyboard()
    combo = [part.strip() for part in args.paste.replace("+", " ").split() if part.strip()]
    ok = keyboard.type_text(args.text, paste=combo)
    if args.enter:
        time.sleep(0.1)
        keyboard.press_keys(["enter"])
    time.sleep(0.4)
    after = get_clipboard()
    print(f"typed={ok} text={args.text!r} clipboard_restored={before == after}", flush=True)
    keyboard.close()
    mouse.close()
    bridge.close()

    if args.verify_js:
        result = subprocess.run(
            [sys.executable, os.path.join(os.path.dirname(__file__), "cdp_eval.py"), args.verify_js],
            capture_output=True, text=True,
            env=dict(os.environ, CDP_PORT=args.cdp_port))
        print(result.stdout.strip() or result.stderr.strip(), flush=True)
        return 0 if result.returncode == 0 else 1
    return 0 if ok else 1


def virtual_size(bridge) -> tuple[int, int]:
    virtual = bridge.outputs().get("virtual") or {}
    return int(virtual.get("w") or 1920), int(virtual.get("h") or 1080)


if __name__ == "__main__":
    raise SystemExit(main())
