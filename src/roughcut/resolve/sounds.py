"""Place sound files on the audio tracks of a timeline."""

import os
from collections.abc import Sequence
from math import ceil, floor
from pathlib import Path

from roughcut.errors import BuildError
from roughcut.plan.sounds import SPARE_SECONDS, PlacedSound


def known_clips(pool) -> dict:
    """Every clip of the media pool by its file, so nothing is imported twice."""
    known = {}
    folders = [pool.GetRootFolder()]
    while folders:
        folder = folders.pop()
        folders += folder.GetSubFolderList()
        known |= {_path_key(clip.GetClipProperty("File Path")): clip for clip in folder.GetClipList()}
    return known


def pool_clip(pool, known: dict, path: Path):
    key = _path_key(path)
    if key not in known:
        imported = pool.ImportMedia([str(path)])
        if not imported:
            raise BuildError(f"Resolve cannot import {path}")
        known[key] = imported[0]
    return known[key]


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(path)) if path else ""


def add_sounds(pool, known: dict, timeline, sounds: Sequence[PlacedSound], first_track: int, what: str) -> list:
    """Returns the new items in the order of the sounds. They have to be sorted by their start."""
    if not sounds:
        return []
    origin, rate = timeline.GetStartFrame(), float(timeline.GetSettings()["timelineFrameRate"])
    earlier = {track: _starts(timeline, first_track + track) for track in {sound.track for sound in sounds}}
    items = []
    for sound in sounds:
        clip = pool_clip(pool, known, sound.path)
        # Frames of a sound count at the rate of the project, which can differ from the timeline.
        scale = float(clip.GetClipProperty("FPS")) / rate
        length, first = sound.length * scale, floor(sound.offset * scale)
        items.append({
            "mediaPoolItem": clip, "mediaType": 2, "trackIndex": first_track + sound.track, "recordFrame": origin + sound.frame,
            # Without a range, Resolve would use the in and out marks the user has set on the clip.
            "startFrame": first, "endFrame": first + max(floor(length) if sound.is_shortened else ceil(length), 1),
        })
    if not pool.AppendToTimeline(items):
        raise BuildError(f"Resolve refused the {what}")
    # A sound on top of another one would silently lose a part, so read everything back.
    found = {}
    for track, before in earlier.items():
        wanted = [sound for sound in sounds if sound.track == track]
        placed = [item for item in timeline.GetItemListInTrack("audio", first_track + track) or [] if item.GetStart() not in before]
        if len(placed) != len(wanted):
            raise BuildError(f"Resolve placed {len(placed)} of {len(wanted)} {what} on track {first_track + track}")
        for item, sound in zip(placed, wanted):
            is_short = not sound.is_shortened and item.GetDuration() < sound.length - SPARE_SECONDS * rate
            if item.GetStart() != origin + sound.frame or is_short:
                raise BuildError(f"{sound.path.name} is not where the plan put it")
            found[track, sound.frame] = item
    return [found[sound.track, sound.frame] for sound in sounds]


def _starts(timeline, track: int) -> set[int]:
    return {item.GetStart() for item in timeline.GetItemListInTrack("audio", track) or []}
