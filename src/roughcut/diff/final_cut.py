"""Turn a finished timeline into labels: what was kept of each raw recording."""

from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from roughcut.diff.classify import classify, library_name, path_key
from roughcut.errors import DiffError
from roughcut.intervals import merge, subtract
from roughcut.resolve.read_timeline import FinishedTimeline, Piece
from roughcut.schemas.final_cut import Clip, ClipKind, FinalCut, Range
from roughcut.schemas.recording import Recording
from roughcut.timebase import frame_to_seconds

AUDIO_NAMES = ("mix", "mic", "game")
Frames = tuple[int, int]


@dataclass
class _Stretch:
    """Footage that plays on without a cut, from one or more pieces."""

    recording: Recording
    frames: Frames
    end: Fraction  # on the timeline
    speed: float
    step: Fraction  # source frames per timeline frame
    # Where the source would be at the start of the timeline. Source starts are rounded down, so each piece
    # only limits the real value to a range, without its upper end.
    lowest: Fraction
    highest: Fraction


def make_final_cut(
    timeline: FinishedTimeline, video_id: str, recordings: list[Recording], folders: dict[Path, ClipKind],
) -> FinalCut:
    known = {path_key(recording.path): recording for recording in recordings}
    sources = [(piece, known.get(path_key(piece.path)) if piece.path else None) for piece in timeline.pieces]
    video = [(piece, recording) for piece, recording in sources if recording and piece.media == "video"]
    if not video:
        raise DiffError(f"the timeline {timeline.name} shows no footage of {video_id}, so it belongs to another video or is empty")
    for piece, recording in video:
        if abs(piece.frame_rate - recording.frame_rate) > Fraction(1, 100):
            raise DiffError(f"{piece.name}: Resolve reads {float(piece.frame_rate):g} fps, but the file has {recording.rate_name} fps")

    shown = _uncut_stretches(video, timeline.frame_rate)
    seen: dict[str, list[Frames]] = {recording.id: [] for recording in recordings}
    repeated: dict[str, list[Frames]] = {recording.id: [] for recording in recordings}
    for stretch in shown:
        key = stretch.recording.id
        again = subtract([stretch.frames], subtract([stretch.frames], seen[key]))
        repeated[key] += [frames for frames in again if not _is_split_frame(frames, stretch)]
        seen[key] = merge([*seen[key], stretch.frames])
    mic = {recording.id: [] for recording in recordings}
    for piece, recording in sources:
        if recording and piece.audio_track == AUDIO_NAMES.index("mic") + 1:
            mic[recording.id].append(_frames(piece, recording))

    def ranges(by_recording: dict[str, list[Frames]]) -> list[Range]:
        return [_range(recording, frames) for recording in recordings for frames in merge(by_recording[recording.id])]

    return FinalCut(
        video_id=video_id,
        timeline=timeline.name,
        recordings=recordings,
        kept=ranges(seen),
        shown=[_range(stretch.recording, stretch.frames) for stretch in shown],
        repeated=ranges(repeated),
        mic_only=ranges({key: subtract(frames, seen[key]) for key, frames in mic.items()}),
        clips=[_clip(piece, recording, folders, timeline.frame_rate) for piece, recording in sources],
    )


def _uncut_stretches(video: list[tuple[Piece, Recording]], rate: Fraction) -> list[_Stretch]:
    """Join pieces that continue each other, and copies of the same moment on a higher track."""
    stretches: list[_Stretch] = []
    for piece, recording in sorted(video, key=lambda entry: (entry[0].start, entry[0].track)):
        step = piece.frame_rate / rate * Fraction(round(piece.speed * 1000), 100_000)
        offset = piece.source_start - piece.start * step
        lowest, highest = (offset + rounding for rounding in piece.rounding)
        found = _Stretch(recording, _frames(piece, recording), piece.end, piece.speed, step, lowest, highest)
        for stretch in stretches:
            if _continues(stretch, found, piece.start):
                stretch.frames = min(stretch.frames[0], found.frames[0]), max(stretch.frames[1], found.frames[1])
                stretch.end = max(stretch.end, found.end)
                stretch.lowest = max(stretch.lowest, found.lowest)
                stretch.highest = min(stretch.highest, found.highest)
                break
        else:
            stretches.append(found)
    return stretches


def _continues(stretch: _Stretch, later: _Stretch, start: Fraction) -> bool:
    """True when both can show the same source frame at any given moment of the timeline."""
    return (
        stretch.recording.id == later.recording.id
        and start <= stretch.end
        and stretch.speed == later.speed > 0
        and max(stretch.lowest, later.lowest) < min(stretch.highest, later.highest)
    )


def _is_split_frame(repeat: Frames, stretch: _Stretch) -> bool:
    """A cut inside a source frame leaves a part of that frame on both sides, which is no repeat."""
    return stretch.step.denominator > 1 and repeat[1] - repeat[0] == 1 and repeat != stretch.frames


def _frames(piece: Piece, recording: Recording) -> Frames:
    """Resolve can count a frame or two more than the video track holds."""
    end = min(piece.source_end, recording.frame_count)
    return min(piece.source_start, end - 1), end


def _range(recording: Recording, frames: Frames) -> Range:
    start, end = (frame_to_seconds(frame, recording.frame_rate) for frame in frames)
    return Range(recording=recording.id, start=start, end=end)


def _clip(piece: Piece, recording: Recording | None, folders: dict[Path, ClipKind], rate: Fraction) -> Clip:
    if piece.kind != "media":
        kind = piece.kind
    else:
        kind = "recording" if recording else classify(piece.path, folders)
    is_media = piece.kind == "media"
    return Clip(
        kind=kind,
        media=piece.media,
        track=piece.track,
        name=piece.name,
        file=library_name(piece.path, folders) if is_media and not recording else None,
        start=float(piece.start / rate),
        end=float(piece.end / rate),
        source=_range(recording, _frames(piece, recording)) if recording else None,
        source_start=float(piece.source_start / piece.frame_rate) if is_media and not recording else None,
        audio=AUDIO_NAMES[piece.audio_track - 1] if recording and piece.audio_track else None,
        speed=piece.speed,
        zoom=piece.zoom,
        fusion_comps=piece.fusion_comps,
    )
