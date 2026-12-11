import io
import subprocess

import pytest
from PIL import Image

from dexter_wayland import frames
from vla_protocol import Rect


def test_command_frame_source_retries_a_partial_png_and_crops_the_display(monkeypatch):
    attempts = 0
    paths = []

    def capture(args, **kwargs):
        nonlocal attempts
        attempts += 1
        path = args[-1]
        paths.append(path)
        assert kwargs["timeout"] == frames.CAPTURE_TIMEOUT_S
        if attempts == 1:
            with open(path, "wb") as output:
                output.write(b"partial PNG")
        else:
            Image.new("RGB", (20, 10), "red").save(path, format="PNG")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(frames.subprocess, "run", capture)
    monkeypatch.setattr(frames, "PNG_READY_TIMEOUT_S", 0)
    source = frames.CommandFrameSource("fake-capture {path}", quality=100)
    source.start(Rect(0, 0, 20, 10))

    jpeg = source.newest(Rect(5, 2, 10, 5))
    with Image.open(io.BytesIO(jpeg)) as image:
        assert image.size == (10, 5)
        assert image.getpixel((5, 2))[0] > 200
    assert attempts == 2
    assert paths[0] != paths[1]


def test_command_frame_source_rejects_capture_geometry_mismatch(monkeypatch):
    def capture(args, **_kwargs):
        Image.new("RGB", (20, 10), "red").save(args[-1], format="PNG")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(frames.subprocess, "run", capture)
    source = frames.CommandFrameSource("fake-capture {path}")
    source.start(Rect(0, 0, 19, 10))

    with pytest.raises(RuntimeError, match="does not match the display geometry"):
        source.newest(Rect(0, 0, 19, 10))


def test_command_frame_source_waits_for_the_capture_png_to_finish(monkeypatch):
    attempts = 0
    captured_path = None

    def capture(args, **_kwargs):
        nonlocal attempts, captured_path
        attempts += 1
        captured_path = args[-1]
        with open(captured_path, "wb") as output:
            output.write(b"partial PNG")
        return subprocess.CompletedProcess(args, 0)

    def finish_capture(_seconds):
        Image.new("RGB", (20, 10), "blue").save(captured_path, format="PNG")

    monkeypatch.setattr(frames.subprocess, "run", capture)
    monkeypatch.setattr(frames.time, "sleep", finish_capture)
    source = frames.CommandFrameSource("fake-capture {path}")
    source.start(Rect(0, 0, 20, 10))

    assert source.newest(Rect(0, 0, 20, 10))
    assert attempts == 1


def test_command_frame_check_is_a_noop(monkeypatch):
    source = frames.CommandFrameSource("fake-capture {path}")

    def unexpected_capture(*_args, **_kwargs):
        raise AssertionError("check must not capture a frame")

    monkeypatch.setattr(frames.subprocess, "run", unexpected_capture)

    assert source.check() is None
    assert source.restarts() == ()
