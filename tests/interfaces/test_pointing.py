import pytest

from vla_protocol import messages as thin


def test_a_pointing_request_round_trips():
    message = thin.PointingRequestMessage(frame_id=7, jpeg=b"jpeg-bytes", text="the submit button")
    assert thin.decode(thin.encode(message)) == message


def test_a_pointing_request_requires_a_jpeg():
    with pytest.raises(ValueError, match="carries JPEG"):
        thin.PointingRequestMessage.from_map({"frame_id": 7, "text": "the submit button"})


def test_a_pointing_request_requires_text():
    with pytest.raises(ValueError, match="blank"):
        thin.PointingRequestMessage.from_map({"frame_id": 7, "frame": b"jpeg-bytes", "text": "  "})


def test_a_pointing_reply_round_trips():
    message = thin.PointingReplyMessage(frame_id=7, point=(0.25, 0.75), inference_ms=12.5)
    assert thin.decode(thin.encode(message)) == message


def test_a_pointing_reply_requires_a_two_value_point():
    with pytest.raises(ValueError, match="2 values"):
        thin.PointingReplyMessage.from_map({"frame_id": 7, "point": [0.25], "inference_ms": 1.0})


def test_a_pointing_refused_round_trips():
    message = thin.PointingRefusedMessage(frame_id=7, reason="a pointing request needs a view the server has set")
    assert thin.decode(thin.encode(message)) == message
