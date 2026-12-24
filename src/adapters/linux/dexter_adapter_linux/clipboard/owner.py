"""Own a temporary selection, then serve the original bytes until the next copy.

Run in a separate process so the restored clipboard survives Dexter's exit.
Only the new text and status messages cross the pipes to the parent.
"""

import json
import os
import select
import selectors
import sys
import time

MAX_SNAPSHOT_BYTES = 32 * 1024 * 1024
SNAPSHOT_TIMEOUT_S = 6.0
CHUNK_SIZE = 65536


class ClipboardError(Exception):
    """A fixed diagnostic that never includes data from the Wayland peer."""


def reply(status: str) -> None:
    try:
        os.write(sys.stdout.fileno(), (status + "\n").encode())
    except BrokenPipeError:
        return  # Still restore the selection when the parent goes away.


def read_offer(display, offer, mime: str, budget: int, deadline: float) -> bytes:
    read_fd, write_fd = os.pipe()
    try:
        try:
            offer.receive(mime, write_fd)
            display.flush()
        finally:
            os.close(write_fd)
        data = bytearray()
        while time.monotonic() < deadline:
            ready, _, _ = select.select([read_fd, sys.stdin], [], [], max(0, deadline - time.monotonic()))
            if sys.stdin in ready or not ready:
                break
            block = os.read(read_fd, min(CHUNK_SIZE, budget - len(data) + 1))
            if not block:
                return bytes(data)
            data.extend(block)
            if len(data) > budget:
                raise ClipboardError("the clipboard exceeds the 32 MiB snapshot limit")
        raise ClipboardError("clipboard transfer timed out or was cancelled")
    finally:
        os.close(read_fd)


def write_chunk(loop: selectors.BaseSelector, key: selectors.SelectorKey) -> int | None:
    data, requested_at = key.data
    try:
        count = os.write(key.fd, data[:CHUNK_SIZE])
    except BlockingIOError:
        return None
    except OSError:
        count = 0  # Reader closed the pipe.
    if count and count < len(data):
        loop.modify(key.fd, selectors.EVENT_WRITE, (data[count:], requested_at))
        return None
    loop.unregister(key.fd)
    os.close(key.fd)
    return requested_at if count == len(data) else None


