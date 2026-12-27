from contextlib import contextmanager

import pytest
import websockets

from tests.server.support import jpeg
from tests.server.test_serve import open_client
from tests.server.thin_client import CONFIG, DISPLAY, NATIVE
from vla_protocol import messages as thin
from vla_protocol.config import CLOSE_REFUSED

POINT = (0.5, 0.25)
TEXT = "where is the submit button"


@contextmanager
def pointing_client(running):
    with open_client(running.url) as client:
        client.send(CONFIG)
        client.receive(thin.ServerConfigMessage)
        capture = client.view(NATIVE, DISPLAY).capture
        yield client, capture


def point_request(capture, frame_id=11):
    return thin.PointingRequestMessage(frame_id=frame_id, jpeg=jpeg(hw=(capture.h, capture.w)), text=TEXT)


def test_a_pointing_request_answers_the_pointer(runner, running):
    with pointing_client(running) as (client, capture):
        client.send(point_request(capture, frame_id=11))
        reply = client.receive(thin.PointingReplyMessage)
    assert reply.frame_id == 11
    assert reply.point == pytest.approx(POINT)
    assert reply.inference_ms >= 0.0
    assert len(runner.fires) == 2
    assert all(len(fire.states[-1]) == 5 for fire in runner.fires)
    assert runner.fires[0].states[-1][:2] == pytest.approx((0.5, 0.5))
    assert runner.fires[1].states[-1][:2] == pytest.approx(POINT)
    assert runner.fires[0].task.endswith(TEXT)


def test_a_pointing_request_reads_the_same_frame_twice(runner, running):
    with pointing_client(running) as (client, capture):
        client.send(point_request(capture, frame_id=3))
        client.receive(thin.PointingReplyMessage)
    assert len(runner.fires[0].jpegs) == len(runner.fires[1].jpegs) == 2
    assert runner.fires[0].jpegs[0] == runner.fires[1].jpegs[0]


def test_a_pointing_request_without_a_view_is_refused_and_stays_connected(runner, running):
    with open_client(running.url) as client:
        client.send(CONFIG)
        client.receive(thin.ServerConfigMessage)
        client.send(thin.PointingRequestMessage(frame_id=5, jpeg=jpeg(), text=TEXT))
        refused = client.receive(thin.PointingRefusedMessage)
        client.send(thin.PointingRequestMessage(frame_id=6, jpeg=jpeg(), text=TEXT))
        refused_again = client.receive(thin.PointingRefusedMessage)
    assert refused.frame_id == 5
    assert "view" in refused.reason
    assert refused_again.frame_id == 6


def test_a_pointing_request_with_a_mismatched_frame_is_refused(runner, running):
    with pointing_client(running) as (client, _):
        client.send(thin.PointingRequestMessage(frame_id=5, jpeg=jpeg(), text=TEXT))
        refused = client.receive(thin.PointingRefusedMessage)
    assert refused.frame_id == 5


def test_a_pointing_request_with_blank_text_closes_as_refused(runner, running):
    with pointing_client(running) as (client, capture):
        client.send(thin.PointingRequestMessage(frame_id=5, jpeg=jpeg(hw=(capture.h, capture.w)), text="   "))
        with pytest.raises(websockets.ConnectionClosed) as caught:
            client.receive()
    assert caught.value.rcvd.code == CLOSE_REFUSED
