"""Background music: which piece plays under which part of the footage, and where that is on the timeline."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from itertools import pairwise
from math import ceil, floor
from pathlib import Path

from pydantic import Field

from roughcut.intervals import Interval, merge, subtract
from roughcut.plan.layout import Layout
from roughcut.plan.patch import LONGEST_FILE_NAME, Footage, find_block, find_words, missing_file, read_entries, wanted_moment
from roughcut.plan.sounds import PlacedSound
from roughcut.plan.zooms import Shown
from roughcut.schemas.base import Record
from roughcut.schemas.edit_plan import LOUDEST_MUSIC, QUIETEST_MUSIC, USUAL_MUSIC, Music

SHORTEST_SECONDS = 2.0  # less than this is not heard as music
NEAR_SECONDS = 0.3  # a piece that ends this close to the next one goes on until it starts
AWAY_SECONDS = 30.0  # footage this far from the rest was moved away. Less can be something the user added in between.
MOST_GAIN = 30.0  # dB, the highest volume Resolve accepts
FADE_SECONDS, CUT_SECONDS = 1 / 6, 0.05  # 10 frames at 60 fps. Without the second one, an abrupt stop would click.
MISSING_SECONDS = 1.0  # less is not worth a remark when a file ends too early


class MusicRequest(Record):
    id: str = Field(description="block ID where the music starts, like rec01_seg_0012")
    to: str = Field(description="last block ID in which it still plays, in the same recording")
    file: str = Field(description="exact name from get_music_library", min_length=1)
    after: str | None = Field(None, description="words copied from the first sentence, the music starts right after them. Without it, at the start of the block")
    seconds: float = Field(0.0, ge=0, description="start this much later")
    until: str | None = Field(None, description="words copied from the last sentence, the music stops right after them. Without it, at the end of the block")
    file_start: float | None = Field(None, ge=0, description="second of the file to start from. Without it, from the beginning, or where the same file stopped before")
    level: float = Field(USUAL_MUSIC, ge=QUIETEST_MUSIC, le=LOUDEST_MUSIC, description="loudness of its loud moments in dB")
    stop: str = Field("fade", description="fade, or cut for an abrupt stop before an awkward silence or a reaction", pattern="^(fade|cut)$")
    note: str = Field("", max_length=200, description="why it fits, one line")


@dataclass(frozen=True)
class Tune:
    """A music file as it sounds. Seconds, without the silence at both ends."""

    path: Path
    start: float
    end: float
    level: float  # dB of its loud moments


@dataclass(frozen=True)
class PlacedMusic:
    music: Music
    sound: PlacedSound
    gain: float  # dB
    fade_in: int  # timeline frames
    fade_out: int


Reasons = list[tuple[Music, str]]


def read_music(entries: list, footage: Footage, library: Mapping[str, float]) -> tuple[list[Music], list[str]]:
    """The library holds the length of every file in seconds."""
    return read_entries(entries, "music", lambda entry: _music(MusicRequest.model_validate(entry), footage, library))


def _music(request: MusicRequest, footage: Footage, library: Mapping[str, float]) -> Music:
    first, last = find_block(request.id, footage), find_block(request.to, footage)
    if request.file not in library:
        raise ValueError(missing_file(request.file, library, "music"))
    if last.recording != first.recording or last.anchor < first.anchor:
        raise ValueError(f"{last.id} does not come after it in the same recording")
    start, end = wanted_moment(first, request), last.end
    if request.until is not None:
        if last.is_gap:
            raise ValueError(f"{last.id} has no words, so until does not work")
        end = last.words[find_words(request.until, [word.text for word in last.words])[1]].end
    if end - start < SHORTEST_SECONDS:
        raise ValueError(f"the music would play for {max(end - start, 0.0):.1f} s, but it needs at least {SHORTEST_SECONDS:g} s")
    if request.file_start is not None and request.file_start > library[request.file] - SHORTEST_SECONDS:
        raise ValueError(f"file_start is too late, {request.file[:LONGEST_FILE_NAME]} is {library[request.file]:.0f} s long")
    return Music(**request.model_dump(), recording=first.recording, start=round(start, 6), end=round(end, 6), at=round(start, 6))


def music_problems(music: Sequence[Music], layout: Layout, library: Mapping[str, float]) -> list[str]:
    """Pieces that are missing or too short for the cut. The plan still counts, because the music would only end early."""
    problems, ranges = [], []
    for item in music:
        if item.file not in library:
            problems.append(f"{item.id}: {missing_file(item.file, library, 'music')}")
            continue
        start, last = layout.position(item.recording, item.at), layout.last_moment(item.recording, item.start, item.end)
        end = None if last is None else layout.position(item.recording, last)
        if start is not None and end is not None:
            ranges.append((start, end, item))
    ranges.sort(key=lambda entry: entry[0])
    for number, (start, end, item) in enumerate(ranges):
        seconds = min([end, *(later for later, _, _ in ranges[number + 1:number + 2])]) - start
        lasts = library[item.file] - (item.file_start or 0.0)
        if seconds > lasts + MISSING_SECONDS:
            problems.append(f"{item.id}: {item.file} only lasts {lasts:.0f} s from there, but should play for {seconds:.0f} s. Stop it earlier, or let another piece take over")
    return problems


def place_tunes(
    music: Sequence[Music], footage: Sequence[Shown], rate: Fraction, tunes: Mapping[str, Tune], taken: Sequence[Interval] = (),
) -> tuple[list[PlacedMusic], Reasons, Reasons]:
    """Where every piece plays on the timeline, then what is skipped and what is only partly carried out, with the reason.

    Music goes on over cuts and over what the user has added in between. A piece ends when the next one starts.
    Taken are the timeline frames where the user already has something on the music track.
    """
    skipped: Reasons = []
    partial: Reasons = []
    ranges: list[tuple[Music, int, int]] = []
    remarks: dict[str, list[str]] = {item.key: [] for item in music}  # these only count for pieces that are placed
    for item in music:
        parts = _where(item, footage, rate)
        if item.file not in tunes:
            skipped.append((item, "the file is not in your music folder, or it cannot be read"))
        elif not parts:
            skipped.append((item, "its footage is not on the timeline any more"))
        elif item.level - tunes[item.file].level > MOST_GAIN:
            skipped.append((item, "the file is too quiet"))
        elif _heard_until(tunes[item.file], rate) - _heard_from(item, tunes[item.file], rate) < SHORTEST_SECONDS * rate:
            skipped.append((item, "there is nothing to hear in that part of the file"))
        else:
            start, end = max(parts, key=lambda part: part[1] - part[0])
            ranges.append((item, round(start), round(end)))
            if len(parts) > 1:
                remarks[item.key].append("some of its footage is somewhere else now, so only the longest part has music")
    planned = {item.key: end for item, _, end in ranges}
    ranges, short = _one_at_a_time(sorted(ranges, key=lambda entry: entry[1]), rate)
    skipped += short
    for (item, _, end), (after, _, after_end) in pairwise(ranges):
        if planned[item.key] - max(end, after_end) >= SHORTEST_SECONDS * rate:
            remarks[item.key].append(f"{after.file} takes over there, and it does not come back afterwards")

    placed: list[PlacedMusic] = []
    stopped: dict[str, int] = {}  # frame of each file where it stopped the last time
    for item, start, end in ranges:
        free = subtract([(start, end)], taken)
        begin, finish = max(free, key=lambda part: part[1] - part[0], default=(start, start))
        if finish - begin < SHORTEST_SECONDS * rate:
            skipped.append((item, "you already have something on the music track there"))
            continue
        if (begin, finish) != (start, end):
            remarks[item.key].append("you already have something on the music track in a part of it")
        tune = tunes[item.file]
        first, last = _heard_from(item, tune, rate), _heard_until(tune, rate)
        offset = stopped.get(item.file, first) if item.file_start is None else first
        if item.file_start is None and last - offset < finish - begin:
            offset = first  # the rest is too short, so it starts again
        length = min(finish - begin, last - offset)
        if finish - begin - length > MISSING_SECONDS * rate:
            remarks[item.key].append(f"the file ends {float((finish - begin - length) / rate):.0f} s too early")
        partial += [(item, remark) for remark in remarks[item.key]]
        before = placed[-1] if placed else None
        goes_on = (
            before is not None and before.sound.frame + before.sound.length == begin and before.music.stop == "fade"
            and (before.music.file, before.music.level, before.sound.offset + before.sound.length) == (item.file, item.level, offset)
        )
        if goes_on:
            placed[-1] = replace(before, fade_out=0)
        stopped[item.file] = offset + length
        placed.append(PlacedMusic(
            item, PlacedSound(tune.path, 0, begin, length, is_shortened=True, offset=offset), gain=round(item.level - tune.level, 1),
            fade_in=0 if goes_on else round(FADE_SECONDS * rate), fade_out=round((FADE_SECONDS if item.stop == "fade" else CUT_SECONDS) * rate),
        ))
    return placed, skipped, partial


def _heard_from(item: Music, tune: Tune, rate: Fraction) -> int:
    """The first frame of the file it can use."""
    return max(ceil(tune.start * rate), round((item.file_start or 0.0) * rate))


def _heard_until(tune: Tune, rate: Fraction) -> int:
    return floor(tune.end * rate)


def _where(item: Music, footage: Sequence[Shown], rate: Fraction) -> list[Interval]:
    """The parts of the timeline with its footage, without the short interruptions."""
    found = [
        (max(piece.frame(item.start), piece.start), min(piece.frame(item.end), piece.end))
        for piece in footage if piece.recording == item.recording
    ]
    return merge([(start, end) for start, end in found if end - start >= 1], gap=AWAY_SECONDS * rate)


def _one_at_a_time(ranges: list[tuple[Music, int, int]], rate: Fraction) -> tuple[list[tuple[Music, int, int]], Reasons]:
    """End every piece where the next one starts. One that is too short is left out, and the piece before it goes on instead."""
    kept: list[tuple[Music, int, int]] = []
    skipped: Reasons = []
    for item, start, end in reversed(ranges):
        reason = "less than two seconds of its footage are left"
        if kept:
            after, next_start, _ = kept[0]
            if end - start >= SHORTEST_SECONDS * rate:
                reason = f"{after.file} starts there"
            if end > next_start or (item.stop == "fade" and next_start - end < NEAR_SECONDS * rate):
                end = next_start
        if end - start < SHORTEST_SECONDS * rate:
            skipped.append((item, reason))
        else:
            kept.insert(0, (item, start, end))
    return kept, skipped
