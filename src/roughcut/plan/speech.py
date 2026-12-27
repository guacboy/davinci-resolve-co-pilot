"""Listen to the voice at the cuts of a plan: does it go on across one, and which silences are left?"""

from bisect import bisect_right
from collections.abc import Iterator
from dataclasses import dataclass

import numpy as np

from roughcut.ingest.index import BREATH_DB
from roughcut.ingest.loudness import WINDOW_SECONDS, find_silences
from roughcut.intervals import Interval, merge
from roughcut.plan.blocks import Block
from roughcut.plan.layout import TOUCHING
from roughcut.schemas.edit_plan import Keep

LONGEST_PAUSE_SECONDS = 0.3  # a longer silence is shown to the director
NEAR_CUT_SECONDS = 0.03  # on both sides of a cut. The voice goes on when it is never quiet in there.


class Voice:
    """The mic of one recording."""

    def __init__(self, levels: np.ndarray, silence_db: float):
        self._levels, self._silence_db = levels, silence_db
        self.pauses = find_silences(levels, silence_db)
        # Words can be recognized too long, so these come from the sound alone. Soft speech does not count as silence.
        quiet = find_silences(levels, silence_db - BREATH_DB)
        self.silences = [(start, end) for start, end in quiet if round(end - start, 6) > LONGEST_PAUSE_SECONDS]

    def goes_on(self, at: float) -> bool:
        first, last = (round(edge / WINDOW_SECONDS) for edge in (at - NEAR_CUT_SECONDS, at + NEAR_CUT_SECONDS))
        near = self._levels[max(first, 0):last]
        return first >= 0 and last <= len(self._levels) and bool(near.min() >= self._silence_db)


@dataclass(frozen=True)
class BrokenSpeech:
    """A cut while the user is talking."""

    id: str  # the kept block next to the cut
    is_end: bool  # the kept part ends here, otherwise it starts here
    problem: str


def broken_speech(keep: list[Keep], blocks: dict[str, Block], voices: dict[str, Voice]) -> list[BrokenSpeech]:
    found = []
    for recording, voice in voices.items():
        spoken = sorted(((word.start + word.end) / 2, word.text, block.id) for block in blocks.values() if block.recording == recording for word in block.words)
        middles = [middle for middle, _, _ in spoken]
        pauses = [last for start, _ in voice.pauses if (last := bisect_right(middles, start) - 1) >= 0]  # the word before each pause
        ranges = merge(((item.start, item.end) for item in keep if item.recording == recording), gap=TOUCHING)
        for at, is_end in _edges(ranges):
            number = bisect_right(middles, at) - is_end
            if not voice.goes_on(at) or not 0 <= number < len(spoken):
                continue
            _, text, name = spoken[number]
            now = number if is_end else number - 1  # the last word before the cut
            before = next((last for last in reversed(pauses) if last < now), None)
            after = next((last for last in pauses if last > now), None)
            places = [f'after "{spoken[last][1]}" ({spoken[last][2]})' for last in (before, after) if last is not None]
            hint = f". The nearest pauses: {', '.join(places)}" if places else ""
            found.append(BrokenSpeech(name, is_end, f'{name}: the voice goes on across the cut {"after" if is_end else "before"} "{text}"{hint}'))
    return found


def _edges(ranges: list[Interval]) -> Iterator[tuple[float, bool]]:
    for start, end in ranges:
        yield start, False
        yield end, True
