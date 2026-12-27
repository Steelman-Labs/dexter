import queue
from unittest.mock import Mock

import pytest

from vla_client.delivery import Delivery
from vla_client.session import Connection, ConnectionDropped
from vla_protocol import ObsMessage


def sample(frame, down=0.0, scroll=0.0, request=False):
    return ObsMessage("a", bytes([frame]), (0.0, 0.0, down, 0.0, scroll), frame, frame / 30, request)


def test_server_receives_latest_frame_after_stall(monkeypatch):
    clock = Mock()
    monkeypatch.setattr("vla_client.delivery.time", clock)
    outbound = queue.Queue()
    delivery = Delivery(outbound, 12)
    delivery.reset("a")
    for frame in range(6):
        clock.monotonic.return_value = sample(frame).t + 0.12 if frame else 0
        delivery.offer(sample(frame), 10)
        assert delivery.take(outbound.get_nowait(), 10) == sample(frame)
        if frame == 0:
            clock.monotonic.return_value = 0.12
            delivery.acknowledge("a", frame, 30)
    assert delivery.limit == len(delivery.sent) == 5
    for frame in range(6, 60):
        clock.monotonic.return_value = sample(frame).t + 0.12 if frame else 0
        delivery.offer(sample(frame, request=frame == 6), 10)
    assert outbound.qsize() == 1
    assert delivery.replaced == 53
    delivery.acknowledge("other", 1, 30)
    assert len(delivery.sent) == 5
    delivery.acknowledge("a", 1, 30)
    received = delivery.take(outbound.get_nowait(), 10)
    assert received == sample(59, request=True)
    clock.monotonic.return_value = 12
    with pytest.raises(TimeoutError):
        delivery.offer(sample(60), 10)


def test_mouse_events_remain_ordered_and_session_end_cancels_pending():
    outbound = queue.Queue()
    delivery = Delivery(outbound, 12)
    delivery.reset("a")
    events = [sample(1, down=1.0), sample(2), sample(3, scroll=1.0), sample(4, scroll=-1.0)]
    for event in events:
        delivery.offer(event, 10)
    delivery.offer(sample(5), 10)
    assert [delivery.take(outbound.get_nowait(), 10) for _ in events] == events
    delivery.reset("b")
    assert delivery.take(outbound.get_nowait(), 10) is None
    assert not delivery.sent


def test_window_follows_sustained_latency_increase(monkeypatch):
    clock = Mock()
    monkeypatch.setattr("vla_client.delivery.time", clock)
    outbound = queue.Queue()
    delivery = Delivery(outbound, 12)
    delivery.reset("a")
    for frame in range(13):
        clock.monotonic.return_value = frame
        delivery.offer(sample(frame), 10)
        delivery.take(outbound.get_nowait(), 10)
        clock.monotonic.return_value += 0.29 if frame else 0.01
        delivery.acknowledge("a", frame, 30)
        assert delivery.limit == (10 if frame == 12 else 2)


def test_input_buffer_exhaustion_is_visible():
    delivery = Delivery(queue.Queue(maxsize=1), 12)
    delivery.reset("a")
    delivery.offer(sample(0, down=1.0), 10)
    with pytest.raises(TimeoutError, match="mouse input"):
        delivery.offer(sample(1), 10)


@pytest.mark.parametrize("sender", [True, False])
def test_missing_receipt_allows_reconnect_from_either_thread(sender):
    closed = []
    connection = Connection("ws://localhost", None, None, lambda _, info: closed.append(info))
    connection.begin_session("a")
    connection.outbound.get_nowait()
    first = sample(0)
    connection.send_obs(b"jpeg", first.state, 0, 0.0, request=True)
    connection.delivery.take(connection.outbound.get_nowait(), 10)
    connection.delivery_timeout = 0
    if sender:
        connection.ws = Mock()
        connection.send_loop()
    else:
        with pytest.raises(ConnectionDropped):
            connection.send_obs(b"jpeg", first.state, 1, 1 / 30, request=False)
    assert len(closed) == 1
    assert closed[0].reconnects
    assert "acknowledge" in closed[0].reason
