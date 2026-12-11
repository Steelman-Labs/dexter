import io
import subprocess

from PIL import Image

from dexter_wayland import frames
from vla_protocol import Rect


def test_command_frame_source_retries_a_partial_png_and_crops_the_display(monkeypatch):
    attempts = 0

    def capture(args, **kwargs):
        nonlocal attempts
        attempts += 1
        path = args[-1]
        if attempts == 1:
            with open(path, "wb") as output:
                output.write(b"partial PNG")
        else:
            Image.new("RGB", (20, 10), "red").save(path, format="PNG")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(frames.subprocess, "run", capture)
    source = frames.CommandFrameSource("fake-capture {path}", quality=100)
    source.start(Rect(0, 0, 20, 10))

    jpeg = source.newest(Rect(5, 2, 10, 5))
    with Image.open(io.BytesIO(jpeg)) as image:
        assert image.size == (10, 5)
        assert image.getpixel((5, 2))[0] > 200
    assert attempts == 2


def test_command_frame_check_is_a_noop(monkeypatch):
    source = frames.CommandFrameSource("fake-capture {path}")

    def unexpected_capture(*_args, **_kwargs):
        raise AssertionError("check must not capture a frame")

    monkeypatch.setattr(frames.subprocess, "run", unexpected_capture)

    assert source.check() is None
    assert source.restarts() == ()
