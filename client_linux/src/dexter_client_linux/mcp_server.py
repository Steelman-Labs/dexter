"""dshcu-mcp: a stdio MCP server that drives a KDE Plasma (Wayland) desktop.

Newline-delimited JSON-RPC 2.0 on stdin/stdout, the same shape the DSH linux
MCP server uses.  Everything heavy lives in the dshcu package:

    capture   X11 window grab (XGetImage, no consent) or portal ScreenCast
    input     /dev/uinput absolute pointer, closed loop on the KWin cursor
    windows   a persistent KWin script behind org.dshcu.Bridge
    dexter    VLA pointer actions against a running dexter-server

The tools are deliberately close to the macOS Dexter MCP surface (act, setup,
plus raw pointer and window calls) so a harness can drive either platform.
"""

from __future__ import annotations

import base64
import json
import os
import sys
import threading
import time
import traceback

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

LOG_PATH = os.environ.get("DSHCU_MCP_LOG", "/tmp/dshcu-mcp.log")


def log(message: str) -> None:
    try:
        with open(LOG_PATH, "a", encoding="utf-8") as handle:
            handle.write(f"{time.strftime('%H:%M:%S')} {message}\n")
    except OSError:
        pass


# -- stack helpers -------------------------------------------------------

class Service:
    """Lazily created, long-lived pieces of the stack."""

    def __init__(self) -> None:
        self._lock = threading.RLock()  # mouse() calls kwin() under the same lock
        self.bridge = None
        self.pointer = None
        self.keys = None
        self.act_host = None
        self.act_window: str | None = None

    def host(self):
        """The act host: one per process, because it owns the session and its player."""
        from dexter_client_linux.act import LinuxHost

        with self._lock:
            if self.act_host is None:
                self.act_host = LinuxHost(
                    lambda: self.dexter(), lambda: self.mouse(), lambda: self.keyboard(),
                    lambda: self.act_window or _active_window_title(self.kwin()),
                    lambda: self.kwin())
            return self.act_host

    def kwin(self):
        from dexter_client_linux.kwin import KwinBridge

        with self._lock:
            if self.bridge is None:
                bridge = KwinBridge()
                bridge.load()
                if not bridge.wait_ready(10.0):
                    raise RuntimeError("the KWin bridge did not come up")
                self.bridge = bridge
            return self.bridge

    def mouse(self):
        from dexter_client_linux.input import UinputInput

        with self._lock:
            if self.pointer is None:
                bridge = self.kwin()
                virtual = bridge.outputs().get("virtual") or {}
                width = int(virtual.get("w") or 1920)
                height = int(virtual.get("h") or 1080)
                self.pointer = UinputInput(bridge, width, height)
            return self.pointer

    def keyboard(self):
        from dexter_client_linux.keyboard import Keyboard

        with self._lock:
            if self.keys is None:
                self.keys = Keyboard()
            return self.keys

    def dexter(self):
        from dexter_client_linux.dexter import Stack

        # A fresh Stack per opened session: LinuxHost closes it when the session ends.
        return Stack(bridge=self.kwin(), input_device=self.mouse(), keyboard=self.keyboard())

    def close(self) -> None:
        with self._lock:
            if self.act_host is not None:
                try:
                    self.act_host.close()
                except Exception:
                    log("act close failed\n" + traceback.format_exc())
            for piece in (self.keys, self.pointer, self.bridge):
                if piece is not None:
                    try:
                        piece.close()
                    except Exception:
                        log("close failed\n" + traceback.format_exc())
            self.act_host = self.keys = self.pointer = self.bridge = None


SERVICE = Service()


def _describe(window: dict) -> str:
    return "stack %s %r [%s] %dx%d at %d,%d" % (
        window.get("stack"), window.get("title"), window.get("cls"),
        window.get("w", 0), window.get("h", 0), window.get("x", 0), window.get("y", 0))


