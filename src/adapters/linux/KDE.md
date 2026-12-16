# Dexter on KDE Plasma 6

The MCP selects KWin on X11 and Wayland when `XDG_CURRENT_DESKTOP` includes `KDE`. Set `DEXTER_LINUX_BACKEND=generic` to use the standard backend or `DEXTER_LINUX_BACKEND=kde` to select KWin explicitly. Python callers can use `KdeX11Adapter()` or `KdeWaylandAdapter()` from `dexter_adapter_linux`.

The temporary KWin script runs for the lifetime of the desktop session. On X11, input uses XTEST. On Wayland, share a monitor or the entire desktop as a single stream through RemoteDesktop and ScreenCast. The desktop can restore a previous grant if its portal supports it. The adapter uses KWin for cursor tracking and window geometry.

## Multiple shared monitors

Set `DEXTER_LINUX_INPUT=uinput` or pass `input_backend="uinput"` on KDE Wayland to use ScreenCast with one or more monitors and virtual input devices. This needs existing write access to `/dev/uinput`. Text entry requires clipboard typing. The adapter does not change device permissions. The default `portal` backend accepts one stream and requires no virtual devices.

If the portal omits a stream's position, Dexter looks for a unique monitor of that size. If none matches, the size must match the full KWin desktop exactly. Clicks in gaps between monitors are rejected.

The two backends store their restore tokens separately. Changing the display in setup clears the token for the selected backend only.

## Window focus

Inside the session, `adapter.window_details()` and `adapter.output_details()` list windows and monitors. Use `adapter.focus_window(target)` to focus and pin a window by ID, UUID, title or `class:substring`. A pinned target must stay active and keep its geometry. Button presses and drags also check which window is under the pointer. To unpin it, use `adapter.select_window(None)`.

Wayland clipboard typing defaults to on for KDE. Set `DEXTER_WAYLAND_UNICODE=0` or pass `clipboard_typing=False` for direct ASCII keys.

## Select a window through MCP

Try these `act` calls in order with the [Playground](../../../plugins/dexter/playground.html) open. Check the first image before acting.

```json
{"window":"Dexter-1 playground","inspect":true}
```

```json
{
  "actions": [
    {"id":"search","tool":"pointer","instruction":"Click the \"Search recipes\" field"},
    {"id":"query","tool":"type","text":"Привет"}
  ],
  "wait_s":8
}
```

| Task | Arguments to act |
| --- | --- |
| List windows, cursor and monitors | `{"inspect":true}` |
| Focus and pin a client area | `{"window":7}` |
| Move and resize the outer window | `{"window":{"op":"move","target":7,"rect":{"x":80,"y":50,"w":1000,"h":700}}}` |
| Minimize or restore | `{"window":{"op":"minimize","target":7}}` or `{"window":{"op":"restore","target":7}}` |
| Clear the selection | `{"window":{"op":"release"}}` |
| Inspect a window without focusing it | `{"watch":7,"max_width":900}` |
| Zoom into the last image | `{"watch":{"relative_to":"frame","x":40,"y":80,"w":300,"h":160}}` |

Use window management in its own call with an idle queue. IDs last for one session. A UUID names an exact window. Title substrings and `class:substring` match the topmost result. Prefer IDs when titles repeat. Pinning checks the target before input. If focus or geometry changes, stop the batch and select the target again. Minimize clears a pin on that window.

The image shows the selected client area by default. Raw `move`, `click`, `drag` and `scroll` use pixels of the last returned image, including any resizing. Use the reported image size, even if a chat preview is smaller. `watch` controls the returned image. A `pointer` action's `view` controls its target. Both take a window, a rectangle in global screen points, or a rectangle in pixels with `relative_to` set to `frame`. The server can expand the capture beyond the view. A view does not mask nearby content.

## Input feedback

| Option | Effect |
| --- | --- |
| `DEXTER_SMOOTH_MOUSE=1` | Smooth raw actions, enabled on KDE. Movement takes 40–180 ms, drag travel 120–320 ms. Sampling targets 120 Hz and skips late points. Set to `0` to disable. |
| `DEXTER_OVERLAY=1` | Show a click-through ring and action history on KDE. Choose `ring`, `badge` or `0` to limit or disable feedback. |
| `DEXTER_OVERLAY_TEXT=0` | Mask all typed text in the history. By default it shows a short single-line preview. |
| `DEXTER_OVERLAY_VLA=1` | Show feedback during model actions. By default the history hides while the model runs and the instruction appears afterwards with the first press or scroll position, when available. Model commands keep their original timing. |

The history labels direct input as **DIRECT** and model instructions as **VLA**. Each action gets one row, even when its motion spans many cursor samples. New rows appear at the bottom. Each expires after three seconds, with a maximum of five rows. Button and drag coordinates are global screen points. A row describes the action. Verify the effect in the application.

For private input, add `"sensitive":true` to the `type` step to hide its text from the overlay and ordinary action reports. Common token patterns are masked in the overlay, but the desktop cannot reliably identify password fields. Visibility in the target application, clipboard managers, MCP caller and screen recordings is independent. A screenshot taken while notifications are visible may include them.

The optional UI runs under `/usr/bin/python3`. On Ubuntu it uses `python3-pyqt6`, `python3-pyqt6.qtquick`, `python3-pyqt6.qtqml`, `qml6-module-qtquick` and `qml6-module-qtquick-window`. Wayland also uses `qt6-wayland`, `layer-shell-qt` and `qml6-module-org-kde-layershell`.
