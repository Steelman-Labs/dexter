import pytest

from vla_protocol import messages as thin


def test_an_instruction_defaults_the_epoch_to_zero():
    message = thin.InstructionMessage("s-1", "Click the red button", 12)
    assert message.epoch == 0


def test_an_instruction_round_trips_its_epoch():
    message = thin.InstructionMessage("s-1", "Click the red button", 12, epoch=3)
    assert thin.decode(thin.encode(message)) == message


def test_a_cancelled_message_round_trips():
    message = thin.CancelledMessage("s-1", 12, 3)
    assert thin.decode(thin.encode(message)) == message


def test_a_cancelled_message_requires_a_session_id():
    with pytest.raises(ValueError, match="session"):
        thin.CancelledMessage.from_map({"frame_id": 12, "epoch": 3})