def _find_window(bridge, target: str) -> dict:
    """Resolve a window selector.

    Accepts, in order of precision:
        {uuid}          exact window id from the windows/observe listing
        class:konsole   substring match on the window class (X11 'konsole' vs
                        Wayland 'org.kde.konsole' can differ, so both work)
        title words     case-insensitive substring of the title, topmost first
    """
    windows = [w for w in bridge.windows().get("windows", []) if w.get("normal")]
    target = (target or "").strip()
    if target.startswith("{"):
        for window in windows:
            if window.get("uuid") == target:
                return window
        raise ValueError(f"no window with id {target}")
    if target.lower().startswith("class:"):
        wanted = target.split(":", 1)[1].strip().lower()
        matches = [w for w in windows if wanted in (w.get("cls") or "").lower()]
        if matches:
            return sorted(matches, key=lambda w: w.get("stack", 0))[-1]
        raise ValueError("no window whose class contains %r; open windows: %s"
                         % (wanted, "; ".join(_describe(w) for w in windows)))
    wanted = target.lower()
    matches = [w for w in windows if wanted in (w.get("title") or "").lower()]
    if matches:
        return sorted(matches, key=lambda w: w.get("stack", 0))[-1]
    raise ValueError("no window whose title contains %r; open windows: %s"
                     % (target, "; ".join(_describe(w) for w in windows)))


def _screenshot(target: str = "desktop", max_width: int = 0,
                images: list | None = None) -> dict:
    """One still of a window (title substring) or the whole desktop.

    Windows come from XGetImage when the client runs on Xwayland and from the
    Screenshot portal otherwise, so this works for native Wayland windows too.
    """
    from dexter_client_linux.shots import canonical_rect, grab, rect_of, save_png

    bridge = SERVICE.kwin()
    rect = None
    if target and target not in ("desktop", "screen", ""):
        found = _raise_window(bridge, target)
        rect = canonical_rect(bridge, found)
    still = grab(bridge, None, rect)
    path = save_png(still, max_width=max_width or None)
    if images is not None:
        images.append(path)
    result = {"path": path, "width": still.size[0], "height": still.size[1],
              "x": still.rect.x, "y": still.rect.y,
              "backend": still.backend, "seconds": round(still.seconds, 2)}
    if target and target not in ("desktop", "screen", ""):
        covered = _occluders(bridge, still.rect, found.get("uuid"))
        if covered:
            result["occluders"] = covered
    return result


def _raise_window(bridge, title: str) -> dict:
    """Bring a window to the top of the stack, so a crop shows it and not its neighbours."""
    found = _find_window(bridge, title)
    bridge.activate(found["uuid"])
    time.sleep(0.25)
    after = _find_window(bridge, found["uuid"])
    found["raise_failed"] = bool(after.get("stack") != max(
        w.get("stack", 0) for w in bridge.windows().get("windows", []) if w.get("normal")))
    return found


def _occluders(bridge, rect, uuid: str | None = None) -> list:
    """Windows stacked above rect that still cover it (pinned ones cannot be raised over)."""
    report = bridge.call("list")
    windows = report.get("windows", [])
    target = None
    for window in windows:
        if uuid and window.get("uuid") == uuid:
            target = window
            break
    else:
        for window in windows:
            if [window["x"], window["y"], window["w"], window["h"]] == [rect.x, rect.y, rect.w, rect.h]:
                target = window
    covered = []
    for window in windows:
        if window is target or window.get("minimized"):
            continue
        if target is not None and window.get("stack", 0) <= target.get("stack", 0):
            continue
        if target is None and not window.get("active"):
            continue
        if (window["x"] < rect.x + rect.w and window["x"] + window["w"] > rect.x
                and window["y"] < rect.y + rect.h and window["y"] + window["h"] > rect.y):
            covered.append({"title": window.get("title"), "pinned": bool(window.get("keepAbove")),
                            "rect": [window["x"], window["y"], window["w"], window["h"]]})
    return covered


