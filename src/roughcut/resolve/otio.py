"""Write the rough cut as an .otio file, for when Resolve is not running.

Resolve keeps separate mic and game tracks when it imports .otio. Its .fcpxml import drops them.
"""

import json
from fractions import Fraction
from pathlib import Path

from roughcut.plan.spans import Span
from roughcut.resolve.tracks import BACKUP_TRACK, EMBEDDED_TRACK_NAMES, EMPTY_TRACK_NAMES

TIMELINE_START_SECONDS = 3600


def write_otio(path: Path, timeline_name: str, spans: list[Span]) -> None:
    tracks = [_track("Video", "Video 1", [_clip(span, link) for link, span in enumerate(spans, start=1)])]
    for number, name in enumerate(EMBEDDED_TRACK_NAMES, start=1):
        clips = [_clip(span, link, audio_track=number) for link, span in enumerate(spans, start=1)]
        tracks.append(_track("Audio", name, clips, enabled=number != BACKUP_TRACK))
    tracks += [_track("Audio", name, []) for name in EMPTY_TRACK_NAMES]
    rate = spans[0].recording.frame_rate
    timeline = {
        "OTIO_SCHEMA": "Timeline.1",
        "name": timeline_name,
        "metadata": {"Resolve_OTIO": {"Resolve OTIO Meta Version": "1.0"}},
        "global_start_time": _time(TIMELINE_START_SECONDS * round(rate), rate),
        "tracks": {"OTIO_SCHEMA": "Stack.1", "name": "tracks", "children": tracks},
    }
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(timeline, indent=1), encoding="utf-8")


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
