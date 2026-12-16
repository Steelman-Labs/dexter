"""Qt display helper launched with the system interpreter and a private input socket."""

from __future__ import annotations

import json
import math
import os
import socket
import sys
import time
from collections import deque
from pathlib import Path

# This file runs in its own system interpreter. Importing the adapter
# or inspecting the package in the MCP environment never needs Qt.
if __name__ == "__main__":
    try:
        from PyQt6.QtCore import QMargins, QPoint, QSocketNotifier, QTimer, QUrl
        from PyQt6.QtGui import QGuiApplication, QRegion
        from PyQt6.QtQml import QQmlApplicationEngine
        from PyQt6.QtQuick import QQuickWindow
    except ImportError as error:
        raise SystemExit(f"Dexter overlay needs PyQt6 with QtQuick and QtQml: {error}") from None

WAYLAND = bool(os.environ.get("WAYLAND_DISPLAY"))
QML = Path(__file__).with_name("WaylandOverlay.qml" if WAYLAND else "Overlay.qml")
MARGIN = 16
NOTICE_SECONDS = 3.0
MAX_NOTICES = 5


class History:
    """One deadline per action. Motion and repeated commands never reset it."""

    def __init__(self) -> None:
        self.entries = deque(maxlen=MAX_NOTICES)

    def add(self, now: float, title: str, detail: str, *, model: bool) -> None:
        row = {"vla": model, "title": title, "detail": detail}
        self.entries.append((now + NOTICE_SECONDS, row))

    def rows(self, now: float) -> list[dict]:
        while self.entries and self.entries[0][0] <= now:
            self.entries.popleft()
        return [row for _, row in self.entries]

    def remaining_ms(self, now: float) -> int:
        return max(1, math.ceil((self.entries[0][0] - now) * 1000))


def create_window(engine: QQmlApplicationEngine, *, ring: bool) -> QQuickWindow:
    initial = {"ring": ring}
    if WAYLAND:
        initial["offsets"] = QMargins()
    engine.setInitialProperties(initial)
    count = len(engine.rootObjects())
    engine.load(QUrl.fromLocalFile(str(QML)))
    if len(engine.rootObjects()) == count:
        raise SystemExit(f"Could not load {QML.name} for Dexter overlay")
    window = engine.rootObjects()[-1]
    if ring and not WAYLAND:
        # Without X11 compositing even a fully transparent pixel would cover the target.
        ellipse = QRegion.RegionType.Ellipse
        outer = QRegion(0, 0, window.width(), window.height(), ellipse)
        inner = QRegion(5, 5, window.width() - 10, window.height() - 10, ellipse)
        window.setMask(outer.subtracted(inner))
    return window


def place(window: QQuickWindow, screen, x: int, y: int) -> None:
    if window.screen() != screen:
        window.hide()
        window.setScreen(screen)
    if WAYLAND:
        offset = QPoint(x, y) - screen.geometry().topLeft()
        window.setProperty("offsets", QMargins(offset.x(), offset.y(), 0, 0))
        window.update()  # Layer-shell margins take effect on the next surface commit.
    else:
        window.setPosition(x, y)
    window.show()


class Indicator:
    def __init__(self, mode: str, channel: socket.socket) -> None:
        self.channel = channel
        self.engine = QQmlApplicationEngine()
        self.ring = None if mode == "badge" else create_window(self.engine, ring=True)
        self.badge = None if mode == "ring" else create_window(self.engine, ring=False)
        self.history = History()
        self.screen = None
        self.closing = False
        self.paused = False
        self.expiry = QTimer()
        self.expiry.setSingleShot(True)
        self.expiry.timeout.connect(self.refresh)
        self.ring_timer = QTimer()
        self.ring_timer.setSingleShot(True)
        self.ring_timer.timeout.connect(self.hide_ring)
        self.notifier = QSocketNotifier(channel.fileno(), QSocketNotifier.Type.Read)
        self.notifier.activated.connect(self.receive)

    def hide_ring(self) -> None:
        if self.ring is not None:
            self.ring.hide()

    def hide(self) -> None:
        self.hide_ring()
        if self.badge is not None:
            self.badge.hide()

    def refresh(self) -> None:
        now = time.monotonic()
        rows = self.history.rows(now)
        if not rows or self.paused or self.badge is None:
            self.expiry.stop()
            if self.badge is not None:
                self.badge.hide()
                self.badge.setProperty("notices", [])
            if self.closing:
                QGuiApplication.quit()
            return
        if self.screen not in QGuiApplication.screens():
            self.screen = QGuiApplication.primaryScreen()
        area = self.screen.availableGeometry()
        self.badge.setProperty("notices", rows)
        self.badge.setWidth(min(424, max(1, area.width() - 2 * MARGIN)))
        place(self.badge, self.screen, area.right() + 1 - self.badge.width() - MARGIN, area.top() + MARGIN)
        self.expiry.start(self.history.remaining_ms(now))

    def move_ring(self, x: int, y: int) -> None:
        self.ring_timer.stop()
        screen = QGuiApplication.screenAt(QPoint(x, y))
        if self.ring is None or screen is None or self.paused:
            self.hide_ring()
            return
        place(self.ring, screen, x - self.ring.width() // 2, y - self.ring.height() // 2)

    def receive(self) -> None:
        message = self.channel.recv(4096)
        if not message:
            self.notifier.setEnabled(False)
            self.hide_ring()
            self.closing = True
            self.refresh()
            return
        event, *args = json.loads(message)
        if event == "ring":
            self.move_ring(*args)
        elif event == "notice":
            model, title, detail, point = args
            if point is not None:
                self.screen = QGuiApplication.screenAt(QPoint(*point))
            self.paused = False
            self.history.add(time.monotonic(), title, detail, model=model)
            self.refresh()
        elif event == "finish":
            delay = round((args[0] - time.monotonic()) * 1000)
            if delay > 0:
                self.ring_timer.start(delay)
            else:
                self.hide_ring()
        elif event == "pause":
            self.paused = True
            self.hide()
        elif event == "clear":
            self.history = History()
            self.paused = False
            self.hide()
            self.refresh()


def main() -> int:
    os.environ["QT_QUICK_BACKEND"] = "software"
    os.environ["QT_QPA_PLATFORM"] = "wayland" if WAYLAND else "xcb"
    if WAYLAND:
        os.environ["QT_WAYLAND_SHELL_INTEGRATION"] = "layer-shell"
    app = QGuiApplication([])
    app.setQuitOnLastWindowClosed(False)
    app.setDesktopFileName("dexter-feedback")
    with socket.socket(fileno=0) as channel:
        ui = Indicator(sys.argv[1], channel)
        status = app.exec()
        ui.hide()
        return status


if __name__ == "__main__":
    raise SystemExit(main())