def _observe(args: dict) -> dict:
    """Everything worth knowing before acting: windows, focus, pointer, optional picture."""
    bridge = SERVICE.kwin()
    report = bridge.call("list")
    windows = []
    for window in report.get("windows", []):
        windows.append({"title": window.get("title") or "",
                        "class": window.get("cls") or "",
                        "rect": [window["x"], window["y"], window["w"], window["h"]],
                        "active": bool(window.get("active")),
                        "minimized": bool(window.get("minimized")),
                        "id": window.get("uuid")})
    result = {"active": report.get("active"), "cursor": report.get("cursor"),
              "windows": windows}
    if args.get("window"):
        from dexter_client_linux.shots import canonical_rect, grab, rect_of, save_png

        found = _raise_window(bridge, args["window"])
        still = grab(bridge, None, canonical_rect(bridge, found))
        result["rect"] = [still.rect.x, still.rect.y, still.rect.w, still.rect.h]
        result["target"] = {"title": found.get("title"), "class": found.get("cls"),
                            "id": found.get("uuid")}
        images = args.setdefault("_images", [])
        path = save_png(still, max_width=int(args.get("max_width") or 0) or None)
        images.append(path)
        result["path"] = path
        covered = _occluders(bridge, still.rect, found.get("uuid"))
        if covered:
            result["occluders"] = covered
    return result


def _window_rect(title: str):
    from dexter_client_linux.shots import window_frame

    return window_frame(SERVICE.kwin(), title)


def _click(args: dict) -> dict:
    """Click inside a window: x,y are measured from the window's top-left corner."""
    title = args.get("window")
    mouse = SERVICE.mouse()
    frame = None
    if title:
        from dexter_client_linux.shots import canonical_rect, rect_of

        frame = canonical_rect(SERVICE.kwin(), _find_window(SERVICE.kwin(), title))
    x = int(args.get("x") or 0) + (frame.x if frame else 0)
    y = int(args.get("y") or 0) + (frame.y if frame else 0)
    count = int(args.get("count") or 1)
    button = int(args.get("button") or 1)
    if title:
        SERVICE.kwin().activate(_find_window(SERVICE.kwin(), title)["uuid"])
        time.sleep(0.15)
    mouse.move(x, y)
    time.sleep(0.05)
    for _ in range(max(1, count)):
        mouse.button(button, True)
        time.sleep(0.02)
        mouse.button(button, False)
        time.sleep(0.06)
    cursor = SERVICE.kwin().call("list").get("cursor")
    result = {"ok": True, "screen": [x, y], "button": button, "count": count,
              "cursor": cursor}
    if frame:
        result["window"] = [frame.x, frame.y, frame.w, frame.h]
        result["relative"] = [x - frame.x, y - frame.y]
    return result


def _still_quiet(bridge, rect):
    """A still of the model view, or None when the capture path refuses."""
    from dexter_client_linux import shots

    try:
        return shots.grab(bridge, rect=rect)
    except Exception:
        return None


def _screen_delta(before, after) -> dict | None:
    """How much of the screen the instruction actually changed.

    A complete/released verdict says what the model believes, not what happened; a
    drag that never moved the card reports complete and leaves the pixels identical.
    """
    if before is None or after is None:
        return None
    a, b = before.pixels, after.pixels
    if a.shape != b.shape:
        return None
    import numpy as np

    diff = np.abs(a[:, :, :3].astype(np.int16) - b[:, :, :3].astype(np.int16)).max(axis=2)
    return {"pixels_changed_pct": round(float((diff > 12).mean()) * 100, 2),
            "mean_delta": round(float(diff.mean()), 2)}


def _active_window_title(bridge) -> str | None:
    """The window act works in when the agent names none: the active one, else the topmost."""
    report = bridge.call("list")
    windows = [w for w in (report.get("windows") or []) if w.get("normal") and w.get("title")]
    active = report.get("active")
    for window in windows:
        if window.get("uuid") == active:
            return str(window.get("title") or "") or None
    return (str(windows[-1].get("title") or "") or None) if windows else None


