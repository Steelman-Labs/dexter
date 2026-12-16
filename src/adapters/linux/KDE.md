# Dexter on KDE Plasma 6

The MCP selects KWin on X11 and Wayland when `XDG_CURRENT_DESKTOP` includes `KDE`. Set `DEXTER_LINUX_BACKEND=generic` to use the standard backend or `DEXTER_LINUX_BACKEND=kde` to select KWin explicitly. Python callers can use `KdeX11Adapter()` or `KdeWaylandAdapter()` from `dexter_adapter_linux`.

The temporary KWin script runs for the lifetime of the desktop session. On X11, input uses XTEST. On Wayland, share one monitor through RemoteDesktop and ScreenCast. The desktop can restore a previous grant if its portal supports it. The adapter uses KWin for cursor tracking and window geometry.

## Multiple shared monitors

Set `DEXTER_LINUX_INPUT=uinput` or pass `input_backend="uinput"` on KDE Wayland to use ScreenCast with one or more monitors and virtual input devices. This needs existing write access to `/dev/uinput`. Text entry requires clipboard typing. The adapter does not change device permissions. The default `portal` backend uses one monitor and requires no virtual devices.

The two backends store their restore tokens separately. Changing the display in setup clears the token for the selected backend only.

## Window focus

Inside the session, `adapter.window_details()` and `adapter.output_details()` list windows and monitors. Use `adapter.focus_window(target)` to focus and pin a window by ID, UUID, title or `class:substring`. A pinned target must stay active and keep its geometry. Button presses and drags also check which window is under the pointer. To unpin it, use `adapter.select_window(None)`.

Wayland clipboard typing defaults to on for KDE. Set `DEXTER_WAYLAND_UNICODE=0` or pass `clipboard_typing=False` for direct ASCII keys.
