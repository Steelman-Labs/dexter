# Dexter on Linux (KDE Plasma 6, Wayland)

Dexter-1 is a 0.8B vision-language-action model that drives a mouse. On macOS the
repo ships a full client (capture, input, MCP server, plugin). On Linux the
upstream repo has no client; this package is one, written for KDE Plasma 6 on
Wayland and tested on Ubuntu 26.04 + Plasma 6.6.7 + KWin 6.6.7.

It gives the same MCP surface as the macOS client (`act`, `close`, `setup`), plus
the extra tools this port needed (`observe`, `screenshot`, `click`, `pointer`,
`type`, `key`, `windows`, `outputs`, `activate_window`, `move_window`,
`minimize_window`, `doctor`). The `act` batch contract (queue, `id` rewrite,
`remove`, `stop`, `wait_s`, `watch`, held batch on failure) is the macOS one, so
planners written for macOS work unchanged.

## What works

| Area | Status |
|---|---|
| Pointer (move, click, double click, right click, drag, scroll) | yes, EIS or uinput |
| Keyboard (text, chords) | yes, clipboard paste + evdev key codes |
| Window capture | Xwayland (XGetImage, ~20 ms) and native Wayland (Screenshot portal, ~1 s) |
| Whole desktop capture | ScreenCast portal, 24-51 fps |
| Window management | activate, move, resize, minimize, keep above, stacking order |
| Occlusion reporting | yes (`occluders` in capture results) |
| HiDPI | geometry model with per-output scale, verified at scale 1.0 |
| Human takeover | watchdog on real input devices + session lock |
| `watch` (window or rectangle view) | yes, through `act` |
| GNOME, wlroots, X11-only desktops | no |

## Requirements

- KDE Plasma 6 with KWin on Wayland (the window bridge is a KWin script).
- `python3` 3.11 or newer, `uv` for the workspace install.
- System packages:
  `wl-clipboard` (typing), `pipewire` + `gstreamer1.0-pipewire` + `gir1.2-gst-plugins-base-1.0`
  (ScreenCast capture), `xdg-desktop-portal-kde`, `xdg-desktop-portal`,
  `python3-gi` (PyGObject) for the portal and GStreamer bindings.
- Read access to `/dev/uinput` (user in the `input` group) for the default
  pointer, or a working `xdg-desktop-portal` RemoteDesktop session for EIS.

## Install

```sh
cd dexter
uv sync                       # workspace install, includes client_linux
uv run dshcu doctor           # checks ports, packages, permissions, geometry
```

Then install the desktop identity the portal needs (once):

```sh
uv run dshcu setup            # app_id io.dsh.ComputerUse, .desktop file, state dir
```

The model server is the same as on macOS:

```sh
cd server && uv run dexter-server serve --host 127.0.0.1 --port 8765 --device cuda:0
```

and the MCP server is started by the plugin launcher:

```sh
plugin/bin/run-dexter-mcp.sh
```

## Capture backends

`client_linux` picks a backend per call, cheapest first:

| Backend | When | Latency | Notes |
|---|---|---|---|
| `x11` | the window is an Xwayland client | 0.01-0.03 s | XGetImage on the client window; CSD title bar is not part of it |
| `portal-screenshot` | native Wayland window | 0.9-1.8 s | whole-desktop PNG through `org.freedesktop.portal.Screenshot`, cropped to the KWin frame |
| `screencast` | whole desktop, or a window at video rate | 24-51 fps | PipeWire stream through the ScreenCast portal |

Native window capture is a crop of the desktop screenshot, so a window that is
covered shows whatever is on top. Results carry `occluders`: windows above the
target that intersect it. Raise the target first (`activate_window`, or the
`window` argument of a tool does it for you).

For a fast native-Wayland window, request a ScreenCast stream for that window
once - the consent dialog appears once and the restore token is stored in
`~/.local/state/dshcu/state.json`.

## Coordinates

Three rectangles exist for one window and they differ:

- KWin `frameGeometry` - the window frame, includes CSD shadows; what the
  window bridge reports and what `act` uses as its view;
- the Xwayland client rect - 24-56 px lower than the frame depending on the
  client's own decorations; what `x11` capture returns;
- the web viewport - below the browser chrome (`--app` windows: ~56 px).

`screenshot` returns the rect it captured (`x`, `y`, `width`, `height`) and every
capture uses one canonical rect, so page coordinates can always be measured on
the returned image. `click` takes coordinates relative to that rect.

## Typing

`type` writes the system clipboard, sends `ctrl+v` (`ctrl+shift+v` with
`paste: "terminal"`), waits 0.45 s and only then restores the previous
clipboard. Text with a non-Latin layout is fine, because no keymap is involved.
Chords (`key`) go through evdev key codes and therefore follow the active
keyboard layout.

## Safety

- `watch.py` watches real input devices and ends the session when a human takes
  over; `SessionLock` keeps one session per desktop.
- Every teardown path releases buttons and modifiers, including the path where
  the process is killed while a button is down.
- `act` holds the batch when a step fails instead of playing the rest.

## Limitations

- KDE only. GNOME does not expose a scriptable window API, and the window
  bridge would have to be rewritten.
- A native Wayland window is captured by cropping the desktop screenshot, so
  occlusion is a real risk and full-screen windows of the same size are
  indistinguishable by rect alone (the bridge matches by title and class).
- HiDPI at scale 2.0 is implemented and unit tested but has not been run on a
  real 2.0 display.
- `act` needs the model server; `click`, `type`, `observe` do not.
- The ScreenCast consent dialog needs a human once per app identity, and a
  portal restart invalidates the token.

## Measurements (Ubuntu 26.04, Plasma 6.6.7, RTX 3080, 3440x1440 + 1920x1080)

| Metric | Value |
|---|---|
| X11 window capture | 0.01-0.03 s |
| Screenshot portal, whole desktop | 0.89-1.05 s |
| ScreenCast stream | 24 fps at `max_fps=30`, 51 fps unthrottled |
| Dexter-1 step (server round trip) | 124-140 ms median |
| Simple `act` click, end to end | 0.6-1.2 s |
| Playground suite (13 prompts x 3 runs) | 38/40 on Xvfb 1366x768, 29/40 at 1512x982 on the real desktop |

The playground suite is in `client_linux/tests/trials.json`; each trial is
verified through the DOM, not by looking at the screen.