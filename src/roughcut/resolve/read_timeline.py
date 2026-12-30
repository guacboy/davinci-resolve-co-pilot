"""Read the finished timeline of the open project. Nothing in Resolve is changed.

Compound clips are opened, so every piece of media is reported with the source range that is visible.
How Resolve reports each case was measured, see docs/m0_findings.md.
"""

import json
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from math import ceil, floor
from pathlib import Path

from roughcut.errors import DiffError
from roughcut.media.probe import AUDIO_TRACKS
from roughcut.resolve.project import open_project, timelines
from roughcut.timebase import snap_rate


@dataclass(frozen=True)
class Piece:
    """One enabled item. Times count timeline frames from the start of the timeline."""

    kind: str  # media, generated (titles and generators), transition or unreadable
    media: str  # video or audio
    track: int
    name: str
    start: Fraction
    end: Fraction
    path: Path | None = None
    source_start: int = 0  # source frames, the end is exclusive
    source_end: int = 0
    # Source starts are rounded down. The real one is at least source_start + rounding[0] and below + rounding[1].
    rounding: tuple[Fraction, Fraction] = (Fraction(0), Fraction(1))
    frame_rate: Fraction | None = None
    speed: float = 100.0  # percent, 0 for a freeze frame and negative for reversed clips
    audio_track: int | None = None  # which embedded track an audio piece plays, counting from 1
    zoom: float | None = None
    fusion_comps: int = 0
    item: object = field(default=None, compare=False, repr=False)  # the item in Resolve


@dataclass(frozen=True)
class FinishedTimeline:
    name: str
    frame_rate: Fraction
    pieces: list[Piece]


@dataclass(frozen=True)
class _Window:
    """The visible part of a timeline or compound clip, and where it lands on the main timeline."""

    first: Fraction  # frames inside the compound clip
    last: Fraction
    start: Fraction  # main timeline
    speed: Fraction = Fraction(1)
    slack: Fraction = Fraction(0)  # how much later than first the visible part can really begin

    def outside(self, position: Fraction) -> Fraction:
        distance = position - self.first if self.speed > 0 else self.last - position
        return self.start + distance / abs(self.speed)


def read_timeline(resolve, project_name: str) -> FinishedTimeline:
    found = timelines(open_project(resolve, project_name))
    if len(found) != 1:
        names = ", ".join(timeline.GetName() for timeline in found) or "none"
        raise DiffError(f"the project needs exactly one timeline, the finished one. Delete the others first (found: {names})")
    return read_pieces(found[0])


def read_pieces(timeline) -> FinishedTimeline:
    rate = snap_rate(Fraction(float(timeline.GetSettings()["timelineFrameRate"])))
    length = Fraction(timeline.GetEndFrame() - timeline.GetStartFrame())
    window = _Window(Fraction(0), length, Fraction(0))
    pieces = [piece for media in ("video", "audio") for piece in _tracks(timeline, media, rate, window)]
    return FinishedTimeline(timeline.GetName(), rate, pieces)


def _tracks(container, media: str, rate: Fraction, window: _Window, outer_track: int | None = None) -> Iterator[Piece]:
    origin = container.GetStartFrame()
    for track in range(1, container.GetTrackCount(media) + 1):
        if not container.GetIsTrackEnabled(media, track):
            continue
        for item in container.GetItemListInTrack(media, track) or []:
            first = max(Fraction(item.GetStart() - origin), window.first)
            last = min(Fraction(item.GetEnd() - origin), window.last)
            if item.GetClipEnabled() and first < last:
                yield from _item(item, media, outer_track or track, rate, window, first, last, origin)


def _item(item, media: str, track: int, rate: Fraction, window: _Window, first: Fraction, last: Fraction, origin: int) -> Iterator[Piece]:
    start, end = sorted((window.outside(first), window.outside(last)))
    where = {"media": media, "track": track, "name": item.GetName(), "start": start, "end": end}
    clip = item.GetMediaPoolItem()
    if item.GetType() == "transition":
        yield Piece("transition", **where)
        return
    if not clip:
        yield Piece("generated", **where)
        return

    speed = _speed(item)
    begin = first - (item.GetStart() - origin)
    compound = item.GetCompoundClip()
    if compound and speed:
        # Frames of a compound clip count at the timeline rate.
        position, high = _visible(item, rate, rate, speed, begin, last - first)
        # A rounded end would leave a gap before the other half of a split compound clip.
        stop = position + (last - first) * speed if speed > 0 else Fraction(high)
        # At normal speed the reported start of a compound clip is exact.
        slack = window.slack * abs(speed) + (speed != 1)
        inside = _Window(position, stop, start, speed * window.speed, slack)
        yield from _tracks(compound, media, rate, inside, track)
        return
    path = clip.GetClipProperty("File Path")
    if compound or not path:
        yield Piece("unreadable", **where)
        return
    frame_rate = snap_rate(Fraction(float(clip.GetClipProperty("FPS") or rate)))
    position, source_end = _visible(item, frame_rate, rate, speed, begin, last - first)
    source_start = floor(position)
    cut_off = position - source_start
    yield Piece(
        "media", **where, path=Path(path), source_start=source_start, source_end=source_end, frame_rate=frame_rate,
        rounding=(cut_off, cut_off + 1 + window.slack * abs(speed) * frame_rate / rate),
        speed=round(float(speed * window.speed * 100), 3),
        audio_track=_embedded_track(item) if media == "audio" else None,
        # Resolve returns no properties while the timeline is not the open one.
        zoom=(item.GetProperties() or {}).get("ZoomX") if media == "video" else None,
        fusion_comps=(item.GetFusionCompCount() or 0) if media == "video" else 0,
        item=item,
    )


def _speed(item) -> Fraction:
    """1 is normal speed. Rounded, because Resolve stores percentages as binary fractions."""
    options = item.GetSpeed() or {}
    return Fraction(round(options.get("Percentage", 100.0) * 1000), 100_000)


def _visible(item, source_rate: Fraction, rate: Fraction, speed: Fraction, begin: Fraction, length: Fraction) -> tuple[Fraction, int]:
    """Source frames (end exclusive) shown from begin, for length, both in timeline frames of the item.

    The start keeps its part of a frame, because rounding it here would add to the rounding by Resolve.
    """
    first, last = item.GetSourceStartFrame() or 0, item.GetSourceEndFrame() or 0
    if speed == 0:
        return Fraction(first), first + 1
    step = abs(speed) * source_rate / rate
    if speed < 0:
        first, last = last + 1, first + 1  # reported from the last frame shown down to the one before the first
    else:
        # The reported end can be one frame short when source and timeline rates do not match.
        measured = first + floor(item.GetDuration() * step + Fraction(1, 2))
        if speed == 1 or (source_rate != rate and measured == last + 1):
            last = measured
    if length == item.GetDuration():
        return Fraction(first), max(last, first + 1)
    skipped = begin if speed > 0 else item.GetDuration() - begin - length
    position = first + skipped * step
    low = floor(position)
    return position, min(max(first + ceil((skipped + length) * step), low + 1), max(last, low + 1))


def _embedded_track(item) -> int | None:
    """Recordings have equally wide audio tracks, so the channel number gives the track."""
    mapping = json.loads(item.GetSourceAudioChannelMapping() or "{}")
    channels = [channel for track in mapping.get("track_mapping", {}).values() for channel in track["channel_idx"]]
    width, rest = divmod(mapping.get("embedded_audio_channels", 0), AUDIO_TRACKS)
    used = {(channel - 1) // width + 1 for channel in channels} if width and not rest else set()
    return used.pop() if len(used) == 1 else None