class Owner:
    def __init__(self, display, loop: selectors.BaseSelector, manager_type, seat_type) -> None:
        self.display = display
        self.loop = loop
        self.finished = False
        self.source = None
        self.selection = None
        self.received_selection = False
        self.offers = {}
        # PyWayland resolves new offer objects through the live registry.
        # Its global registry table holds only weak references.
        self.registry = display.get_registry()
        names = {}
        self.registry.dispatcher["global"] = lambda _, name, iface, version: names.setdefault(iface, []).append(name)
        self.sync()
        managers = names.get(manager_type.name, [])
        seats = names.get(seat_type.name, [])
        if not managers or len(seats) != 1:
            raise ClipboardError("unavailable: Wayland clipboard typing requires ext-data-control-v1 and one seat")
        self.manager = self.registry.bind(managers[0], manager_type, 1)
        self.seat = self.registry.bind(seats[0], seat_type, 1)
        self.device = self.manager.get_data_device(self.seat)
        self.device.dispatcher["data_offer"] = self.offered
        self.device.dispatcher["selection"] = self.selected
        self.device.dispatcher["primary_selection"] = self.discard_primary
        self.device.dispatcher["finished"] = self.finish
        self.sync()
        if not self.received_selection:
            raise ClipboardError("the compositor did not report the initial clipboard selection")

    def sync(self) -> None:
        if self.display.roundtrip() < 0 or self.finished:
            raise RuntimeError("Wayland clipboard disconnected")

    def offered(self, _, offer) -> None:
        self.offers[offer] = []
        offer.dispatcher["offer"] = lambda obj, mime: self.offers[obj].append(mime)

    def discard_primary(self, _, offer) -> None:
        if offer is not None:
            self.offers.pop(offer, None)
            offer.destroy()

    def selected(self, _, offer) -> None:
        self.received_selection = True
        if self.selection is not None and self.selection is not offer:
            self.offers.pop(self.selection, None)
            self.selection.destroy()
        self.selection = offer

    def finish(self, _) -> None:
        self.finished = True

    def snapshot(self) -> dict[str, bytes]:
        original = self.selection
        saved = {}
        budget = MAX_SNAPSHOT_BYTES
        deadline = time.monotonic() + SNAPSHOT_TIMEOUT_S
        if original is not None:
            if not self.offers.get(original):
                raise ClipboardError("the current clipboard advertises no readable formats")
            for mime in dict.fromkeys(self.offers[original]):
                saved[mime] = read_offer(self.display, original, mime, budget, deadline)
                budget -= len(saved[mime])
        return saved

    def cancelled(self, source) -> None:
        if self.source is source:
            self.source = None
        source.destroy()

    def set_selection(self, payloads: dict[str, bytes]) -> None:
        def send(_, mime, fd):
            payload = payloads.get(mime)
            if not payload:
                os.close(fd)
                return
            os.set_blocking(fd, False)
            self.loop.register(fd, selectors.EVENT_WRITE, (memoryview(payload), time.monotonic_ns()))

        self.source = None
        if payloads:
            self.source = self.manager.create_data_source()
            self.source.dispatcher["send"] = send
            self.source.dispatcher["cancelled"] = self.cancelled
            for mime in payloads:
                self.source.offer(mime)
        self.device.set_selection(self.source)  # NULL restores an initially empty clipboard.
        self.sync()

    def restore(self, saved: dict[str, bytes]) -> None:
        self.sync()  # Drain source.cancelled before deciding who owns the clipboard.
        if self.source is None:
            reply("changed")
            return
        self.set_selection(saved)
        reply("restored")

    def serve(self) -> None:
        original = self.selection
        saved = self.snapshot()
        reply("saved")
        request = sys.stdin.buffer.readline()
        if not request:
            return  # Cancelled during preparation, before any clipboard change.
        text = json.loads(request).encode()
        del request
        self.sync()
        if self.selection is not original or select.select([sys.stdin], [], [], 0)[0]:
            raise ClipboardError("the clipboard changed or the paste was cancelled during the snapshot")
        self.set_selection({"text/plain;charset=utf-8": text, "text/plain": text})
        del text
        if self.source is None:
            raise ClipboardError("the clipboard changed before the paste")
        self.loop.register(self.display.get_fd(), selectors.EVENT_READ, "display")
        self.loop.register(sys.stdin.fileno(), selectors.EVENT_READ, "parent")
        reply("ready")
        waiting = True
        while not self.finished and (waiting or self.source is not None):
            for key, _ in self.loop.select():
                if key.data == "display":
                    self.display.dispatch(block=True)
                    self.display.flush()
                elif key.data == "parent":
                    self.loop.unregister(key.fd)
                    waiting = False
                    self.restore(saved)
                else:
                    requested_at = write_chunk(self.loop, key)
                    if waiting and requested_at is not None:
                        reply(f"sent {requested_at}")


if __name__ == "__main__":
    try:
        from pywayland.client import Display
        from pywayland.protocol.ext_data_control_v1 import ExtDataControlManagerV1
        from pywayland.protocol.wayland import WlSeat
    except (ImportError, OSError):
        reply("unavailable: Wayland clipboard typing requires PyWayland with ext-data-control-v1. Install dexter-adapter-linux[clipboard].")
    else:
        connected = False
        try:
            with Display() as connection, selectors.DefaultSelector() as selector:
                connected = True
                Owner(connection, selector, ExtDataControlManagerV1, WlSeat).serve()
        except ClipboardError as error:
            reply(str(error))
        except (OSError, RuntimeError, ValueError):
            reply("Wayland clipboard connection failed" if connected else "unavailable: cannot connect to Wayland")