def _watch(value):
    """Resolve act's watch: {"rect": [...]} becomes a screen Rect, a selector its window id."""
    from dexter_client_linux.act import Refused, screen_rect

    if value is None:
        return None
    if isinstance(value, dict):
        return screen_rect(value)
    if isinstance(value, str):
        window = _find_window(SERVICE.kwin(), value)
        return abs(hash(window["uuid"])) % (10 ** 9)
    raise Refused('watch must be a window selector or {"rect": [x, y, w, h]}')


def _act(args: dict) -> dict:
    """The macOS act contract: open, queue by id, wait for news, return the newest frame."""
    from dexter_client_linux.act import (DEFAULT_WAIT_S, MAX_WAIT_S, OPENING_TAKES_NO_ACTIONS,
                                         Refused, change_for)

    host = SERVICE.host()
    if args.get("window"):
        SERVICE.act_window = str(args["window"])
    specs = args.get("actions") or []
    remove = [str(item) for item in (args.get("remove") or [])]
    stop = bool(args.get("stop"))
    wait_s = float(args.get("wait_s", DEFAULT_WAIT_S))
    if wait_s > MAX_WAIT_S:
        raise Refused(f"wait_s must be at most {MAX_WAIT_S:g}")
    watch = _watch(args.get("watch"))

    opened = None
    if not host.is_open():
        if specs:
            raise Refused(OPENING_TAKES_NO_ACTIONS)
        opened, opening = host.ensure_open()
    player = host.player
    if opened is not None:
        # The first report of a session already carries the frame the queue would act in.
        report = player.take_report(watch)
        if stop or remove:
            player.steer(change_for([], player.last_place(), remove, player.known_ids()), stop=stop)
            player.wait_news(wait_s)
            report = player.take_report(watch)
    else:
        change = change_for(specs, player.last_place(), remove, player.known_ids())
        if change or stop:
            player.steer(change, stop=stop)
            player.wait_news(wait_s)
        report = player.take_report(watch)
    queued = player.queue_view()
    payload: dict = {
        "held": bool(report.held),
        "queued": queued,
        "queued_after": len(queued),
        "actions": [row.as_dict() for row in player.results()[-12:]],
        "news": list(report.news),
        "window": SERVICE.act_window,
    }
    if report.held:
        payload["error"] = report.held
    place = report.frame_place
    if place is not None:
        payload["frame"] = {"x": place.rect.x, "y": place.rect.y,
                            "width": place.width, "height": place.height,
                            "screen_width": place.rect.w, "screen_height": place.rect.h}
        payload["frame_place"] = {"x": place.rect.x, "y": place.rect.y,
                                  "w": place.rect.w, "h": place.rect.h}
        payload["frame_px"] = [place.width, place.height]
    if report.frame_error:
        payload["frame_error"] = report.frame_error
    if opened is not None:
        payload["opened"] = opening
    if report.frame is not None:
        payload["_frame"] = report.frame
    return payload


def _close(args: dict) -> dict:
    """End the session: release everything and stop the capture."""
    out = SERVICE.host().close()
    for release in ("mouse", "keyboard"):
        try:
            getattr(SERVICE, release)().release_all()
        except Exception:
            pass
    return {"closed": True, **out}


def _schema(properties: dict, required: list[str] | None = None) -> dict:
    return {"type": "object", "properties": properties, "required": required or []}


