import numpy as np
import pytest

from roughcut.ingest import loudness
from roughcut.ingest.loudness import find_events, find_silences, find_sounds, measure_levels

QUIET, LOUD = -100.0, -20.0


def track(*parts: tuple[float, float]) -> np.ndarray:
    """Loudness values from (seconds, level) parts."""
    return np.repeat([level for _, level in parts], [round(seconds * 100) for seconds, _ in parts]) if parts else np.zeros(0)


def rounded(ranges) -> list[tuple[float, float]]:
    return [(round(start, 2), round(end, 2)) for start, end in ranges]


def test_levels_of_known_samples():
    samples = np.repeat(np.array([32767, 16384, 0], dtype=np.int16), loudness.WINDOW)
    assert measure_levels(samples, 0.03) == pytest.approx([0, -6.02, -100], abs=0.01)


@pytest.mark.parametrize(("sample_count", "duration", "windows"), [
    (0, 1.0, 100),
    (0, 0.0, 0),
    (loudness.WINDOW * 50, 1.0, 100),
    (loudness.WINDOW * 50 + 1, 0.5, 51),
    (loudness.WINDOW * 200, 1.0, 200),
])
def test_audio_shorter_than_the_video_counts_as_silence(sample_count, duration, windows):
    levels = measure_levels(np.full(sample_count, 8000, dtype=np.int16), duration)
    assert len(levels) == windows
    assert np.all(levels[-(-sample_count // loudness.WINDOW):] == loudness.FLOOR_DB)


def test_block_size_does_not_change_the_levels(monkeypatch):
    samples = np.random.default_rng(1).integers(-9000, 9000, loudness.WINDOW * 10 + 7).astype(np.int16)
    whole = measure_levels(samples, 0.2)
    monkeypatch.setattr(loudness, "WINDOWS_PER_BLOCK", 3)
    assert measure_levels(samples, 0.2) == pytest.approx(whole)


@pytest.mark.parametrize(("levels", "expected"), [
    pytest.param(track(), [], id="empty"),
    pytest.param(track((1, QUIET)), [(0, 1)], id="digital silence"),
    pytest.param(track((1, -30)), [], id="constant noise"),
    pytest.param(track((1, -42)), [], id="noise exactly at the threshold"),
    pytest.param(track((0.5, QUIET), (0.05, LOUD), (0.5, QUIET)), [(0, 1.05)], id="50 ms click"),
    pytest.param(track((0.5, QUIET), (0.06, LOUD), (0.5, QUIET)), [(0, 0.5), (0.56, 1.06)], id="60 ms sound"),
    pytest.param(track((0.05, LOUD), (0.5, QUIET)), [(0.05, 0.55)], id="click without silence before it"),
    pytest.param(track((1, LOUD), (0.09, QUIET), (1, LOUD)), [], id="dip inside a word"),
    pytest.param(track((1, LOUD), (0.1, QUIET), (1, LOUD)), [(1, 1.1)], id="shortest silence"),
])
def test_find_silences(levels, expected):
    assert rounded(find_silences(levels, -42)) == expected


@pytest.mark.parametrize(("levels", "expected"), [
    pytest.param(track(), [], id="empty"),
    pytest.param(track((0.1, LOUD)), [], id="shorter than the smoothing"),
    pytest.param(track((10, QUIET)), [], id="silent game"),
    pytest.param(track((10, -5)), [], id="constantly loud game"),
    pytest.param(track((5, QUIET), (1, LOUD), (5, QUIET)), [(4.85, 6.15)], id="one event on a silent track"),
    pytest.param(track((5, QUIET), (1, -50), (5, QUIET)), [], id="faint sound on a silent track"),
    pytest.param(track((5, -30), (1, -10), (5, -30)), [(4.88, 6.12)], id="event above steady game noise"),
    pytest.param(track((5, -30), (1, -23), (5, -30)), [], id="only slightly louder"),
    pytest.param(track((5, QUIET), (1, LOUD), (0.7, QUIET), (1, LOUD), (5, QUIET)), [(4.85, 7.85)], id="close events join"),
    pytest.param(track((1, LOUD), (5, QUIET), (1, LOUD)), [(0, 1.15), (5.85, 7)], id="events at both edges"),
])
def test_find_events(levels, expected):
    found = find_events(levels, 9)
    assert len(found) == len(expected)
    # Smoothing spreads an event by up to 150 ms, so allow two 10 ms steps.
    assert np.array(found).ravel() == pytest.approx(np.array(expected).ravel(), abs=0.021)


def test_voice_peaks_compare_with_speech_and_not_with_silence():
    """Short calm lines with long pauses, and one scream. Without the limit every line is a peak."""
    levels = track((10, QUIET), (2, -30), (10, QUIET), (1, -10), (2, -30), (10, QUIET))
    assert len(find_events(levels, 9)) == 2
    assert find_events(levels, 9, -42) == [pytest.approx((21.88, 23.12), abs=0.021)]
    assert find_events(track((5, QUIET)), 9, -42) == []


@pytest.mark.parametrize(("levels", "expected"), [
    pytest.param(track(), [], id="empty"),
    pytest.param(track((1, QUIET)), [], id="digital silence"),
    pytest.param(track((1, -61)), [], id="too quiet to hear"),
    pytest.param(track((1, LOUD)), [(0, 1)], id="no silence"),
    pytest.param(track((1, QUIET), (0.5, LOUD), (1, QUIET)), [(0.98, 1.55)], id="silence around it"),
    pytest.param(track((0.5, LOUD), (0.7, QUIET), (0.5, LOUD)), [(0, 1.7)], id="short pause"),
    pytest.param(track((0.5, LOUD), (0.71, QUIET), (0.5, LOUD)), [(0, 0.55), (1.19, 1.71)], id="two sounds"),
    pytest.param(track((0.5, LOUD), (2, -59)), [(0, 2.5)], id="long echo"),
    pytest.param(track((0.5, LOUD), (2, -60)), [(0, 0.55)], id="echo that ends"),
    pytest.param(track((1, QUIET), (0.01, LOUD), (1, QUIET)), [(0.98, 1.06)], id="click"),
])
def test_find_sounds(levels, expected):
    assert find_sounds(levels) == expected
