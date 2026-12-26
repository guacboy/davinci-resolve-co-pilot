import random

import pytest

from roughcut.intervals import merge
from roughcut.planners.silence_baseline import keep_ranges, make_plan
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex

PADDING = 0.15


@pytest.mark.parametrize(("silences", "events", "expected"), [
    pytest.param([], [], [(0, 10)], id="no silence"),
    pytest.param([], [(1, 2)], [(0, 10)], id="event only"),
    pytest.param([(0, 10)], [], [], id="all silent"),
    pytest.param([(4, 6)], [], [(0, 4.15), (5.85, 10)], id="silence in the middle"),
    pytest.param([(0, 2)], [], [(1.85, 10)], id="silence at the start"),
    pytest.param([(8, 10)], [], [(0, 8.15)], id="silence at the end"),
    pytest.param([(9, 12), (-1, 2)], [], [(1.85, 9.15)], id="unsorted and outside the recording"),
    pytest.param([(11, 12), (-3, -1)], [], [(0, 10)], id="entirely outside"),
    pytest.param([(5, 7), (4, 6)], [], [(0, 4.15), (6.85, 10)], id="overlapping silences"),
    pytest.param([(6, 4)], [], [(0, 10)], id="reversed silence"),
    pytest.param([(4, 8)], [(3, 5)], [(0, 5.15), (7.85, 10)], id="event over the start of a silence"),
    pytest.param([(4, 8)], [(8, 9)], [(0, 4.15), (7.85, 10)], id="event touching a silence"),
    pytest.param([(4, 8)], [(4, 8)], [(0, 10)], id="event covers the silence"),
    pytest.param([(4, 8)], [(5.5, 6.5)], [(0, 4.15), (5.35, 6.65), (7.85, 10)], id="event inside a silence"),
    pytest.param([(0, 10)], [(4, 5)], [(3.85, 5.15)], id="only an event is kept"),
    pytest.param([(0, 5)], [(-1, 1)], [(0, 1.15), (4.85, 10)], id="event at the recording start"),
    pytest.param([(4, 4.25)], [], [(0, 10)], id="shorter than twice the padding"),
    pytest.param([(0, 0.1)], [], [(0, 10)], id="shorter than the padding at the start"),
])
def test_keep_ranges(silences, events, expected):
    kept = keep_ranges(silences, events, 10, PADDING)
    assert kept == [pytest.approx(pair) for pair in expected]


@pytest.mark.parametrize(("silences", "events", "expected"), [
    pytest.param([(4, 6)], [(4.5, 5)], [(0, 4.15), (5.85, 10)], id="exactly the limit"),
    pytest.param([(4, 6.01)], [(4.5, 5)], [(0, 4.15), (4.35, 5.15), (5.86, 10)], id="just over the limit"),
    pytest.param([(4, 5)], [(3, 7)], [(0, 4.15), (4.85, 10)], id="event on both sides"),
    pytest.param([(3, 4), (5, 9)], [(3.5, 6)], [(0, 3.15), (3.85, 6.15), (8.85, 10)], id="event from a short into a long silence"),
    pytest.param([(3, 4.5), (4.5, 6)], [(4, 5)], [(0, 3.15), (3.85, 5.15), (5.85, 10)], id="touching silences are one long one"),
    pytest.param([(3, 4.5), (4.6, 6)], [(4, 5)], [(0, 3.15), (4.35, 4.75), (5.85, 10)], id="silences with a sound between"),
    pytest.param([(0, 1.5)], [(0, 1)], [(1.35, 10)], id="start of the recording"),
    pytest.param([(8.5, 12)], [(9, 10)], [(0, 8.65)], id="end of the recording"),
])
def test_loud_game_does_not_keep_a_short_pause(silences, events, expected):
    kept = keep_ranges(silences, events, 10, PADDING, short_pause=2.0)
    assert kept == [pytest.approx(pair) for pair in expected]


@pytest.mark.parametrize("window", [200, 202, 206, 207])
def test_short_pause_limit_is_the_same_everywhere(window):
    """Times are multiples of 10 ms with float noise, like the ones the loudness measurement returns."""
    start, end = window * 0.01, (window + 200) * 0.01
    kept = keep_ranges([(start, end)], [(start + 0.8, start + 1.2)], 100, PADDING, short_pause=2.0)
    assert kept == [pytest.approx((0, start + 0.15)), pytest.approx((end - 0.15, 100))]


def test_odd_arguments():
    assert keep_ranges([(0, 1)], [], 0, PADDING) == []
    assert keep_ranges([(4, 6)], [], 10, 0) == [(0, 4), (6, 10)]
    with pytest.raises(ValueError, match="padding"):
        keep_ranges([], [], 10, -0.1)


@pytest.mark.parametrize("short_pause", [0.0, 2.0])
def test_random_input_never_loses_sound(short_pause):
    source = random.Random(7)
    for _ in range(300):
        silences, events = (
            [(start, start + source.uniform(0, 3)) for start in (source.uniform(-2, 11) for _ in range(source.randrange(6)))]
            for _ in range(2)
        )
        kept = keep_ranges(silences, events, 10, PADDING, short_pause=short_pause)
        inside = merge((max(start, 0), min(end, 10)) for start, end in silences)
        long = [(start, end) for start, end in inside if end - start > short_pause]
        edges = [edge for pair in kept for edge in pair]
        assert edges == sorted(set(edges)), "ranges must be sorted, apart and not empty"
        assert all(0 <= edge <= 10 for edge in edges)
        for moment in (step / 50 for step in range(501)):
            silent = any(start < moment < end for start, end in merge(silences))
            in_long = any(start < moment < end for start, end in long)
            event = any(start < moment < end for start, end in events)
            if event and in_long or not silent:
                assert any(start <= moment <= end for start, end in kept), (moment, silences, events)


def plan_for(recording, silences) -> list[tuple[float, float]]:
    item = RecordingIndex(recording=recording, mic_silences=silences, voice_peaks=[], game_events=[], segments=[])
    plan = make_plan(ChunkIndex(video_id="v", recordings=[item]), PADDING)
    assert {keep.recording for keep in plan.keep} <= {recording.id}
    return [(keep.start, keep.end) for keep in plan.keep]


@pytest.mark.parametrize("start", [1.0, 4.0, 7.0])
def test_plan_ignores_a_cut_of_exactly_200_ms(new_recording, start):
    """A 0.5 s silence minus padding leaves 0.2 s, wherever in the recording it is."""
    assert plan_for(new_recording(), [(start, start + 0.5)]) == [(0, 10)]


def test_plan_makes_a_longer_cut(new_recording):
    assert plan_for(new_recording(), [(4, 4.6)]) == [pytest.approx((0, 4.15)), pytest.approx((4.45, 10))]
