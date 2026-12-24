"""KDE Plasma 6 supplies window geometry and cursor positions for the Wayland portal."""

import time
from collections.abc import Iterator
from contextlib import contextmanager

from dexter_adapter_linux.kde.bridge import KWin, open_kwin
from dexter_adapter_linux.wayland.adapter import WaylandAdapter
from dexter_adapter_linux.wayland.capture import CURSOR_ON_DISPLAY, Observation
from dexter_adapter_linux.wayland.desktop import WaylandDesktop
from dexter_adapter_linux.wayland.link import Link
from dexter_adapter_linux.wayland.permissions import WaylandPermissions
from dexter_adapter_linux.wayland.portal import CURSOR_HIDDEN
from vla_client.screen import ScreenPoint, WindowInfo
from vla_protocol import Rect
from vla_protocol.config import SCROLL_PX_PER_NOTCH

# On the Plasma 6 portal Chrome receives 12 CSS pixels per discrete axis unit.
CHROME_PX_PER_UNIT = 12
CTRL = (0xFFE3, 0xFFE4)
# Linux evdev letter codes, by physical row on a US keyboard.
LETTER_CODES = {
    ord(letter): code
    for first, row in ((16, "qwertyuiop"), (30, "asdfghjkl"), (44, "zxcvbnm"))
    for code, letter in enumerate(row, first)
}


def inside(inner: Rect, outer: Rect) -> bool:
    return (
        outer.x <= inner.x
        and outer.y <= inner.y
        and inner.x + inner.w <= outer.x + outer.w
        and inner.y + inner.h <= outer.y + outer.h
    )


def bounds(outputs: tuple[Rect, ...]) -> Rect:
    x = min(r.x for r in outputs)
    y = min(r.y for r in outputs)
    return Rect(x, y, max(r.x + r.w for r in outputs) - x, max(r.y + r.h for r in outputs) - y)


class KdeLink(Link):
    def bind(self, kwin: KWin) -> None:
        self.kwin = kwin
        self.shortcut_codes = LETTER_CODES if kwin.us_shortcuts() else {}
        self.ctrl_down = False
        outputs = tuple(dict.fromkeys(Rect.from_map(r) for r in kwin.call("outputs")["outputs"]))
        if not outputs:
            raise ValueError("KWin reported no displays")
        # A single PipeWire stream can also cover the entire desktop.
        desktop = bounds(outputs)
        candidates = {*outputs, desktop}
        if self.portal.position_known:
            matches = [r for r in candidates if r == self.display]
        else:
            matches = [r for r in candidates if (r.w, r.h) == (self.display.w, self.display.h)]
        if len(matches) != 1:
            raise ValueError(f"No unique KWin display matches {self.display}. Try sharing the entire desktop.")
        self.portal.display = matches[0]
        self.outputs = outputs if self.display == desktop else (self.display,)
        self.partial = self.display != desktop

    def observe(self) -> Observation:
        self.require_alive()
        point = self.kwin.call("cursor")
        return Observation(CURSOR_ON_DISPLAY, point["x"], point["y"], time.monotonic())

    def notify(self, member: str, signature: str, body: tuple, *, releasing: bool = False) -> None:
        # Keyboard focus is global, even when only one monitor is shared.
        if self.partial and member == "NotifyKeyboardKeysym" and not releasing:
            active = self.kwin.call("focus")["rect"]
            if not active or not inside(Rect.from_map(active), self.display):
                raise ValueError("The focused window is outside the shared display.")
        if member == "NotifyPointerAxisDiscrete":
            axis, ticks = body
            body = (axis, round(ticks * SCROLL_PX_PER_NOTCH / CHROME_PX_PER_UNIT))
        elif member == "NotifyKeyboardKeysym":
            key, state = body
            # Sending a Latin keysym on a Russian layout can change the layout
            # and drop the first shortcut. Use the same keycode on both edges.
            if self.ctrl_down and key in self.shortcut_codes:
                member = "NotifyKeyboardKeycode"
                body = (self.shortcut_codes[key], state)
        super().notify(member, signature, body, releasing=releasing)
        if member == "NotifyKeyboardKeysym" and body[0] in CTRL:
            self.ctrl_down = bool(body[1])


class KdeDesktop(WaylandDesktop):
    link: KdeLink

    def list_windows(self) -> tuple[WindowInfo, ...]:
        self.link.require_alive()
        windows = []
        for window in self.link.kwin.call("windows")["windows"]:
            rect = window["rect"]
            if rect["w"] <= 0 or rect["h"] <= 0:
                continue
            client = Rect.from_map(rect)
            if inside(client, self.link.display):
                windows.append(WindowInfo(window["id"], window["owner"], window["title"], client))
        return tuple(windows)

    def send_motion(self, point: ScreenPoint) -> None:
        # Reject gaps between outputs. The compositor routes input to native menus.
        if not any(inside(Rect(point.x, point.y, 1, 1), r) for r in self.link.outputs):
            raise ValueError(f"{point} is outside the shared outputs")
        super().send_motion(point)


class KdeWaylandAdapter(WaylandAdapter):
    cursor_mode = CURSOR_HIDDEN
    link_type = KdeLink
    desktop_type = KdeDesktop

    @contextmanager
    def permissions(self) -> Iterator[WaylandPermissions]:
        with open_kwin() as self.kwin, super().permissions() as permissions:
            yield permissions

    def attempt(self) -> None:
        super().attempt()
        if self.link is not None:
            try:
                self.link.bind(self.kwin)
            except ValueError:
                self.tokens.clear()
                raise
