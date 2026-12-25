from fractions import Fraction

import pytest

from roughcut.intervals import merge, subtract
from roughcut.timebase import STANDARD_RATES, frame_to_seconds, rate_name, seconds_to_frame, snap_rate

NTSC_60 = Fraction(60000, 1001)
THREE_HOURS = 3 * 3600


@pytest.mark.parametrize("rate", [*STANDARD_RATES, Fraction(15), Fraction(144), Fraction(120000, 1001)], ids=str)
def test_every_frame_survives_a_round_trip(rate):
    last = 4 * 3600 * 120
    for frame in (*range(2000), *range(0, last, 997), last, -1):
        assert seconds_to_frame(frame_to_seconds(frame, rate), rate) == frame


@pytest.mark.parametrize(("seconds", "rate", "frame"), [
    (0, Fraction(60), 0),
    (THREE_HOURS, Fraction(60), 648000),
    (THREE_HOURS, NTSC_60, 647353),  # 647 frames fewer than at 60
    (0.25, Fraction(2), 1),  # exact halves go up, below zero too
    (0.75, Fraction(2), 2),
    (-0.25, Fraction(2), 0),
    (0.2499, Fraction(2), 0),
    (-1, Fraction(60), -60),
])
def test_seconds_to_frame(seconds, rate, frame):
    assert seconds_to_frame(seconds, rate) == frame


@pytest.mark.parametrize(("measured", "expected"), [
    (Fraction(19001, 317), NTSC_60),
    (NTSC_60, NTSC_60),
    (Fraction(60), Fraction(60)),
    (Fraction(2997, 100), Fraction(30000, 1001)),
    (Fraction(23976, 1000), Fraction(24000, 1001)),
    (Fraction(144), Fraction(144)),
    (Fraction(15), Fraction(15)),
    (Fraction(5998, 100), Fraction(5998, 100)),
])
def test_snap_rate(measured, expected):
    assert snap_rate(measured) == expected


@pytest.mark.parametrize(("rate", "name"), [
    (Fraction(60), "60"), (NTSC_60, "59.94"), (Fraction(24000, 1001), "23.976"), (Fraction(30000, 1001), "29.97"),
    (Fraction(100), "100"), (Fraction(120), "120"),
])
def test_rate_name(rate, name):
    assert rate_name(rate) == name


@pytest.mark.parametrize(("ranges", "gap", "expected"), [
    ([], 0, []),
    ([(3, 4), (1, 2)], 0, [(1, 2), (3, 4)]),
    ([(1, 2), (2, 3)], 0, [(1, 3)]),
    ([(1, 9), (2, 3)], 0, [(1, 9)]),
    ([(1, 2), (3, 4), (6, 7)], 1, [(1, 4), (6, 7)]),
    ([(1, 1), (5, 4)], 0, []),
])
def test_merge(ranges, gap, expected):
    assert merge(ranges, gap) == expected


@pytest.mark.parametrize(("ranges", "holes", "expected"), [
    ([(0, 10)], [], [(0, 10)]),
    ([(0, 10)], [(0, 10)], []),
    ([(0, 10)], [(-5, 2), (8, 20)], [(2, 8)]),
    ([(0, 10)], [(6, 7), (2, 3), (2.5, 4)], [(0, 2), (4, 6), (7, 10)]),
    ([(0, 4), (6, 10)], [(3, 7)], [(0, 3), (7, 10)]),
    ([(0, 2), (4, 6)], [(2, 4)], [(0, 2), (4, 6)]),
])
def test_subtract(ranges, holes, expected):
    assert subtract(ranges, holes) == expected
