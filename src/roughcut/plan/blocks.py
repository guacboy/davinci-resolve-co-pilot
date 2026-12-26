"""Divide a recording into the parts a director decides about: sentences and the gaps between them."""

import hashlib
from collections.abc import Iterable
from dataclasses import dataclass
from math import ceil

from roughcut.ingest.segments import sentences
from roughcut.intervals import Interval
from roughcut.schemas.chunk_index import Chapter, Word

SHORTEST_GAP_SECONDS = 2.0  # a shorter pause belongs to the sentences around it
LONGEST_GAP_SECONDS = 30.0  # a longer gap becomes several blocks, so part of it can be kept


@dataclass(frozen=True)
class Block:
    """start and end say what is removed when the block is cut. They leave the padding of its neighbors alone.

    Two sentences with a short pause between them both cover that pause, so it goes when either one is cut.
    """

    id: str
    recording: str
    start: float
    end: float
    anchor: float  # where the block itself begins, padding included
    words: tuple[Word, ...] = ()

    @property
    def text(self) -> str:
        return " ".join(word.text for word in self.words)

    @property
    def span(self) -> Interval:
        """The block without the short pauses around it."""
        return (self.start, self.end) if self.is_gap else (self.words[0].start, max(word.end for word in self.words))

    @property
    def is_gap(self) -> bool:
        return not self.words


def make_blocks(recording_id: str, duration: float, words: list[Word], padding: float) -> list[Block]:
    """Blocks in order. A gap is named after the sentence before it, and gap 0000 comes before the first one."""
    groups = [(group, *_edges(group, duration)) for group in sentences(words)]
    blocks: list[Block] = []
    starts = [start for _, start, _ in groups] + [duration]
    before_end, lead = 0.0, 0.0  # end of the sentence before and the padding it needs
    for number, next_start in enumerate(starts):
        # A sentence can begin before the one in front of it has ended, because recognized times overlap a little.
        gap = max(next_start - before_end, 0.0)
        is_last = number == len(groups)
        trail = 0.0 if is_last else min(padding, gap / 2)
        lead = min(lead, gap / 2)
        gap_start, gap_end = before_end + lead, max(next_start, before_end) - trail
        has_gap = gap >= SHORTEST_GAP_SECONDS
        if number:
            group, start, _ = groups[number - 1]
            blocks.append(Block(
                id=f"{recording_id}_seg_{number:04d}", recording=recording_id,
                start=group_start, end=gap_start if has_gap else gap_end, anchor=anchor, words=tuple(group),
            ))
        if has_gap:
            blocks += _gap_blocks(f"{recording_id}_gap_{number:04d}", recording_id, gap_start, gap_end)
        if not is_last:
            group_start, anchor = gap_end if has_gap else gap_start, gap_end
            before_end, lead = max(before_end, groups[number][2]), padding
    return blocks


def _edges(group: list[Word], duration: float) -> tuple[float, float]:
    return min(group[0].start, duration), min(max(word.end for word in group), duration)


def _gap_blocks(name: str, recording_id: str, start: float, end: float) -> list[Block]:
    count = ceil((end - start) / LONGEST_GAP_SECONDS)
    edges = [start + (end - start) * number / count for number in range(count)] + [end]
    names = [name] if count == 1 else [f"{name}_{number}" for number in range(1, count + 1)]
    return [
        Block(id=part, recording=recording_id, start=left, end=right, anchor=left)
        for part, left, right in zip(names, edges, edges[1:])
    ]


def in_chapter(block: Block, chapter: Chapter) -> bool:
    return block.recording == chapter.recording and chapter.start <= (block.start + block.end) / 2 < chapter.end


def segments_version(blocks: Iterable[Block]) -> str:
    """Changes when an ID could mean other footage than before. Moving a cut by its padding does not count."""
    named = "\n".join(
        f"{block.id} {block.words[0].start} {block.words[-1].end} {block.text}" for block in blocks if block.words
    )
    return hashlib.sha256(named.encode()).hexdigest()[:12]
