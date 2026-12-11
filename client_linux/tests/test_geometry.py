"""Pure-computation tests for `dexter_client_linux.geometry` (no desktop needed)."""
from __future__ import annotations

import math
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT / "src", ROOT.parent / "interfaces" / "src"):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

import pytest
from vla_protocol import Rect

from dexter_client_linux.geometry import Geometry, Output, best_output, outputs_from, union_rects

SCALES = [1.0, 1.25, 1.5, 2.0]


def half_up(value: float) -> int:
    """The rounding geometry.py uses (round half up, unlike Python's banker's round)."""
    return math.floor(value + 0.5)


def single_output(scale: float, w: int = 1920, h: int = 1080) -> Geometry:
    return Geometry([Output(name="DP-1", x=0, y=0, w=w, h=h, scale=scale)])


def test_outputs_from_parses_kwin_reply():
    report = {
        "outputs": [
            {"name": "DP-1", "x": 0, "y": 0, "w": 1920, "h": 1080, "scale": 1.0},
            {"name": "HDMI-A-1", "x": 1920, "y": 0, "w": 2560, "h": 1440, "scale": 1.25},
        ],
        "virtual": {"w": 4480, "h": 1440},
    }
    outputs = outputs_from(report)
    assert [output.name for output in outputs] == ["DP-1", "HDMI-A-1"]
    assert outputs[1].x == 1920 and outputs[1].w == 2560
    assert outputs[1].scale == pytest.approx(1.25)


def test_outputs_from_tolerates_missing_or_zero_scale():
    outputs = outputs_from({"outputs": [
        {"name": "DP-1", "x": 0, "y": 0, "w": 1920, "h": 1080},
        {"name": "DP-2", "x": 1920, "y": 0, "w": 1920, "h": 1080, "scale": 0},
        {"name": "DP-3", "x": 3840, "y": 0, "w": 1920, "h": 1080, "scale": "bogus"},
    ]})
    assert [output.scale for output in outputs] == [1.0, 1.0, 1.0]


@pytest.mark.parametrize("scale", SCALES)
def test_logical_to_physical_is_a_multiplication_without_origin(scale):
    geometry = single_output(scale)
    rect = Rect(x=100, y=50, w=400, h=300)
    physical = geometry.logical_to_physical(rect)
    assert physical == Rect(
        x=half_up(100 * scale),
        y=half_up(50 * scale),
        w=half_up(500 * scale) - half_up(100 * scale),
        h=half_up(350 * scale) - half_up(50 * scale),
    )


@pytest.mark.parametrize("scale", SCALES)
def test_physical_to_logical_round_trips_for_integer_rects(scale):
    geometry = single_output(scale)
    rect = Rect(x=101, y=51, w=401, h=301)
    physical = geometry.logical_to_physical(rect)
    assert geometry.physical_to_logical(physical) == rect


def test_crop_plan_round_trips_and_reports_scale():
    for scale in SCALES:
        geometry = single_output(scale)
        for rect in (Rect(x=0, y=0, w=1920, h=1080), Rect(x=13, y=7, w=333, h=222)):
            crop, used = geometry.crop_plan(rect)
            assert used == pytest.approx(scale)
            assert geometry.physical_to_logical(crop) == rect
            assert crop.w > 0 and crop.h > 0


def test_crop_plan_on_second_monitor():
    geometry = Geometry([
        Output(name="DP-1", x=0, y=0, w=1920, h=1080, scale=1.0),
        Output(name="DP-2", x=1920, y=0, w=1920, h=1080, scale=1.5),
    ])
    crop, used = geometry.crop_plan(Rect(x=2000, y=100, w=400, h=300))
    assert used == pytest.approx(1.5)
    assert crop == Rect(x=3000, y=150, w=600, h=450)


def test_rect_on_a_seam_uses_the_best_covering_output():
    geometry = Geometry([
        Output(name="DP-1", x=0, y=0, w=1920, h=1080, scale=1.0),
        Output(name="DP-2", x=1920, y=0, w=1920, h=1080, scale=2.0),
    ])
    left_heavy = Rect(x=1800, y=0, w=200, h=100)
    right_heavy = Rect(x=1900, y=0, w=200, h=100)
    assert geometry.output_for(left_heavy).name == "DP-1"
    assert geometry.output_for(right_heavy).name == "DP-2"
    assert geometry.scale_for(left_heavy) == pytest.approx(1.0)
    assert geometry.scale_for(right_heavy) == pytest.approx(2.0)
    assert geometry.scales_for(right_heavy) == (1.0, 2.0)