TOOLS = {
    "setup": {
        "description": "Report the desktop layout, capture backend and whether a Dexter server is reachable.",
        "inputSchema": _schema({}),
        "handler": lambda args: _setup(),
    },
    "windows": {
        "description": "List top-level windows as uuid, title, class, rect, output, active.",
        "inputSchema": _schema({}),
        "handler": lambda args: SERVICE.kwin().windows(),
    },
    "outputs": {
        "description": "List outputs and the logical virtual screen size.",
        "inputSchema": _schema({}),
        "handler": lambda args: SERVICE.kwin().outputs(),
    },
    "activate_window": {
        "description": "Raise and focus a window by title substring.",
        "inputSchema": _schema({"title": {"type": "string"}}, ["title"]),
        "handler": lambda args: SERVICE.kwin().activate(_find_window(SERVICE.kwin(), args["title"])["uuid"]),
    },
    "move_window": {
        "description": "Move/resize a window: clear tiling, fullscreen and maximised state, then write the frame geometry.",
        "inputSchema": _schema({"title": {"type": "string"}, "x": {"type": "integer"},
                                "y": {"type": "integer"}, "width": {"type": "integer"},
                                "height": {"type": "integer"}}, ["title", "x", "y", "width", "height"]),
        "handler": lambda args: SERVICE.kwin().geometry(
            _find_window(SERVICE.kwin(), args["title"])["uuid"],
            int(args["x"]), int(args["y"]), int(args["width"]), int(args["height"])),
    },
    "minimize_window": {
        "description": "Minimise or restore a window by title substring.",
        "inputSchema": _schema({"title": {"type": "string"}, "restore": {"type": "boolean"}}, ["title"]),
        "handler": lambda args: (SERVICE.kwin().unminimize if args.get("restore") else SERVICE.kwin().minimize)(
            _find_window(SERVICE.kwin(), args["title"])["uuid"]),
    },
    "screenshot": {
        "description": "One still of a window (title substring) or the whole desktop. Works for native Wayland and X11 windows. Returns the PNG path and the picture itself.",
        "inputSchema": _schema({
            "target": {"type": "string", "description": "window title substring, or 'desktop' (default)"},
            "max_width": {"type": "integer", "description": "downscale the PNG to this width before returning it"},
        }),
        "images": True,
        "handler": lambda args: _screenshot(args.get("target") or "desktop",
                                            int(args.get("max_width") or 0),
                                            images=args.get("_images")),
    },
    "observe": {
        "description": "State before acting: window list with rects, the active window, the pointer position, and optionally a picture of one window.",
        "inputSchema": _schema({
            "window": {"type": "string", "description": "also return this window's rect and picture"},
            "max_width": {"type": "integer", "description": "downscale that picture to this width"},
        }),
        "images": True,
        "handler": lambda args: _observe(args),
    },
    "click": {
        "description": "Click inside a window. x,y are relative to the window's top-left corner, so it does not depend on where the window sits on screen.",
        "inputSchema": _schema({
            "window": {"type": "string", "description": "window title substring (raises it first)"},
            "x": {"type": "integer"}, "y": {"type": "integer"},
            "button": {"type": "integer", "description": "1 left (default), 2 middle, 3 right"},
            "count": {"type": "integer", "description": "1 (default), 2 for a double click"},
        }, ["x", "y"]),
        "handler": lambda args: _click(args),
    },
    "pointer": {
        "description": "Raw pointer: move, click, double_click, right_click, drag or scroll at logical coordinates.",
        "inputSchema": _schema({
            "action": {"type": "string", "enum": ["move", "click", "double_click", "right_click", "drag", "scroll"]},
            "x": {"type": "integer"}, "y": {"type": "integer"},
            "to_x": {"type": "integer"}, "to_y": {"type": "integer"},
            "notches": {"type": "integer", "description": "positive scrolls up"},
        }, ["action"]),
        "handler": lambda args: _pointer(args),
    },
    "drag": {
        "description": "Press inside a window, glide to another point and release - the gesture a drag-and-drop needs. Coordinates are window-relative, like click. The VLA policy cannot do this reliably, so use drag instead of act for 'move X to Y'.",
        "inputSchema": _schema({
            "window": {"type": "string", "description": "window selector"},
            "x": {"type": "number", "description": "press point, from the window's top-left"},
            "y": {"type": "number", "description": "press point, from the window's top-left"},
            "to_x": {"type": "number", "description": "release point"},
            "to_y": {"type": "number", "description": "release point"},
            "steps": {"type": "number", "description": "interpolated moves, default 20"},
            "hold_s": {"type": "number", "description": "pause before and after the glide, default 0.1"},
        }, ["window", "x", "y", "to_x", "to_y"]),
        "handler": lambda args: _drag(args),
    },
    "type": {
        "description": "Type text into the focused window via the clipboard (works with any layout). Optional Enter.",
        "inputSchema": _schema({
            "text": {"type": "string"},
            "paste": {"type": "string", "description": "paste chord, default ctrl+v; terminals want ctrl+shift+v"},
            "enter": {"type": "boolean", "description": "press Enter after pasting"},
            "window": {"type": "string", "description": "activate this window (title substring) first"},
        }, ["text"]),
        "handler": lambda args: _type_text(args),
    },
    "key": {
        "description": "Press a chord of physical keys in the focused window, e.g. [\"ctrl\",\"shift\",\"t\"].",
        "inputSchema": _schema({
            "keys": {"type": "array", "items": {"type": "string"}},
            "window": {"type": "string", "description": "activate this window (title substring) first"},
        }, ["keys"]),
        "handler": lambda args: _press_keys(args),
    },
    "act": {
        "description": (
            "Open the session when none is held, then queue, rewrite or remove actions by id, and return at the "
            "first news or after wait_s with the news and the newest frame. With no actions and no remove it only "
            "waits. The batch plays on after it returns. watch frames one window or rect; x/y are pixels of it."
        ),
        "inputSchema": _schema({
            "actions": {"type": "array", "items": {
                "type": "object",
                "properties": {
                    "id": {"type": "string", "description": "names the action: a queued id rewrites it, a new id adds it"},
                    "tool": {"type": "string",
                             "enum": ["pointer", "click", "drag", "move", "scroll", "type", "key", "wait"]},
                    "instruction": {"type": "string", "description": "pointer: one target, named as it appears on screen"},
                    "timeout_s": {"type": "number", "description": "pointer: default 15, max 60"},
                    "end": {"type": "string", "enum": ["release", "status"],
                            "description": "pointer: release stops at the first button release, status waits for the verdict"},
                    "x": {"type": "integer", "description": "pixel of the last frame"},
                    "y": {"type": "integer", "description": "pixel of the last frame"},
                    "to_x": {"type": "integer", "description": "drag: end pixel of the last frame"},
                    "to_y": {"type": "integer", "description": "drag: end pixel of the last frame"},
                    "button": {"type": "string", "enum": ["left", "right"]},
                    "count": {"type": "integer", "description": "1, 2 for a double click, 3"},
                    "notches": {"type": "integer", "description": "scroll: negative scrolls down"},
                    "text": {"type": "string"},
                    "paste": {"type": "string", "enum": ["app", "terminal"],
                              "description": "type: terminal pastes with ctrl+shift+v"},
                    "keys": {"type": "array", "items": {"type": "string"}},
                    "seconds": {"type": "number", "description": "wait: up to 20"},
                },
                "required": ["id", "tool"],
            }},
            "remove": {"type": "array", "items": {"type": "string"}, "description": "ids to drop from the queue"},
            "stop": {"type": "boolean", "description": "drop the queue and release a held batch"},
            "wait_s": {"type": "number", "description": "how long to wait for news, default 10, max 20"},
            "window": {"type": "string", "description": "window selector for the session (title substring, class:foo, {uuid})"},
            "watch": {"description": "frame this instead: a window selector (title substring, class:foo, {uuid}) or "
                                     "{\"rect\": [x, y, w, h]} in screen coordinates"},
        }, []),
        "images": True,
        "handler": lambda args: _act(args),
    },
    "close": {
        "description": "End the session and free the screen: buttons and keys released, capture stopped.",
        "inputSchema": _schema({}, []),
        "handler": lambda args: _close(args),
    },
}


