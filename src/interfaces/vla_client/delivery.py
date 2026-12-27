import logging
import math
import queue
import threading
import time
from dataclasses import dataclass, replace

from vla_protocol import ObsMessage

log = logging.getLogger(__name__)


@dataclass
class Pending:
    message: ObsMessage
    captured: float


class Delivery:
    def __init__(self, outbound: queue.Queue, ceiling: int):
        self.outbound = outbound
        self.ceiling = ceiling
        self.changed = threading.Condition()
        self.session: str | None = None
        self.sent: dict[int, float] = {}
        self.latest: Pending | None = None
        self.buttons = (0.0, 0.0)
        self.minimum = math.inf
        self.limit = ceiling
        self.replaced = 0

    def reset(self, session: str | None) -> None:
        with self.changed:
            self.session = session
            self.sent.clear()
            self.latest = None
            self.buttons = (0.0, 0.0)
            self.minimum = math.inf
            self.limit = self.ceiling
            self.replaced = 0
            self.changed.notify_all()

    def offer(self, message: ObsMessage, timeout: float) -> None:
        with self.changed:
            if message.session_id != self.session:
                raise RuntimeError("observation outside active session")
            now = time.monotonic()
            if self.sent and now - next(iter(self.sent.values())) >= timeout:
                raise TimeoutError("server did not acknowledge the oldest frame")
            buttons = message.state[2:4]
            event = buttons != self.buttons or message.state[4] != 0
            if self.latest is not None:
                if self.latest.message.request:
                    message = replace(message, request=True)
                self.latest.message = message
                self.latest.captured = now
                self.replaced += 1
                log.debug("replaced frames=%d newest=%d", self.replaced, message.frame_id)
            else:
                pending = Pending(message, now)
                self.outbound.put_nowait(pending)
                self.latest = pending
            self.buttons = buttons
            if event:
                self.latest = None

    def take(self, pending: Pending) -> ObsMessage | None:
        with self.changed:
            while pending.message.session_id == self.session:
                if len(self.sent) < self.limit:
                    if pending is self.latest:
                        self.latest = None
                    now = time.monotonic()
                    frame = pending.message.frame_id
                    self.sent[frame] = now
                    log.debug("frame=%d queued_ms=%.1f", frame, (now - pending.captured) * 1000)
                    return pending.message
                self.changed.wait()
            return None

    def acknowledge(self, session: str, frame: int, hz: int) -> None:
        with self.changed:
            if session != self.session:
                return
            started = self.sent.pop(frame, None)
            if started is None:
                return
            elapsed = time.monotonic() - started
            self.minimum = min(self.minimum, elapsed)
            self.limit = min(self.ceiling, math.ceil(self.minimum * hz) + 1)
            log.debug("frame=%d acknowledgement_ms=%.1f", frame, elapsed * 1000)
            self.changed.notify_all()