def test_uniform_scale_is_none_on_a_mixed_desktop():
    mixed = Geometry([
        Output(name="A", x=0, y=0, w=1920, h=1080, scale=1.0),
        Output(name="B", x=1920, y=0, w=1920, h=1080, scale=2.0),
    ])
    assert mixed.uniform_scale() is None
    assert single_output(1.25).uniform_scale() == pytest.approx(1.25)


def test_negative_origin_monitor_maps_relative_to_the_frame():
    geometry = Geometry([
        Output(name="left", x=-1920, y=0, w=1920, h=1080, scale=1.5),
        Output(name="main", x=0, y=0, w=1920, h=1080, scale=1.5),
    ])
    assert geometry.virtual == Rect(x=-1920, y=0, w=3840, h=1080)
    left_rect = Rect(x=-1920, y=0, w=100, h=100)
    assert geometry.logical_to_physical(left_rect) == Rect(x=0, y=0, w=150, h=150)
    assert geometry.physical_to_logical(Rect(x=0, y=0, w=150, h=150)) == left_rect
    assert geometry.output_at((-1000, 100)).name == "left"
    assert geometry.output_at((1000, 100)).name == "main"


def test_monitor_above_the_primary_one_gets_negative_y():
    geometry = Geometry([
        Output(name="top", x=0, y=-1080, w=1920, h=1080, scale=2.0),
        Output(name="main", x=0, y=0, w=1920, h=1080, scale=2.0),
    ])
    assert geometry.virtual == Rect(x=0, y=-1080, w=1920, h=2160)
    assert geometry.logical_to_physical(Rect(x=10, y=-1080, w=100, h=100)) == Rect(
        x=20, y=0, w=200, h=200)
    assert geometry.click_point((10, -5000)) == (10, -1080)


def test_from_report_keeps_the_negative_origin():
    geometry = Geometry.from_report({
        "outputs": [
            {"name": "left", "x": -1920, "y": 0, "w": 1920, "h": 1080, "scale": 1.0},
            {"name": "main", "x": 0, "y": 0, "w": 1920, "h": 1080, "scale": 1.0},
        ],
        "virtual": {"w": 3840, "h": 1080},
    })
    assert geometry.virtual == Rect(x=-1920, y=0, w=3840, h=1080)
    assert geometry.crop_plan(Rect(x=-1920, y=0, w=1920, h=1080))[0] == Rect(
        x=0, y=0, w=1920, h=1080)


def test_click_point_clamps_to_the_virtual_desktop():
    geometry = single_output(1.25)
    assert geometry.click_point((500, 400)) == (500, 400)
    assert geometry.click_point((-10, -5)) == (0, 0)
    assert geometry.click_point((5000, 5000)) == (1919, 1079)


def test_output_contains_uses_half_open_bounds():
    geometry = single_output(1.0)
    output = geometry.outputs[0]
    assert geometry.contains(output, (0, 0))
    assert geometry.contains(output, (1919, 1079))
    assert not geometry.contains(output, (1920, 0))
    assert geometry.output_at((1920, 0)) is None


def test_best_output_picks_nearest_when_nothing_overlaps():
    outputs = [
        Output(name="left", x=0, y=0, w=1920, h=1080),
        Output(name="right", x=1920, y=0, w=1920, h=1080),
    ]
    assert best_output(outputs, Rect(x=2150, y=10, w=10, h=10)).name == "right"
    assert best_output(outputs, Rect(x=-5000, y=10, w=10, h=10)).name == "left"


def test_best_output_keeps_the_first_on_a_tie():
    outputs = [
        Output(name="first", x=0, y=0, w=1920, h=1080),
        Output(name="second", x=1920, y=0, w=1920, h=1080),
    ]
    assert best_output(outputs, Rect(x=1820, y=0, w=200, h=100)).name == "first"


def test_best_output_rejects_an_empty_list():
    with pytest.raises(ValueError):
        best_output([], Rect(x=0, y=0, w=1, h=1))


def test_geometry_needs_an_output_or_a_virtual_rect():
    with pytest.raises(ValueError):
        Geometry([])
    geometry = Geometry([], virtual=Rect(x=0, y=0, w=100, h=100))
    assert geometry.virtual == Rect(x=0, y=0, w=100, h=100)
    assert geometry.scale_for(Rect(x=1, y=1, w=2, h=2)) == 1.0


def test_union_rects_covers_negative_coordinates():
    assert union_rects([Rect(x=-100, y=-50, w=100, h=50), Rect(x=0, y=0, w=10, h=10)]) == Rect(
        x=-100, y=-50, w=110, h=60)