def _setup() -> dict:
    report = {"backend": os.environ.get("DSHCU_CAPTURE", "x11"), "display": {}}
    try:
        bridge = SERVICE.kwin()
        report["display"] = bridge.outputs()
        report["kwin"] = "ok"
    except Exception as error:
        report["kwin"] = f"failed: {error}"
    try:
        SERVICE.mouse()
        report["pointer"] = "ok"
    except Exception as error:
        report["pointer"] = f"failed: {error}"
    try:
        import Xlib  # noqa: F401

        report["x11"] = "ok"
    except Exception as error:
        report["x11"] = f"failed: {error}"
    try:
        import gi  # noqa: F401

        report["gstreamer"] = "ok"
    except Exception:
        report["gstreamer"] = "missing PyGObject"
    return report


def _pointer(args: dict) -> dict:
    mouse = SERVICE.mouse()
    action = args["action"]
    x, y = int(args.get("x") or 0), int(args.get("y") or 0)
    if action == "move":
        mouse.move(x, y)
    elif action in ("click", "double_click", "right_click"):
        count = 2 if action == "double_click" else 1
        button = 3 if action == "right_click" else 1
        mouse.move(x, y)
        for _ in range(count):
            mouse.button(button, True)
            time.sleep(0.02)
            mouse.button(button, False)
            time.sleep(0.05)
    elif action == "drag":
        to_x, to_y = int(args.get("to_x") or x), int(args.get("to_y") or y)
        mouse.move(x, y)
        mouse.button(1, True)
        time.sleep(0.1)
        steps = 20
        for step in range(1, steps + 1):
            mouse.move(x + (to_x - x) * step / steps, y + (to_y - y) * step / steps)
            time.sleep(0.01)
        time.sleep(0.05)
        mouse.button(1, False)
    elif action == "scroll":
        mouse.move(x, y)
        mouse.scroll(0, int(args.get("notches") or 1))
    else:
        raise ValueError(f"unknown pointer action {action!r}")
    cursor = SERVICE.kwin().call("list").get("cursor")
    return {"ok": True, "cursor": cursor}


