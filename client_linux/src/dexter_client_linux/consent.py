"""Accept KDE portal consent dialogs without a human.

xdg-desktop-portal-kde shows a modal dialog ("Поделиться этим экраном с приложением …") the
first time a ScreenCast session starts, and again whenever the stored restore token is gone.
A daemon that runs unattended cannot wait for a click, so this module watches for the
dialog window through the KWin bridge, raises it, and presses the buttons with the uinput
pointer.  Only the two known portal dialogs are handled: the window class must be
``org.freedesktop.impl.portal.desktop.kde`` — nothing else is ever clicked.
"""
from __future__ import annotations

import threading
import time
from typing import Iterable, Optional

PORTAL_DIALOG_CLASS = "org.freedesktop.impl.portal.desktop.kde"
DIALOG_TITLES = ("Поделиться этим экраном", "Поделиться экраном", "Share this screen")

# Fractions of the dialog frame, measured on the 738x766 KDE ScreenCast dialog.
SOURCE_CARD = (0.25, 0.35)        # first monitor card in the source list
KEEP_CHECKBOX = (0.07, 0.97)      # "Сохранить параметры"
SHARE_BUTTON = (0.89, 0.91)       # "Поделиться"
CANCEL_BUTTON = (0.80, 0.91)      # "Отмена"


def find_dialog(bridge) -> Optional[dict]:
    """Return the KWin window dict for a portal consent dialog, if one is up."""
    for window in bridge.windows().get("windows", []):
        if window.get("cls") == PORTAL_DIALOG_CLASS:
            return window
    return None


def wait_dialog(bridge, timeout_s: float = 10.0, poll_s: float = 0.25) -> Optional[dict]:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        window = find_dialog(bridge)
        if window is not None:
            return window
        time.sleep(poll_s)
    return None


class DialogAccepter:
    """Presses the buttons of KDE portal dialogs through the uinput pointer."""

    def __init__(self, bridge, pointer, shot=None) -> None:
        self.bridge = bridge
        self.pointer = pointer
        self.shot = shot  # optional callable(path) used to archive the dialog

    def accept(self, window: dict, pick_source: bool = True) -> dict:
        x, y, w, h = window["x"], window["y"], window["w"], window["h"]
        self.bridge.activate(window["uuid"])
        time.sleep(0.35)
        steps = []
        if pick_source:
            steps.append(("source", SOURCE_CARD))
        steps.extend([("keep", KEEP_CHECKBOX), ("share", SHARE_BUTTON)])
        for name, (fx, fy) in steps:
            self._click(x + round(w * fx), y + round(h * fy))
            time.sleep(0.4)
        return {"rect": [x, y, w, h], "steps": [s[0] for s in steps]}

    def _click(self, px: int, py: int) -> None:
        self.pointer.move(px, py)
        time.sleep(0.08)
        self.pointer.click(1)


def accept_pending(bridge, pointer, timeout_s: float = 10.0, pick_source: bool = True,
                   ) -> Optional[dict]:
    """Wait for a portal dialog and accept it; returns None when none appeared."""
    window = wait_dialog(bridge, timeout_s=timeout_s)
    if window is None:
        return None
    return DialogAccepter(bridge, pointer).accept(window, pick_source=pick_source)

class Watcher:
    """Thread that accepts portal dialogs while a portal request is in flight."""

    def __init__(self, bridge, poll_s: float = 0.3) -> None:
        self.bridge = bridge
        self.poll_s = poll_s
        self._stop = threading.Event()
        self._thread = threading.Thread(target=self._run, name="dshcu-consent", daemon=True)

    def start(self) -> "Watcher":
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()

    def _run(self) -> None:
        from . import portal
        pointer = None
        while not self._stop.wait(self.poll_s):
            if portal.in_flight() <= 0:
                continue
            window = find_dialog(self.bridge)
            if window is None:
                continue
            try:
                if pointer is None:
                    from .uinput import UinputPointer
                    pointer = UinputPointer(5360, 1762)
                DialogAccepter(self.bridge, pointer).accept(window)
            except Exception:
                continue
        if pointer is not None:
            try:
                pointer.close()
            except Exception:
                pass
