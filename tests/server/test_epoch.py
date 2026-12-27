import time

from tests.server.support import jpeg
from tests.server.test_serve import open_client
from tests.server.thin_client import STILL
from vla_protocol import messages as thin

FIRE_WAIT_S = 5.0


def wait_for_fire(runner, count=1):
    deadline = time.monotonic() + FIRE_WAIT_S
    while len(runner.fires) < count:
        assert time.monotonic() < deadline, "the fire never started"
        time.sleep(0.01)


def receive_answer(client):
    while True:
        message = client.receive()
        if isinstance(message, (thin.CancelledMessage, thin.ActionsMessage)):
            return message


def test_a_newer_epoch_cancels_the_decode_in_flight(runner, running):
    with open_client(running.url) as client:
        capture = client.ready()
        client.send(thin.InstructionMessage("s1", "Click Save", 0))
        runner.go.clear()
        client.send(thin.ObsMessage("s1", jpeg(0, (capture.h, capture.w)), STILL, 0, 0.0, True))
        wait_for_fire(runner, count=2)
        client.send(thin.InstructionMessage("s1", "Click Away", 1, epoch=1))
        runner.go.set()
        answer = receive_answer(client)
    assert isinstance(answer, thin.CancelledMessage)
    assert (answer.session_id, answer.epoch) == ("s1", 1)


def test_a_same_epoch_does_not_cancel(runner, running):
    with open_client(running.url) as client:
        capture = client.ready()
        client.send(thin.InstructionMessage("s1", "Click Save", 0))
        client.send(thin.ObsMessage("s1", jpeg(0, (capture.h, capture.w)), STILL, 0, 0.0, True))
        answer = receive_answer(client)
    assert isinstance(answer, thin.ActionsMessage)


def test_an_older_epoch_is_ignored(runner, running):
    with open_client(running.url) as client:
        capture = client.ready()
        client.send(thin.InstructionMessage("s1", "Click Save", 0, epoch=3))
        runner.go.clear()
        client.send(thin.ObsMessage("s1", jpeg(0, (capture.h, capture.w)), STILL, 0, 0.0, True))
        wait_for_fire(runner, count=2)
        client.send(thin.InstructionMessage("s1", "Click Away", 1, epoch=2))
        runner.go.set()
        answer = receive_answer(client)
    assert isinstance(answer, thin.ActionsMessage)


def test_no_actions_arrive_after_a_cancel(runner, running):
    with open_client(running.url) as client:
        capture = client.ready()
        client.send(thin.InstructionMessage("s1", "Click Save", 0))
        runner.go.clear()
        client.send(thin.ObsMessage("s1", jpeg(0, (capture.h, capture.w)), STILL, 0, 0.0, True))
        wait_for_fire(runner, count=2)
        client.send(thin.InstructionMessage("s1", "Click Away", 1, epoch=1))
        runner.go.set()
        assert isinstance(receive_answer(client), thin.CancelledMessage)
        client.send(thin.ObsMessage("s1", jpeg(1, (capture.h, capture.w)), STILL, 1, 1 / 30, True))
        assert isinstance(receive_answer(client), thin.ActionsMessage)
