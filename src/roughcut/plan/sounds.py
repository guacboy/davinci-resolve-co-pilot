"""Place sound effects from the user's library."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from math import ceil, floor
from pathlib import Path

from pydantic import Field

from roughcut.intervals import Interval
from roughcut.plan.blocks import Block
from roughcut.plan.layout import Layout
from roughcut.plan.patch import (
    LONGEST_FILE_NAME, LONGEST_NAME, Footage, find_block, find_words, first_moment, missing_file, read_entries,
)
from roughcut.plan.spans import Span, timeline_frames, timeline_length
from roughcut.schemas.base import Record
from roughcut.schemas.edit_plan import REASON, Sfx

SPARE_SECONDS = 0.1  # Resolve can place a sound slightly longer than its file says


class SfxRequest(Record):
    id: str = Field(description="block ID, like rec01_seg_0012")
    file: str = Field(description="exact name from get_sfx_library", min_length=1)
    reason: str = Field(description="short code such as joke, reaction, transition", pattern=REASON)
    after: str | None = Field(None, description="words copied from the sentence, the sound starts right after them. Without it, at the start of the block")
    seconds: float = Field(0.0, ge=0, description="start this much later")
    part: int = Field(1, ge=1, description="which sound to play when the file holds several, 1 is the first")


@dataclass(frozen=True)
class PlacedSound:
    """Frames count from the start of the timeline. The track counts from 0, only among the sound effect tracks."""

    path: Path
    track: int
    frame: int
    length: int
    is_shortened: bool = False  # it would go on after the last picture
    offset: int = 0  # timeline frames that are skipped at the start of the file


def read_sfx(entries: list, footage: Footage, library: Mapping[str, Sequence[Interval]]) -> tuple[list[SfxRequest], list[str]]:
    def read(entry: object) -> SfxRequest:
        request = SfxRequest.model_validate(entry)
        block = find_block(request.id, footage)
        if request.file not in library:
            raise ValueError(missing_file(request.file, library))
        if request.part > len(library[request.file]):
            raise ValueError(f"part: {request.file[:LONGEST_FILE_NAME]} holds only {len(library[request.file])}")
        if _wanted_moment(block, request) > block.end:
            raise ValueError(f"seconds goes past the end of the block, which is {block.end - block.anchor:.1f} s long")
        return request

    return read_entries(entries, "sfx", read)


def place_sfx(wanted: SfxRequest | Sfx, layout: Layout, footage: Footage) -> Sfx:
    """Find the moment in the current cut. The validator reports it when it is cut."""
    block = footage.blocks[wanted.id]
    if wanted.after is None and not wanted.seconds:
        at = first_moment(block, layout)
    else:
        at = layout.moment(block.recording, _wanted_moment(block, wanted))
    values = wanted.model_dump(include=set(SfxRequest.model_fields))
    return Sfx(**values, recording=block.recording, at=round(at, 6))


def _wanted_moment(block: Block, wanted: SfxRequest | Sfx) -> float:
    if wanted.after is None:
        return block.anchor + wanted.seconds
    if block.is_gap:
        raise ValueError(f"{block.id[:LONGEST_NAME]} has no words, use seconds instead of after")
    _, last = find_words(wanted.after, [word.text for word in block.words])
    # A recognized word can end a little after its recording does.
    return min(block.words[last].end, block.end) + wanted.seconds


def place_sounds(sfx: Sequence[Sfx], spans: list[Span], library: Mapping[str, Sequence[Interval]], folder: Path) -> list[PlacedSound]:
    """The first track gets every sound that fits. Only overlaps need another one.

    The library holds the separate sounds of each file, so the silence around them is not placed.
    """
    rate = spans[0].recording.frame_rate
    end = timeline_length(spans)
    track_ends: list[int] = []
    placed = []
    for frame, sound in sorted(zip(timeline_frames(sfx, spans), sfx), key=lambda entry: entry[0]):
        parts = library[sound.file]
        begin, finish = parts[min(sound.part, len(parts)) - 1]  # the file can have been replaced since the patch
        full = max(ceil((finish - begin) * rate), 1)
        length = max(min(full, end - frame), 1)
        track = next((number for number, free in enumerate(track_ends) if free <= frame), len(track_ends))
        busy_until = frame + length + ceil(SPARE_SECONDS * rate)
        track_ends[track:track + 1] = [busy_until]
        placed.append(PlacedSound(folder / sound.file, track, frame, length, is_shortened=length < full, offset=floor(begin * rate)))
    return placed
