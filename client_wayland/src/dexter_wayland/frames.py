"""Screenshot source for the Linux client, driven by an external capture command."""

from __future__ import annotations

import io
import shlex
import subprocess
import tempfile
from pathlib import Path

from PIL import Image

from dexter_wayland.desktop import capture_command
from vla_client.config import JPEG_QUALITY
from vla_protocol import Rect


class CommandFrameSource:
    """Runs a screenshot command and returns cropped JPEG frames.

    The command must write a PNG to the path given by ``{path}``. Defaults to
    Spectacle on Wayland and ImageMagick's ``import`` on X11. Both can be
    overridden with ``DEXTER_CAPTURE_COMMAND``.
    """

    def __init__(self, command: str | None = None, quality: int = JPEG_QUALITY) -> None:
        self.command = command or capture_command()
        self.quality = quality
        self.display: Rect | None = None

    def start(self, display: Rect) -> None:
        self.display = display

    def _grab(self) -> Image.Image:
        with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tmp:
            path = Path(tmp.name)
        try:
            args = shlex.split(self.command.format(path=str(path)))
            for attempt in range(2):
                subprocess.run(args, check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                try:
                    with Image.open(path) as image:
                        return image.convert("RGBA")
                except OSError:
                    if attempt:
                        raise
        finally:
            path.unlink(missing_ok=True)
        raise RuntimeError("the screenshot command wrote no image")

    def newest(self, rect: Rect) -> bytes:
        display = self.display
        if display is None:
            raise RuntimeError("the frame source is not started")
        image = self._grab()
        crop = image.crop(
            (
                rect.x - display.x,
                rect.y - display.y,
                rect.x - display.x + rect.w,
                rect.y - display.y + rect.h,
            )
        )
        buffer = io.BytesIO()
        crop.convert("RGB").save(buffer, format="JPEG", quality=self.quality)
        return buffer.getvalue()

    def check(self) -> None:
        # The capture command runs on demand in newest(), so there is no live
        # stream to check separately.
        return None

    def stop(self) -> None:
        return None

    def restarts(self) -> tuple:
        return ()
