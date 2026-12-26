"""Planner that removes dead air and decides nothing else."""

from collections.abc import Iterable

from roughcut.intervals import Interval, merge, subtract
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex
from roughcut.schemas.edit_plan import EditPlan, Keep, Planner

NAME = "silence_baseline"
MIN_CUT_SECONDS = 0.2  # a shorter jump looks like a glitch
SHORT_PAUSE_SECONDS = 2.0  # a pause this short is cut even when the game is loud


def keep_ranges(
    mic_silences: Iterable[Interval], game_events: Iterable[Interval], duration: float, padding: float, min_cut: float = 0.0,
    short_pause: float = 0.0,
) -> list[Interval]:
    """Return the ranges that are not dead air, in seconds.

    Dead air is a silent mic with no game event. In silences up to short_pause, game events do not count.
    Each side that borders kept material gives up padding, while silence at the very start or end of the
    recording is removed up to the edge.
    """
    if padding < 0:
        raise ValueError("padding cannot be negative")
    inside = [(max(start, 0.0), min(end, duration)) for start, end in mic_silences]
    silences = merge(inside)
    short = [(start, end) for start, end in silences if round(end - start, 6) <= short_pause]
    cuts = []
    for start, end in subtract(silences, subtract(game_events, short)):
        start = start + padding if start > 0 else 0.0
        end = end - padding if end < duration else duration
        if round(end - start, 6) > min_cut:  # rounding hides float noise, which depends on the position
            cuts.append((start, end))
    return subtract([(0.0, duration)], cuts)


def draft_ranges(item: RecordingIndex, padding: float) -> list[Interval]:
    """What the draft keeps of one recording."""
    return keep_ranges(item.mic_silences, item.game_events, item.recording.duration, padding, MIN_CUT_SECONDS, SHORT_PAUSE_SECONDS)


def make_plan(index: ChunkIndex, padding: float) -> EditPlan:
    keep = [
        Keep(recording=item.recording.id, start=start, end=end, reason="not_dead_air")
        for item in index.recordings
        for start, end in draft_ranges(item, padding)
    ]
    return EditPlan(
        video_id=index.video_id, planner=Planner(name=NAME),
        recordings=[item.recording for item in index.recordings], keep=keep, padding=padding,
    )
