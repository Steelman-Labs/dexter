# dshcu — Dexter-1 computer use on KDE Plasma (Wayland)

Dexter-1 is a 0.8B vision-language-action model that drives a mouse. The upstream repo
ships clients for macOS (Quartz/ScreenCaptureKit) and a playground page; this directory
is the Linux (KDE Plasma on Wayland) implementation, written as a fork of
`Steelman-Labs/dexter` in branch `linux-dsh`.

## What works

| piece | how | notes |
| --- | --- | --- |
| capture (window) | xdg-desktop-portal Screenshot cropped to the window frame | native Wayland and Xwayland alike, no consent, ~0.9 s per still (~1 fps) |
| capture (window, fast) | XGetImage of the Xwayland window (`DSHCU_CAPTURE=x11`) | ~40 ms per frame, exact pixels, X11 clients only |
| capture (window, stream) | ScreenCast → PipeWire → GStreamer appsink (`DSHCU_CAPTURE=portal-window`) | 30 fps, one consent per token, then silent |
| capture (whole desktop) | ScreenCast → PipeWire → appsink (`DSHCU_CAPTURE=portal`) | one consent per token, 5360x1762 at 30 fps |
| pointer | /dev/uinput absolute device, closed loop on the KWin cursor | no consent; needs the user in group `input` |
| pointer (portal) | RemoteDesktop + EIS (`DSHCU_INPUT=portal`) | the "proper" path, but every session asks for consent unless KDE stored a permission |
| keyboard | /dev/uinput KEY_ codes + the Wayland clipboard (`wl-copy`) | no consent; text is pasted, chords are physical keys |
| windows | persistent KWin script + a long-poll D-Bus bridge | activate, move/resize, minimise, list, cursor position |
| model | `vla_client` ThinSession against `dexter-server` | 0.8B, ~140 ms per step on an RTX 3080 |

Measured on this box (Ryzen 7 3800XT, RTX 3080, 3440x1440 + 1920x1080, Plasma 6.6.7):
a click instruction completes in 0.65–1.5 s end to end, open (bridge + window + capture +
input + model handshake) in 0.5–1.1 s, and the model round trip is 136–205 ms.

Capture backend is chosen automatically (`DSHCU_CAPTURE=auto`): an Xwayland window gets
XGetImage, anything else — a native Wayland window, or no X11 window at all — gets the
Screenshot portal cropped to its KWin frame. The screenshot path is what makes native
Wayland clients workable without any permission dialog; the trade-off is one frame per
second instead of thirty.

## Layout

```
linux/
  dshcu/
    portal.py       xdg-desktop-portal client (ScreenCast, RemoteDesktop, EIS, Registry)
    capture.py      PortalStream (PipeWire → appsink) and ScreenshotStream (1 fps, no consent)
    x11.py          X11Stream: XGetImage of one window, paints the pointer into the frame
    uinput.py       raw /dev/uinput device (absolute pointer, buttons, REL_WHEEL)
    input.py        UinputInput: closed-loop move over the KWin cursor
    eis.py          libei client used by the portal input backend
    kwin.py         KwinBridge: D-Bus service + KWin script lifetime
    desktop.py      Desktop adapter (vla_client protocol) over bridge + input
    dexter.py       Stack: capture + input + windows + ThinSession in one object
    consent.py      optional watcher that accepts KDE portal dialogs (unsafe, opt-in)
    store.py        ~/.local/state/dshcu/state.json (portal restore tokens)
    mcp_server.py   stdio MCP server (tools below)
  kwin/dshcu_bridge.js   the script KWin runs
  bin/dshcu-mcp          MCP entry point
  tests/                 M0/M1 probes used while building this
```

## Install

```bash
# dependencies for the stack (Ubuntu 26.04)
sudo apt-get install -y gir1.2-gst-plugins-base-1.0 python3-gi python3-xlib
python3 -m pip install --user --break-system-packages python-xlib msgpack pillow numpy

# the model server (separate venv, ~8 GB with torch)
cd server && uv sync --python 3.13
.venv/bin/dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

## Run

```bash
export PYTHONPATH=$PWD/interfaces/src
# one action against a window, printing the model's verdict
python3 tests/m1_dexter.py \
    --instruction 'Click the "Save" button' \
    --title 'Dexter-1 playground' --seconds 20 --shot /tmp/frame.jpg

# DSHCU_CAPTURE=portal uses KWin's own stream instead of XGetImage
# DSHCU_INPUT=portal uses EIS instead of /dev/uinput
# DSHCU_TRACE=1 prints open() timings, DSHCU_LOG_MOUSE=1 prints every mouse command
```

## Typing

Dexter-1 is mouse-only, so text entry is a harness tool, not a model action. Two paths:

* `type` / `Desktop.type_text` — copy through `wl-copy`, press Ctrl+V (override with
  `paste` for terminals: `ctrl+shift+v`), then put the previous clipboard back. Layout
  independent, which matters here: the box runs the `ru` layout, so a physical KeyA would
  produce "ф".
* `key` / `Desktop.press_keys` — chord of *physical* evdev names (`ctrl+a`, `alt+F4`,
  `shift+Tab`). Physical is exactly what applications expect under a second layout.

```bash
# focus a point in the window, paste text, read the page back through CDP
python3 tests/m1_keyboard.py --x 884 --y 435 --text "recipes" \
    --verify-js /tmp/act.js --cdp-port 9223
