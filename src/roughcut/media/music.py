"""Listen to a piece of music before it is placed."""

from pathlib import Path

import numpy as np

from roughcut.errors import RecordingError
from roughcut.ingest.loudness import FLOOR_DB, WINDOW, find_sounds, measure_levels
from roughcut.media.audio import SAMPLE_RATE, decode_sound
from roughcut.media.probe import read_streams
from roughcut.plan.music import Tune

LOUD_SHARE = 95  # percent of what can be heard that is quieter than the loud moments


def measure_tune(path: Path) -> Tune | None:
    """Where the music starts and ends, and how loud the meter in Resolve shows it. None when nothing can be heard."""
    try:
        audio = [stream for stream in read_streams(path) if stream["codec_type"] == "audio"]
        if not audio:
            return None
        sides = decode_sound(path, channels=audio[0]["channels"]).reshape(-1, audio[0]["channels"])
    except RecordingError:
        return None
    # The meter shows each side. In a mono mix, sides that differ would be quieter or cancel out.
    levels = np.max([measure_levels(side, len(side) / SAMPLE_RATE) for side in sides.T], axis=0)
    sounds = find_sounds(levels)
    whole = sides[:len(sides) // WINDOW * WINDOW].astype(np.float32) / 32768
    peaks = np.abs(whole).reshape(-1, WINDOW * sides.shape[1]).max(axis=1)
    heard = [peaks[round(start * SAMPLE_RATE / WINDOW):round(end * SAMPLE_RATE / WINDOW)] for start, end in sounds]
    if not sum(map(len, heard)):
        return None
    level = float(np.percentile(20 * np.log10(np.maximum(np.concatenate(heard), 10 ** (FLOOR_DB / 20))), LOUD_SHARE))
    return Tune(path, sounds[0][0], sounds[-1][1], level)
