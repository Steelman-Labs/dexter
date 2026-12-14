"""Screenshot source for the Linux client, driven by an external capture command."""

from __future__ import annotations

import io
import shlex
import subprocess
import tempfile
import time
from pathlib import Path

from PIL import Image

from dexter_wayland.desktop import capture_command
from vla_client.config import JPEG_QUALITY
from vla_protocol import Rect

CAPTURE_TIMEOUT_S = 10
PNG_READY_TIMEOUT_S = 1.0


class CommandFrameSource:
    """Runs a screenshot command and returns cropped JPEG frames.

    The command must write a PNG to the path given by ``{path}``. Defaults to
    Spectacle on Wayland and ImageMagick's ``import`` on X11. Both can be
    overridden with ``DEXTER_CAPTURE_COMMAND``.
    """

    def __init__(self, command: str | None = None) -> None:
        self.command = command or capture_command()
        try:
            self.args_template = shlex.split(self.command)
        except ValueError as error:
            raise ValueError(f"DEXTER_CAPTURE_COMMAND is invalid: {error}") from error
        if not self.args_template or self.args_template[0] == "{path}" or "{path}" not in self.command:
            raise ValueError("DEXTER_CAPTURE_COMMAND must include {path} and a command name")
        self.display: Rect | None = None

    def start(self, display: Rect) -> None:
        self.display = display

    def _grab(self) -> Image.Image:
        for attempt in range(2):
            with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
                path = Path(tmp.name)
            try:
                args = [part.replace("{path}", str(path)) for part in self.args_template]
                try:
                    subprocess.run(
                        args,
                        check=True,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        timeout=CAPTURE_TIMEOUT_S,
                    )
                except (OSError, subprocess.SubprocessError) as error:
                    if attempt:
                        raise RuntimeError(f"the screenshot command {args[0]!r} failed: {error}") from error
                    continue
                deadline = time.monotonic() + PNG_READY_TIMEOUT_S
                while True:
                    try:
                        with Image.open(path) as image:
                            image.load()
                            return image.convert("RGBA")
                    except OSError:
                        if time.monotonic() >= deadline:
                            if attempt:
                                raise RuntimeError("the screenshot command did not write a readable PNG") from None
                            break
                        time.sleep(0.05)
            finally:
                path.unlink(missing_ok=True)
        raise RuntimeError("the screenshot command wrote no image")

    def newest(self, rect: Rect) -> bytes:
        display = self.display
        if display is None:
            raise RuntimeError("the frame source is not started")
        image = self._grab()
        if image.size != (display.w, display.h):
            raise RuntimeError(
                f"capture size {image.width}x{image.height} does not match the display geometry "
                f"{display.w}x{display.h}; set DEXTER_DISPLAY to the capture pixel geometry"
            )
        crop = image.crop(
            (
                rect.x - display.x,
                rect.y - display.y,
                rect.x - display.x + rect.w,
                rect.y - display.y + rect.h,
            )
        )
        buffer = io.BytesIO()
        crop.convert("RGB").save(buffer, format="JPEG", quality=JPEG_QUALITY)
        return buffer.getvalue()

    def check(self) -> None:
        # Capture runs on demand in newest(), so there is no live stream to check.
        return None

    def stop(self) -> None:
        return None

    def restarts(self) -> tuple:
        return ()
