"""Measure speech and sound events of a finished video."""

import numpy as np

from roughcut.ingest.loudness import WINDOW_SECONDS, find_silences
from roughcut.intervals import Interval, merge, subtract
from roughcut.schemas.chunk_index import Word

SHORTEST_PAUSE_SECONDS = 0.25  # shorter gaps are part of normal speech
LONGEST_PAUSE_SECONDS = 10.0  # longer ones are scenes without speech
BELOW_VOICE_DB = 20.0  # this much quieter than the words is a pause
SHORTEST_SPEECH_SECONDS = 0.1

EVENT_RISE_DB = 10.0  # this much louder than the second before
EVENT_MIN_DB = -40.0
EVENT_MEMORY_SECONDS = 1.0
EVENT_SMOOTHING_SECONDS = 0.05
EVENT_GAP_SECONDS = 0.3  # a sound that wavers counts once
AT_CUT_SECONDS = 0.25
LEAK_DB = 10.0  # voices leak into the other audio, but stay this much quieter there


def measure_speech(words: list[Word], voice: np.ndarray, duration: float) -> dict[str, float | None]:
    """Voice holds the loudness of the separated voice."""
    spoken = _spoken_ranges(words, voice)
    if not spoken:
        return {"speech_share": 0.0}
    speaking = sum(end - start for start, end in spoken)
    # The speech model can invent words in silence.
    said = sum(
        any(word.start < end + SHORTEST_PAUSE_SECONDS and word.end > start - SHORTEST_PAUSE_SECONDS for start, end in spoken)
        for word in words
    )
    pauses = [later[0] - earlier[1] for earlier, later in zip(spoken, spoken[1:])]
    pauses = [pause for pause in pauses if pause <= LONGEST_PAUSE_SECONDS]
    return {
        "speech_share": round(speaking / duration, 3),
        "words_per_minute": round(said / speaking * 60, 1),
        "first_word_seconds": round(spoken[0][0], 2),
        "pause_seconds_median": round(float(np.median(pauses)), 2) if pauses else None,
        "pause_seconds_long": round(float(np.percentile(pauses, 90)), 2) if pauses else None,
    }


def _spoken_ranges(words: list[Word], voice: np.ndarray) -> list[Interval]:
    """The speech model stretches words into pauses, so loudness decides where they begin and end."""
    ranges = merge([(word.start, word.end) for word in words], gap=SHORTEST_PAUSE_SECONDS)
    heard = [voice[round(start / WINDOW_SECONDS):round(end / WINDOW_SECONDS)] for start, end in ranges]
    if not sum(map(len, heard)):
        return []
    quiet = find_silences(voice, float(np.median(np.concatenate(heard))) - BELOW_VOICE_DB)
    spoken = subtract(ranges, [(start, end) for start, end in quiet if end - start >= SHORTEST_PAUSE_SECONDS])
    return [(start, end) for start, end in spoken if end - start >= SHORTEST_SPEECH_SECONDS]


def measure_events(levels: np.ndarray, voice: np.ndarray, changes: list[float], duration: float) -> dict[str, float | None]:
    """Sounds that start suddenly, in the audio without voices. Changes are the times of cuts and zooms."""
    starts = [start for start in find_sound_starts(levels) if not _is_leak(levels, voice, start)]
    at_changes = sum(any(abs(start - change) <= AT_CUT_SECONDS for change in changes) for start in starts)
    return {
        "sound_events_per_minute": round(len(starts) / duration * 60, 2),
        "sound_events_at_cuts": round(at_changes / len(starts), 3) if starts else None,
    }


def _is_leak(levels: np.ndarray, voice: np.ndarray, start: float) -> bool:
    first = round(start / WINDOW_SECONDS)
    after = slice(first, first + round(EVENT_GAP_SECONDS / WINDOW_SECONDS))
    return bool(levels[after].max() < voice[after].max() - LEAK_DB)


def find_sound_starts(levels: np.ndarray) -> list[float]:
    width = round(EVENT_SMOOTHING_SECONDS / WINDOW_SECONDS)
    memory = round(EVENT_MEMORY_SECONDS / WINDOW_SECONDS)
    if len(levels) < width:
        return []
    # Each value covers the windows that follow it, so a start is found where it happens.
    power = np.convolve(10 ** (levels / 10), np.ones(width) / width, mode="full")[width - 1:]
    smooth = 10 * np.log10(np.maximum(power, 1e-10))
    before = np.lib.stride_tricks.sliding_window_view(np.concatenate((np.full(memory, smooth[0]), smooth[:-1])), memory)
    loud = (smooth > np.median(before, axis=1) + EVENT_RISE_DB) & (smooth > EVENT_MIN_DB)
    edges = np.flatnonzero(np.diff(np.concatenate(([False], loud, [False])).astype(np.int8))).reshape(-1, 2)
    ranges: list[Interval] = [(float(start * WINDOW_SECONDS), float(end * WINDOW_SECONDS)) for start, end in edges]
    return [start for start, _ in merge(ranges, gap=EVENT_GAP_SECONDS)]
