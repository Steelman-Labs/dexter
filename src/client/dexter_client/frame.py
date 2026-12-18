import io
import math
from collections.abc import Callable
from dataclasses import dataclass, field

from PIL import Image

from dexter_client.errors import StaleFrame
from vla_client.screen import JPEG_QUALITY, ScreenPoint
from vla_protocol import Rect


@dataclass(frozen=True)
class ImageLimits:
    shown_side: int
    max_side: int
    max_tokens: int
    token_side: int
    max_width: int | None = None


@dataclass(frozen=True)
class Frame:
    jpeg: bytes = field(repr=False)
    rect: Rect
    width: int
    height: int
    alive: Callable[[], bool] = field(repr=False, compare=False)

    def point(self, x: int, y: int) -> ScreenPoint:
        if not self.alive():
            raise StaleFrame
        if not (0 <= x < self.width and 0 <= y < self.height):
            raise ValueError(f"({x}, {y}) is outside the frame, which is {self.width}x{self.height} pixels")
        return ScreenPoint(
            self.rect.x + min(round(x * self.rect.w / self.width), self.rect.w - 1),
            self.rect.y + min(round(y * self.rect.h / self.height), self.rect.h - 1),
        )

    def covers(self, point: ScreenPoint) -> bool:
        rect = self.rect
        return rect.x <= point.x < rect.x + rect.w and rect.y <= point.y < rect.y + rect.h

    def pixel(self, point: ScreenPoint) -> tuple[int, int]:
        if not self.alive():
            raise StaleFrame
        if not self.covers(point):
            raise ValueError(
                f"({point.x}, {point.y}) is outside the frame, which shows {self.rect.w}x{self.rect.h} at "
                f"({self.rect.x}, {self.rect.y})"
            )
        return (
            min(round((point.x - self.rect.x) * self.width / self.rect.w), self.width - 1),
            min(round((point.y - self.rect.y) * self.height / self.rect.h), self.height - 1),
        )


def fits_limits(limits: ImageLimits, width: int, height: int) -> bool:
    tiles_w = math.ceil(width / limits.token_side)
    tiles_h = math.ceil(height / limits.token_side)
    return max(tiles_w, tiles_h) * limits.token_side <= limits.max_side and tiles_w * tiles_h <= limits.max_tokens


def largest_fitting(limits: ImageLimits, width: int, height: int) -> tuple[int, int]:
    if height > width:
        tall_h, tall_w = largest_fitting(limits, height, width)
        return tall_w, tall_h
    aspect = width / height
    low, high = 1, width
    while low + 1 < high:
        middle = (low + high) // 2
        if fits_limits(limits, middle, max(round(middle / aspect), 1)):
            low = middle
        else:
            high = middle
    return low, max(round(low / aspect), 1)


def shown_size(limits: ImageLimits, width: int, height: int) -> tuple[int, int]:
    long_side = max(width, height)
    if long_side < limits.shown_side:
        factor = limits.shown_side / long_side
        return round(width * factor), round(height * factor)
    if fits_limits(limits, width, height):
        return width, height
    return largest_fitting(limits, width, height)


def make_frame(jpeg: bytes, rect: Rect, limits: ImageLimits | None, alive: Callable[[], bool]) -> Frame:
    image = Image.open(io.BytesIO(jpeg))
    if limits is None:
        return Frame(jpeg, rect, image.width, image.height, alive)
    size = shown_size(limits, image.width, image.height)
    if limits.max_width is not None and size[0] > limits.max_width:
        if limits.max_width < 1:
            raise ValueError("max_width must be positive")
        size = limits.max_width, max(1, round(image.height * limits.max_width / image.width))
    if size == image.size:
        return Frame(jpeg, rect, image.width, image.height, alive)
    buffer = io.BytesIO()
    image.resize(size, Image.Resampling.LANCZOS).save(buffer, format="JPEG", quality=JPEG_QUALITY)
    return Frame(buffer.getvalue(), rect, size[0], size[1], alive)
