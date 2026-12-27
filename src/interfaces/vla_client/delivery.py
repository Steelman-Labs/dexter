import logging
import math
import queue
import threading
import time
from collections import deque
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
        self.samples: deque[float] = deque(maxlen=ceiling)
        self.limit = ceiling
        self.replaced = 0

    def reset(self, session: str | None) -> None:
        with self.changed:
            self.session = session
            self.sent.clear()
            self.latest = None
            self.buttons = (0.0, 0.0)
            self.samples.clear()
            self.limit = self.ceiling
            self.replaced = 0
            self.changed.notify_all()

    def remaining(self, timeout: float) -> float:
        with self.changed:
            if not self.sent:
                return timeout
            left = timeout - (time.monotonic() - next(iter(self.sent.values())))
            if left <= 0:
                raise TimeoutError("server did not acknowledge the oldest frame")
            return left

    def offer(self, message: ObsMessage, timeout: float) -> int | None:
        with self.changed:
            if message.session_id != self.session:
                raise RuntimeError("observation outside active session")
            self.remaining(timeout)
            buttons = message.state[2], message.state[3]
            event = buttons != self.buttons or message.state[4] != 0
            replaced = self.enqueue(message, event=event)
            self.buttons = buttons
            if event:
                self.latest = None
            return replaced

    def enqueue(self, message: ObsMessage, *, event: bool) -> int | None:
        now = time.monotonic()
        if self.latest is None:
            pending = Pending(message, now)
            try:
                self.outbound.put_nowait(pending)
            except queue.Full:
                if event:
                    raise TimeoutError("mouse input exceeded the delivery buffer") from None
                raise
            self.latest = pending
            return None
        previous = self.latest.message
        self.latest.message = replace(message, request=True) if previous.request else message
        self.latest.captured = now
        self.replaced += 1
        log.debug("replaced frames=%d newest=%d", self.replaced, message.frame_id)
        return previous.frame_id

    def take(self, pending: Pending, timeout: float) -> ObsMessage | None:
        with self.changed:
            while pending.message.session_id == self.session:
                left = self.remaining(timeout)
                if len(self.sent) < self.limit:
                    if pending is self.latest:
                        self.latest = None
                    now = time.monotonic()
                    frame = pending.message.frame_id
                    self.sent[frame] = now
                    log.debug("frame=%d queued_ms=%.1f", frame, (now - pending.captured) * 1000)
                    return pending.message
                self.changed.wait(left)
            return None

    def acknowledge(self, session: str, frame: int, hz: int) -> None:
        with self.changed:
            if session != self.session:
                return
            started = self.sent.pop(frame, None)
            if started is None:
                return
            elapsed = time.monotonic() - started
            self.samples.append(elapsed)
            self.limit = min(self.ceiling, math.ceil(min(self.samples) * hz) + 1)
            log.debug("frame=%d acknowledgement_ms=%.1f", frame, elapsed * 1000)
            self.changed.notify_all()
