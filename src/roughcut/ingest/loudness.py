"""Find quiet and loud moments in one audio track."""

from math import ceil

import numpy as np

from roughcut.intervals import Interval, merge
from roughcut.media.audio import SAMPLE_RATE

WINDOW = SAMPLE_RATE // 100  # 10 ms
WINDOW_SECONDS = WINDOW / SAMPLE_RATE
WINDOWS_PER_BLOCK = 100_000
FLOOR_DB = -100.0

MAX_CLICK_SECONDS = 0.05  # a lone key press does not end a silence
MIN_QUIET_SECONDS = 0.1  # shorter dips happen inside words

EVENT_SMOOTHING_SECONDS = 0.3
EVENT_JOIN_SECONDS = 0.5
QUIETEST_TYPICAL_DB = -60.0  # keeps faint noise on a silent track from counting as an event
QUIETEST_EVENT_DB = -45.0

SOUND_RANGE_DB = 40.0  # below its loudest moment, a sound effect cannot be heard next to a voice
QUIETEST_SOUND_DB = -60.0
SOUND_APART_SECONDS = 0.7  # a longer silence means that another sound begins
SOUND_MARGINS = 0.02, 0.05  # seconds kept before and after a sound


def measure_levels(samples: np.ndarray, duration: float) -> np.ndarray:
    """Loudness of every 10 ms in dB below full scale. Audio that ends before the video counts as silence."""
    levels = []
    for first in range(0, len(samples), WINDOW * WINDOWS_PER_BLOCK):
        block = np.asarray(samples[first:first + WINDOW * WINDOWS_PER_BLOCK], dtype=np.float32) / 32768
        block = np.pad(block, (0, -len(block) % WINDOW))
        levels.append(np.sqrt(np.mean(block.reshape(-1, WINDOW) ** 2, axis=1)))
    missing = ceil(duration / WINDOW_SECONDS) - sum(map(len, levels))
    levels.append(np.zeros(max(missing, 0), dtype=np.float32))
    return 20 * np.log10(np.maximum(np.concatenate(levels), 10 ** (FLOOR_DB / 20)))


def find_silences(levels: np.ndarray, threshold_db: float) -> list[Interval]:
    """Ranges below the threshold. Clicks shorter than 50 ms with silence on both sides are ignored."""
    quiet = [(start, end) for start, end in _ranges(levels < threshold_db) if end - start >= MIN_QUIET_SECONDS]
    return merge(quiet, gap=MAX_CLICK_SECONDS + WINDOW_SECONDS / 2)


def find_events(levels: np.ndarray, above_typical_db: float, silence_db: float = -np.inf) -> list[Interval]:
    """Ranges clearly louder than the track usually is, not counting what is quieter than silence_db."""
    sounding = levels[levels >= silence_db]
    if not len(sounding):
        return []
    width = round(EVENT_SMOOTHING_SECONDS / WINDOW_SECONDS)
    power = np.convolve(10 ** (levels / 10), np.ones(width) / width, mode="full")[width // 2:][:len(levels)]
    typical = max(float(np.median(sounding)), QUIETEST_TYPICAL_DB)
    threshold = max(typical + above_typical_db, QUIETEST_EVENT_DB)
    return merge(_ranges(10 * np.log10(np.maximum(power, 1e-12)) > threshold), gap=EVENT_JOIN_SECONDS)


def find_sounds(levels: np.ndarray) -> list[Interval]:
    """The separate sounds in the file of a sound effect, without the silence around them. Empty when it is all silent."""
    if not len(levels):
        return []
    sounds = merge(_ranges(levels > max(float(levels.max()) - SOUND_RANGE_DB, QUIETEST_SOUND_DB)), gap=SOUND_APART_SECONDS)
    before, after = SOUND_MARGINS
    return [(round(max(start - before, 0.0), 3), round(min(end + after, len(levels) * WINDOW_SECONDS), 3)) for start, end in sounds]


def _ranges(mask: np.ndarray) -> list[Interval]:
    edges = np.flatnonzero(np.diff(np.concatenate(([False], mask, [False])).astype(np.int8)))
    return [(float(start * WINDOW_SECONDS), float(end * WINDOW_SECONDS)) for start, end in edges.reshape(-1, 2)]
