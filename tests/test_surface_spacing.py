import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from universal_pattern_generator import check_min_spacing


def test_spacing_check_detects_too_close_points():
    placements = [
        ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0),
        ((2.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0),
        ((4.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0),
    ]
    violates, distance = check_min_spacing(placements, 3.0)
    assert violates is True
    assert distance == 2.0


def test_spacing_check_passes_when_points_are_far_enough():
    placements = [
        ((0.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0),
        ((4.0, 0.0, 0.0), (0.0, 0.0, 1.0), 1.0),
    ]
    violates, distance = check_min_spacing(placements, 3.0)
    assert violates is False
    assert distance is None
