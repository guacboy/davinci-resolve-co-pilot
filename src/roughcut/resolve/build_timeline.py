"""Create a rough-cut timeline in the open Resolve project."""

import os
from collections.abc import Sequence
from datetime import datetime
from math import ceil, floor
from pathlib import Path

from roughcut.errors import BuildError
from roughcut.plan.sounds import SPARE_SECONDS, PlacedSound
from roughcut.plan.spans import Pin, Span, marker_frames
from roughcut.resolve.project import open_project, timelines
from roughcut.resolve.tracks import BACKUP_TRACK, EMBEDDED_TRACK_NAMES, MARKER_COLORS, added_track_names
from roughcut.schemas.recording import Recording
from roughcut.timebase import rate_name


def build_timeline(
    resolve, project_name: str, timeline_name: str, spans: list[Span], backup_dir: Path,
    markers: Sequence[Pin] = (), sounds: Sequence[PlacedSound] = (),
) -> str:
    """Back up the project, then place all spans on a new timeline. Returns the timeline name.

    Existing timelines are never touched. A timeline that does not match the plan is removed again.
    """
    project = open_project(resolve, project_name)
    _back_up(resolve.GetProjectManager(), project_name, backup_dir)

    pool = project.GetMediaPool()
    previous = project.GetCurrentTimeline()
    name = _free_name(project, timeline_name)
    timeline = pool.CreateEmptyTimeline(name)
    if not timeline:
        raise BuildError(f"Resolve did not create the timeline {name}")
    try:
        project.SetCurrentTimeline(timeline)
        # The format comes first, so a refused frame rate leaves the media pool as it was.
        _set_format(timeline, spans[0].recording)
        known = _known_clips(pool)
        clips = _recording_clips(pool, known, spans)
        items = [
            {"mediaPoolItem": clips[span.recording.id], "startFrame": span.start_frame, "endFrame": span.end_frame}
            for span in spans
        ]
        if not pool.AppendToTimeline(items):
            raise BuildError("Resolve refused the cuts and placed nothing")
        _check_result(timeline, spans)
        _label_tracks(timeline, max((sound.track + 1 for sound in sounds), default=1))
        _add_sounds(pool, known, timeline, sounds)
        _add_markers(timeline, spans, markers)
    except BaseException:
        if previous:
            project.SetCurrentTimeline(previous)
        pool.DeleteTimelines([timeline])
        raise
    return name


def _back_up(manager, project_name: str, backup_dir: Path) -> None:
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"{datetime.now():%Y-%m-%d %H-%M-%S}.drp"
    if not manager.ExportProject(project_name, str(path), False) or not path.is_file():
        raise BuildError(f"the project backup failed, so nothing was changed. A new project has to be saved in Resolve once: {path}")


def _known_clips(pool) -> dict:
    """Every clip of the media pool by its file, so nothing is imported twice."""
    known = {}
    folders = [pool.GetRootFolder()]
    while folders:
        folder = folders.pop()
        folders += folder.GetSubFolderList()
        known |= {_path_key(clip.GetClipProperty("File Path")): clip for clip in folder.GetClipList()}
    return known


def _pool_clip(pool, known: dict, path: Path):
    key = _path_key(path)
    if key not in known:
        imported = pool.ImportMedia([str(path)])
        if not imported:
            raise BuildError(f"Resolve cannot import {path}")
        known[key] = imported[0]
    return known[key]


def _recording_clips(pool, known: dict, spans: list[Span]) -> dict:
    """Media pool clips by recording ID."""
    clips = {}
    for recording in {span.recording.id: span.recording for span in spans}.values():
        clip = _pool_clip(pool, known, recording.path)
        # Frames in the plan count at the measured rate, so a different rate would shift every cut.
        rate = float(clip.GetClipProperty("FPS"))
        if abs(rate - float(recording.frame_rate)) > 0.01:
            raise BuildError(f"{recording.path.name}: Resolve reads {rate:g} fps, but the file has {recording.rate_name} fps")
        clips[recording.id] = clip
    return clips


def _path_key(path: str | Path) -> str:
    return os.path.normcase(os.path.normpath(path)) if path else ""


def _free_name(project, wanted: str) -> str:
    taken = {timeline.GetName() for timeline in timelines(project)}
    name, copy = wanted, 1
    while name in taken:
        copy += 1
        name = f"{wanted} ({copy})"
    return name