def _drag(args: dict) -> dict:
    """Press at one point of a window, glide and release at another (macOS-style)."""
    from dexter_client_linux.shots import canonical_rect

    title = args.get("window")
    bridge = SERVICE.kwin()
    rect = canonical_rect(bridge, _find_window(bridge, title)) if title else None
    if rect is None:
        raise ValueError("drag needs a window selector")
    ox, oy = rect.x, rect.y
    start = (ox + int(args.get("x") or 0), oy + int(args.get("y") or 0))
    end = (ox + int(args.get("to_x") or 0), oy + int(args.get("to_y") or 0))
    if title:
        bridge.activate(_find_window(bridge, title)["uuid"])
        time.sleep(0.15)
    seconds = SERVICE.mouse().drag(start, end,
                                   steps=int(args.get("steps") or 20),
                                   hold_s=float(args.get("hold_s") or 0.1))
    return {"ok": True, "from": list(start), "to": list(end),
            "seconds": round(seconds, 2),
            "cursor": bridge.call("list").get("cursor"),
            "window": [rect.x, rect.y, rect.w, rect.h]}


def _type_text(args: dict) -> dict:
    """Copy the text to the Wayland clipboard and paste it into the focused window."""
    if args.get("window"):
        SERVICE.kwin().activate(_find_window(SERVICE.kwin(), args["window"])["uuid"])
        time.sleep(0.2)
    keyboard = SERVICE.keyboard()
    paste = args.get("paste") or "ctrl+v"
    if paste.lower() == "terminal":  # konsole, gnome-terminal and friends
        paste = "ctrl+shift+v"
    combo = [part.strip() for part in paste.replace("+", " ").split() if part.strip()]
    text = args.get("text") or ""
    if not keyboard.type_text(text, paste=combo):
        raise RuntimeError("the clipboard copy failed; is wl-clipboard installed?")
    if args.get("enter"):
        time.sleep(0.1)
        keyboard.press_keys(["enter"])
    return {"ok": True, "chars": len(text), "paste": "+".join(combo)}


