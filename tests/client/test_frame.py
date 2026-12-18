import io

import pytest
from PIL import Image

from dexter_client.errors import StaleFrame
from dexter_client.frame import Frame, ImageLimits, fits_limits, make_frame, shown_size
from tests.client.fake_thin import jpeg_of
from vla_client.screen import ScreenPoint
from vla_protocol import Rect

LIMITS = ImageLimits(shown_side=1280, max_side=2576, max_tokens=4784, token_side=28)
DISPLAY = Rect(0, 0, 1512, 982)


def live() -> bool:
    return True


def test_a_frame_pixel_maps_to_its_screen_point_on_a_resized_crop_with_a_nonzero_origin():
    frame = Frame(b"", Rect(100, 50, 600, 400), 1280, 853, live)
    assert ScreenPoint(100, 50) == frame.point(0, 0)
    assert ScreenPoint(400, 250) == frame.point(640, 426)
    assert ScreenPoint(699, 449) == frame.point(1279, 852)


@pytest.mark.parametrize(("x", "y"), [(1280, 10), (10, 853), (-1, 0), (0, -1)])
def test_a_point_outside_the_frame_is_refused(x, y):
    with pytest.raises(ValueError, match="1280x853 pixels"):
        Frame(b"", Rect(100, 50, 600, 400), 1280, 853, live).point(x, y)


def test_a_frame_of_a_session_that_ended_refuses_points():
    alive = [True]
    frame = Frame(b"", DISPLAY, 100, 100, lambda: alive[0])
    frame.point(1, 1)
    alive[0] = False
    with pytest.raises(StaleFrame, match="earlier session"):
        frame.point(1, 1)


def test_a_frame_compares_by_its_picture_and_place_only():
    assert Frame(b"a", DISPLAY, 1, 1, live) == Frame(b"a", DISPLAY, 1, 1, lambda: False)


def test_without_limits_the_frame_keeps_the_captured_size():
    frame = make_frame(jpeg_of(600, 400), Rect(10, 20, 600, 400), None, live)
    assert (frame.width, frame.height) == (600, 400)
    assert frame.rect == Rect(10, 20, 600, 400)
    assert Image.open(io.BytesIO(frame.jpeg)).size == (600, 400)


def test_a_small_crop_grows_to_the_shown_side():
    frame = make_frame(jpeg_of(600, 400), Rect(10, 20, 600, 400), LIMITS, live)
    assert (frame.width, frame.height) == (1280, round(400 * 1280 / 600))
    assert Image.open(io.BytesIO(frame.jpeg)).size == (frame.width, frame.height)


def test_frames_fit_the_image_limits():
    assert (1280, 512) == shown_size(LIMITS, 100, 40)
    assert (DISPLAY.w, DISPLAY.h) == shown_size(LIMITS, DISPLAY.w, DISPLAY.h)
    wide = shown_size(LIMITS, 3008, 1692)
    assert wide[0] <= LIMITS.max_side
    assert fits_limits(LIMITS, *wide)
    assert not fits_limits(LIMITS, wide[0] + 28, wide[1] + 28)
    assert shown_size(LIMITS, 1692, 3008) == wide[::-1]
    frame = make_frame(jpeg_of(3008, 1692), Rect(0, 0, 3008, 1692), LIMITS, live)
    assert (2576, 1449) == Image.open(io.BytesIO(frame.jpeg)).size
    assert (frame.width, frame.height) == (2576, 1449)


def test_on_an_enlarged_frame_every_screen_point_comes_back_from_its_pixel():
    frame = Frame(b"", Rect(100, 50, 600, 400), 1280, 853, live)
    for x in range(100, 700, 7):
        for y in range(50, 450, 7):
            assert frame.point(*frame.pixel(ScreenPoint(x, y))) == ScreenPoint(x, y)


def test_on_a_shrunk_frame_every_pixel_comes_back_from_its_screen_point():
    frame = Frame(b"", DISPLAY, 756, 491, live)
    for x in range(0, 756, 5):
        for y in range(0, 491, 5):
            assert frame.pixel(frame.point(x, y)) == (x, y)


@pytest.mark.parametrize("point", [ScreenPoint(99, 60), ScreenPoint(700, 60), ScreenPoint(150, 450), ScreenPoint(150, 49)])
def test_a_screen_point_outside_the_frame_has_no_pixel(point):
    frame = Frame(b"", Rect(100, 50, 600, 400), 1280, 853, live)
    assert not frame.covers(point)
    with pytest.raises(ValueError, match="outside the frame"):
        frame.pixel(point)