def _set_format(timeline, recording: Recording) -> None:
    """Follow the first recording. Resolve refuses a new frame rate once the timeline has clips."""
    timeline.SetSettings({
        "useCustomSettings": "1",
        "timelineResolutionWidth": str(recording.width),
        "timelineResolutionHeight": str(recording.height),
    })
    if _frame_rate(timeline) != recording.rate_name:
        timeline.SetSettings({"timelineFrameRate": recording.rate_name})
    if _frame_rate(timeline) != recording.rate_name:
        # A timeline can differ from its project in whole rates such as 60, but not in 59.94.
        raise BuildError(
            f"the recordings are {recording.rate_name} fps, but the project is {_frame_rate(timeline)} fps. "
            f"Set File > Project Settings > Timeline frame rate to {recording.rate_name}. "
            "Resolve locks that setting once a project has a timeline, so use a new project if it is refused"
        )


def _frame_rate(timeline) -> str:
    return rate_name(float(timeline.GetSettings()["timelineFrameRate"]))


def _check_result(timeline, spans: list[Span]) -> None:
    """Resolve reports success for clips it did not place correctly, so read everything back."""
    timeline_rate = spans[0].recording.frame_rate
    video = timeline.GetItemListInTrack("video", 1) or []
    if len(video) != len(spans):
        raise BuildError(f"Resolve placed {len(video)} of {len(spans)} cuts")
    position = timeline.GetStartFrame()
    for number, (item, span) in enumerate(zip(video, spans), start=1):
        wanted_length = (span.end_frame - span.start_frame) * timeline_rate / span.recording.frame_rate
        if (
            item.GetStart() != position
            or item.GetSourceStartFrame() != span.start_frame
            or abs(item.GetSourceEndFrame() - span.end_frame) > 1  # 59.94 fps sources read back one short
            or abs(item.GetDuration() - wanted_length) > 1
        ):
            raise BuildError(f"cut {number} ({span.recording.path.name}) is not where the plan put it")
        position = item.GetEnd()
    edges = [(item.GetStart(), item.GetEnd()) for item in video]
    for track, name in enumerate(EMBEDDED_TRACK_NAMES, start=1):
        audio = timeline.GetItemListInTrack("audio", track) or []
        if [(item.GetStart(), item.GetEnd()) for item in audio] != edges:
            raise BuildError(f"audio track {track} ({name}) does not line up with the video")


def _add_sounds(pool, known: dict, timeline, sounds: Sequence[PlacedSound]) -> None:
    if not sounds:
        return
    origin, rate = timeline.GetStartFrame(), float(timeline.GetSettings()["timelineFrameRate"])
    first_track = len(EMBEDDED_TRACK_NAMES) + 1
    items = []
    for sound in sounds:
        clip = _pool_clip(pool, known, sound.path)
        # Frames of a sound count at the rate of the project, which can differ from the timeline.
        scale = float(clip.GetClipProperty("FPS")) / rate
        length, first = sound.length * scale, floor(sound.offset * scale)
        items.append({
            "mediaPoolItem": clip, "mediaType": 2, "trackIndex": first_track + sound.track, "recordFrame": origin + sound.frame,
            # Without a range, Resolve would use the in and out marks the user has set on the clip.
            "startFrame": first, "endFrame": first + max(floor(length) if sound.is_shortened else ceil(length), 1),
        })
    if not pool.AppendToTimeline(items):
        raise BuildError("Resolve refused the sound effects")
    # A sound on top of another one would silently lose a part, so read everything back.
    for track in {sound.track for sound in sounds}:
        wanted = [sound for sound in sounds if sound.track == track]
        placed = timeline.GetItemListInTrack("audio", first_track + track) or []
        if len(placed) != len(wanted):
            raise BuildError(f"Resolve placed {len(placed)} of {len(wanted)} sound effects on track {first_track + track}")
        for item, sound in zip(placed, wanted):
            is_short = not sound.is_shortened and item.GetDuration() < sound.length - SPARE_SECONDS * rate
            if item.GetStart() != origin + sound.frame or is_short:
                raise BuildError(f"the sound effect {sound.path.name} is not where the plan put it")


def _add_markers(timeline, spans: list[Span], markers: Sequence[Pin]) -> None:
    for marker, frame in zip(markers, marker_frames(markers, spans)):
        # AddMarker counts from the start of the timeline, unlike the positions of clips.
        if not timeline.AddMarker(frame, MARKER_COLORS[marker.kind], marker.kind, marker.note, 1, marker.id):
            raise BuildError(f"Resolve refused the marker on {marker.id}")


def _label_tracks(timeline, sfx_tracks: int) -> None:
    if not timeline.SetTrackEnable("audio", BACKUP_TRACK, False):
        raise BuildError("Resolve did not disable the backup mix track")
    names = [*EMBEDDED_TRACK_NAMES, *added_track_names(sfx_tracks)]
    for track, name in enumerate(names, start=1):
        if track > timeline.GetTrackCount("audio"):
            timeline.AddTrack("audio", "stereo")
        timeline.SetTrackName("audio", track, name)
    if timeline.GetTrackCount("audio") != len(names):
        raise BuildError(f"expected {len(names)} audio tracks, found {timeline.GetTrackCount('audio')}")
