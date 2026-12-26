"""Where moments of the recordings land on the timeline, in seconds."""

from bisect import bisect_right

from roughcut.plan.blocks import Block
from roughcut.schemas.edit_plan import Keep

TOUCHING = 0.001  # seconds. Ranges this close are one range.
BEFORE_CUT = 0.05  # seconds. More than one frame at every usual rate.


class Layout:
    def __init__(self, keep: list[Keep]):
        self._kept: dict[str, list[tuple[float, float, float]]] = {}  # start, end and timeline position
        self.seconds = 0.0
        for item in keep:
            self._kept.setdefault(item.recording, []).append((item.start, item.end, self.seconds))
            self.seconds += item.end - item.start

    def position(self, recording: str, at: float) -> float | None:
        """Seconds from the start of the timeline. None when the moment is cut."""
        kept = self._kept.get(recording, [])
        number = bisect_right(kept, at, key=lambda part: part[0]) - 1
        if number < 0 or at >= kept[number][1]:
            return None
        start, _, position = kept[number]
        return position + at - start

    def first_moment(self, recording: str, start: float, end: float) -> float | None:
        """The first kept moment of a range."""
        return next((max(left, start) for left, right, _ in self._kept.get(recording, []) if min(right, end) - max(left, start) > TOUCHING), None)

    def last_moment(self, recording: str, start: float, end: float) -> float | None:
        """The end of the last kept part of a range, just before the cut if there is one."""
        found = [min(right, end) for left, right, _ in self._kept.get(recording, []) if min(right, end) - max(left, start) > TOUCHING]
        return self.moment(recording, found[-1]) if found else None

    def moment(self, recording: str, at: float) -> float:
        """The same moment, or a little earlier when a cut is so close that rounding to frames could reach it."""
        kept = self._kept.get(recording, [])
        inside = [(start, end) for start, end, _ in kept if start <= at < end]
        for start, end in inside or [(start, end) for start, end, _ in kept if 0 <= at - end <= BEFORE_CUT]:
            return min(at, max(start, end - BEFORE_CUT))
        return at

    def first_word(self, blocks: list[Block]) -> float | None:
        """Timeline position of the first word in these blocks that is not cut."""
        for block in blocks:
            for word in block.words:
                if self.position(block.recording, (word.start + word.end) / 2) is not None:
                    begin = self.position(block.recording, word.start)
                    return begin if begin is not None else self.position(block.recording, (word.start + word.end) / 2)
        return None