```

MCP: `type {"text": "...", "paste": "ctrl+shift+v", "enter": true, "window": "..."}`
and `key {"keys": ["ctrl", "a"], "window": "..."}`. Both act on the focused window;
pass `window` (title substring) and the tool activates it first, which is the difference
between typing into your editor and typing into whatever happened to be on top.

Measured: a click plus 8-character paste lands in a text field in well under a second,
and the clipboard is left as it was found.

### Terminals

Terminals paste with **Ctrl+Shift+V**, not Ctrl+V:

```
type {"text": "echo ok > /tmp/x", "paste": "terminal", "enter": true,
      "window": "Konsole"}
```

`paste: "terminal"` is shorthand for `ctrl+shift+v`. Verified end to end on Konsole:
the command written this way ran and produced its file. Two notes from that run:

* Capture depends on the client, not the terminal: a Konsole started with only `DISPLAY`
  runs on Xwayland (`cls` "konsole") and the X11 path captures it fine, while the same
  Konsole started with `WAYLAND_DISPLAY` is a native Wayland window (`cls`
  "org.kde.konsole") with no X11 presence at all — KWin still sees it, XGetImage cannot.
  Beware that both windows can carry the same title, so a title lookup may pick the
  Xwayland one; compare the rect with `windows` before trusting a capture.
* KWin reports a small frame (201x93) for a few hundred milliseconds after a window maps;
  `move_window` fixes it and an immediate re-read already shows the new geometry.

## MCP server

```json
{
  "mcpServers": {
    "dshcu": {
      "command": "/home/palyaros02/ai/dexter/linux/bin/dshcu-mcp",
      "env": { "PYTHONPATH": "/home/palyaros02/ai/dexter/interfaces/src" }
    }
  }
}
```

Tools: `setup`, `windows`, `outputs`, `activate_window`, `move_window`,
`minimize_window`, `screenshot`, `pointer` (move/click/double_click/right_click/drag/scroll),
`act` (a Dexter-1 pointer instruction against a window).

`act` keeps one model session open in the server process and reuses it across calls, so a
harness can chain steps without paying the handshake every time.

`act` also takes `watch` (a window selector or `{"rect": [x, y, w, h]}`): the returned frame
and the `x`/`y` click pixels refer to it, and `frame_place`/`frame_px` report its rect and size.

## Notes for whoever continues this

* **Consent is the whole Linux story.** A ScreenCast/RemoteDesktop session shows a KDE dialog
  whose window is *not* painted at its `frameGeometry` in screenshots, so it cannot be clicked
  reliably from the outside and exposes no AT-SPI nodes. The only dependable answers are a
  stored restore token (`store.py`) or the X11/uinput paths, which need no consent at all.
* **KWin scripting has no timers** (`setInterval` is undefined) and `callDBus` silently drops
  its callback on error, so the bridge long-polls `NextCommand` and answers via `Report`.
* **The absolute uinput range must span the logical desktop**, not the window: a device created
  for 1512x1010 maps 0..1512 across 5360 px of screen and the pointer jumps to a corner.
* **X11 frames never contain the pointer.** Dexter-1 crops a zoomed patch around the cursor, so
  `x11.draw_cursor` paints a classic arrow at the KWin cursor position; without it the model
  moves forever and never presses.
* `np.frombuffer` on an XGetImage reply is read-only — copy before painting.
* A SIGKILLed run leaves a portal session that makes the next `Start` hang; restart
  `xdg-desktop-portal.service` (which also invalidates the token, so a human must press once).
* `pkill -f '<pattern>'` from a shell whose own command line contains the pattern kills the
  shell; split the literal (`P='m1_dex''ter.py'`).
* **The same app has a different window class on each backend**: Chrome is `Google-chrome` on
  Xwayland and `google-chrome` on Wayland, Konsole is `konsole` vs `org.kde.konsole`. Two
  windows can even share a title (`palyaros02@PC:~/ai — Konsole` twice), so select by
  `class:` or `{uuid}` when it matters.
* **Clipboard typing races the receiver**: Chrome's address bar read the *restored* clipboard
  and pasted the old text when the restore happened 0.12 s after Ctrl+V. `Keyboard.type_text`
  now waits 0.45 s for the chord and restores the old clipboard from a 2 s timer.
* **Coordinate systems of a window**: KWin's `frameGeometry` includes decorations; an Xwayland
  client window is 28 px lower than its frame and the page inside a browser is another ~87 px
  down. `click` uses the same rect the last `screenshot` reported (client area for Xwayland,
  frame for native Wayland), and `observe` prints that rect, so the two always agree.

* **Drags are a harness gesture, not a model one.** As on macOS (`DRAG_STEPS = 20`,
  `DRAG_STEP_S = 0.01`, `DRAG_HOLD_S = 0.1` in `client_mac/src/dexter_client/config.py`),
  `drag` presses, glides and releases at explicit coordinates: the 0.8B policy answers
  "complete" for a drag it never performed, so `act` must not be used for "move X to Y".
