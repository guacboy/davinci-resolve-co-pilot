"""Write the rough cut as an .otio file, for when Resolve is not running.

Resolve keeps separate mic and game tracks when it imports .otio. Its .fcpxml import drops them.
"""

import json
from collections.abc import Sequence
from fractions import Fraction
from pathlib import Path

from roughcut.plan.sounds import PlacedSound
from roughcut.plan.spans import Pin, Span, marker_frames
from roughcut.resolve.tracks import BACKUP_TRACK, EMBEDDED_TRACK_NAMES, MARKER_COLORS, added_track_names

TIMELINE_START_SECONDS = 3600


def write_otio(path: Path, timeline_name: str, spans: list[Span], markers: Sequence[Pin] = (), sounds: Sequence[PlacedSound] = ()) -> None:
    tracks = [_track("Video", "Video 1", [_clip(span, link) for link, span in enumerate(spans, start=1)])]
    for number, name in enumerate(EMBEDDED_TRACK_NAMES, start=1):
        clips = [_clip(span, link, audio_track=number) for link, span in enumerate(spans, start=1)]
        tracks.append(_track("Audio", name, clips, enabled=number != BACKUP_TRACK))
    rate = spans[0].recording.frame_rate
    names = added_track_names(max((sound.track + 1 for sound in sounds), default=1))
    tracks += [
        _track("Audio", name, _sound_clips([sound for sound in sounds if sound.track == number], rate))
        for number, name in enumerate(names)
    ]
    timeline = {
        "OTIO_SCHEMA": "Timeline.1",
        "name": timeline_name,
        "metadata": {"Resolve_OTIO": {"Resolve OTIO Meta Version": "1.0"}},
        "global_start_time": _time(TIMELINE_START_SECONDS * round(rate), rate),
        "tracks": {
            "OTIO_SCHEMA": "Stack.1", "name": "tracks", "children": tracks,
            "markers": [_marker(marker, frame, rate) for marker, frame in zip(markers, marker_frames(markers, spans))],
        },
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(timeline, indent=1), encoding="utf-8")


def _sound_clips(sounds: list[PlacedSound], rate: Fraction) -> list[dict]:
    """The sounds of one track with the gaps before them."""
    found, position = [], 0
    for sound in sounds:
        if sound.frame > position:
            found.append({"OTIO_SCHEMA": "Gap.1", "name": "", "source_range": _time_range(0, sound.frame - position, rate)})
        found.append({
            "OTIO_SCHEMA": "Clip.2", "name": sound.path.name, "enabled": True, "source_range": _time_range(sound.offset, sound.length, rate),
            "active_media_reference_key": "DEFAULT_MEDIA",
            "media_references": {"DEFAULT_MEDIA": {
                "OTIO_SCHEMA": "ExternalReference.1", "name": sound.path.name, "target_url": str(sound.path), "available_range": _time_range(0, sound.offset + sound.length, rate),
            }},
        })
        position = sound.frame + sound.length
    return found


def _marker(marker: Pin, frame: int, rate: Fraction) -> dict:
    return {
        "OTIO_SCHEMA": "Marker.2", "name": marker.kind, "color": MARKER_COLORS[marker.kind].upper(),
        "marked_range": _time_range(frame, 1, rate), "metadata": {"Resolve_OTIO": {"Note": marker.note}},
    }


def _track(kind: str, name: str, clips: list[dict], enabled: bool = True) -> dict:
    audio_type = {"Audio Type": "Stereo"} if kind == "Audio" else {}
    return {
        "OTIO_SCHEMA": "Track.1", "kind": kind, "name": name, "enabled": enabled, "children": clips,
        "metadata": {"Resolve_OTIO": audio_type},
    }


def _clip(span: Span, link: int, audio_track: int | None = None) -> dict:
    """Clips with one link number stay linked. Resolve reads the embedded audio track from the metadata."""
    recording = span.recording
    metadata: dict = {"Link Group ID": link}
    if audio_track:
        metadata["Channels"] = [{"Source Channel ID": channel, "Source Track ID": audio_track - 1} for channel in (0, 1)]
    return {
        "OTIO_SCHEMA": "Clip.2", "name": recording.path.name, "enabled": True, "metadata": {"Resolve_OTIO": metadata},
        "source_range": _time_range(span.start_frame, span.end_frame - span.start_frame, recording.frame_rate),
        "active_media_reference_key": "DEFAULT_MEDIA",
        "media_references": {"DEFAULT_MEDIA": {
            "OTIO_SCHEMA": "ExternalReference.1", "name": recording.path.name, "target_url": str(recording.path),
            "available_range": _time_range(0, recording.frame_count, recording.frame_rate),
        }},
    }


def _time_range(start: int, length: int, rate: Fraction) -> dict:
    return {"OTIO_SCHEMA": "TimeRange.1", "start_time": _time(start, rate), "duration": _time(length, rate)}


def _time(frames: int, rate: Fraction) -> dict:
    return {"OTIO_SCHEMA": "RationalTime.1", "value": float(frames), "rate": float(rate)}