def _press_keys(args: dict) -> dict:
    """Press a chord of physical keys, e.g. ["ctrl", "shift", "t"]."""
    keys = args.get("keys") or []
    if isinstance(keys, str):
        keys = [part.strip() for part in keys.replace("+", " ").split() if part.strip()]
    if not keys:
        raise ValueError("keys is empty")
    if args.get("window"):
        SERVICE.kwin().activate(_find_window(SERVICE.kwin(), args["window"])["uuid"])
        time.sleep(0.2)
    SERVICE.keyboard().press_keys(keys)
    return {"ok": True, "keys": keys}


# -- stdio JSON-RPC ------------------------------------------------------

def _send(message: dict) -> None:
    sys.stdout.write(json.dumps(message) + "\n")
    sys.stdout.flush()


def _result(mid, payload) -> None:
    _send({"jsonrpc": "2.0", "id": mid, "result": payload})


def _error(mid, message: str) -> None:
    _send({"jsonrpc": "2.0", "id": mid, "error": {"code": -32000, "message": message}})


def _tools_list() -> list[dict]:
    return [{"name": name, "description": spec["description"], "inputSchema": spec["inputSchema"]}
            for name, spec in TOOLS.items()]


def _call_tool(mid, name: str, arguments: dict) -> None:
    spec = TOOLS.get(name)
    if spec is None:
        _error(mid, f"unknown tool {name!r}")
        return
    arguments = dict(arguments or {})
    if spec.get("images"):
        arguments.setdefault("_images", [])
    try:
        payload = spec["handler"](arguments)
    except Exception as error:
        log(f"{name} failed: {error}\n{traceback.format_exc()}")
        _error(mid, f"{type(error).__name__}: {error}")
        return
    images = []
    frames = []
    if isinstance(payload, dict):
        if isinstance(payload.get("_images"), list):
            images = payload.pop("_images")
        if isinstance(payload.get("_frame"), (bytes, bytearray)):
            frames = [bytes(payload.pop("_frame"))]
    text = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
    content = [{"type": "text", "text": text}]
    for path in images:
        try:
            with open(path, "rb") as handle:
                data = base64.b64encode(handle.read()).decode("ascii")
        except OSError:
            continue
        content.append({"type": "image", "data": data, "mimeType": "image/png"})
    for data in frames:
        content.append({"type": "image",
                        "data": base64.b64encode(data).decode("ascii"),
                        "mimeType": "image/jpeg"})
    _result(mid, {"content": content, "isError": False})


def main() -> int:
    log(f"start pid={os.getpid()}")
    for line in sys.stdin:
        line = line.strip()
        if not line:
            continue
        try:
            message = json.loads(line)
        except json.JSONDecodeError:
            continue
        method = message.get("method")
        mid = message.get("id")
        params = message.get("params") or {}
        if method == "initialize":
            _result(mid, {"protocolVersion": params.get("protocolVersion", "2024-11-05"),
                          "capabilities": {"tools": {}},
                          "serverInfo": {"name": "dshcu", "version": "0.1.0"}})
        elif method == "notifications/initialized":
            continue
        elif method == "tools/list":
            _result(mid, {"tools": _tools_list()})
        elif method == "tools/call":
            _call_tool(mid, params.get("name"), params.get("arguments") or {})
        elif method == "ping":
            _result(mid, {})
        elif method == "shutdown":
            _result(mid, {})
            break
        elif mid is not None:
            _error(mid, f"unknown method {method!r}")
    SERVICE.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
