from __future__ import annotations

import io
import subprocess
from pathlib import Path

import pytest
from PIL import Image

from dexter_wayland import frames as frames_mod
from dexter_wayland.frames import CommandFrameSource
from vla_protocol import Rect


def _stub_capture(monkeypatch: pytest.MonkeyPatch, results: list[tuple[int, int] | Exception]) -> list[list[str]]:
    seen_args: list[list[str]] = []

    def fake_run(args, **kwargs):
        seen_args.append(args)
        item = results.pop(0)
        if isinstance(item, Exception):
            raise item
        Image.new("RGB", item, (120, 40, 200)).save(Path(args[-1]), format="PNG")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(frames_mod.subprocess, "run", fake_run)
    monkeypatch.setattr(frames_mod.time, "sleep", lambda _s: None)
    return seen_args


def test_command_frame_source_crops_and_validates_geometry(monkeypatch: pytest.MonkeyPatch) -> None:
    seen = _stub_capture(monkeypatch, [(200, 100), (640, 480)])
    source = CommandFrameSource(command="spectacle -b -n -o {path}")
    source.start(Rect(100, 50, 200, 100))

    raw = source.newest(Rect(110, 60, 40, 30))
    assert seen[0][:-1] == ["spectacle", "-b", "-n", "-o"]
    with Image.open(io.BytesIO(raw)) as cropped:
        assert cropped.size == (40, 30)

    with pytest.raises(RuntimeError, match="does not match the display geometry"):
        source.newest(Rect(110, 60, 40, 30))


def test_capture_command_is_validated_before_any_frame() -> None:
    with pytest.raises(ValueError, match="invalid"):
        CommandFrameSource(command="spectacle -o '{path}")
    with pytest.raises(ValueError, match="must include"):
        CommandFrameSource(command="   ")


def test_command_frame_source_retries_partial_png_and_wraps_command_error(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[list[str]] = []

    def fake_run_partial(args, **kwargs):
        seen.append(args)
        path = Path(args[-1])
        if len(seen) == 1:
            path.write_bytes(b"not-a-png")
        else:
            Image.new("RGB", (64, 48), (10, 20, 30)).save(path, format="PNG")
        return subprocess.CompletedProcess(args, 0)

    monkeypatch.setattr(frames_mod.subprocess, "run", fake_run_partial)
    monkeypatch.setattr(frames_mod.time, "sleep", lambda _s: None)
    ticks = iter([0.0, 2.0, 2.0])
    monkeypatch.setattr(frames_mod.time, "monotonic", lambda: next(ticks, 10.0))

    source = CommandFrameSource(command="spectacle -o {path}")
    source.start(Rect(0, 0, 64, 48))
    assert len(source.newest(Rect(0, 0, 16, 16))) > 0
    assert len(seen) == 2

    err = subprocess.CalledProcessError(1, ["spectacle"])
    _stub_capture(monkeypatch, [err, err])
    with pytest.raises(RuntimeError, match="screenshot command 'spectacle' failed"):
        source.newest(Rect(0, 0, 16, 16))
