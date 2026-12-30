"""Carry out the director's zooms, music and subtitles on a copy of the timeline the user has adjusted. The user's own timeline is never changed."""

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from fractions import Fraction
from pathlib import Path

from roughcut.diff.classify import path_key
from roughcut.diff.final_cut import AUDIO_NAMES
from roughcut.errors import BuildError
from roughcut.intervals import subtract
from roughcut.plan.music import PlacedMusic, Tune, place_tunes
from roughcut.plan.subtitles import PlacedSubtitle, place_subtitles
from roughcut.plan.zooms import FULL, SHORTEST_SECONDS, Highlight, Shown, View, ZoomedPart, zoomed_parts
from roughcut.resolve.animate import Shares, ease_view, highlight
from roughcut.resolve.project import back_up, free_name, open_project
from roughcut.resolve.read_timeline import Piece, read_pieces
from roughcut.resolve.sounds import add_sounds, known_clips
from roughcut.resolve.subtitles import add_subtitles, check_font
from roughcut.resolve.tracks import MUSIC_TRACK, ZOOM_TRACK
from roughcut.schemas.base import Box
from roughcut.schemas.edit_plan import Music, Subtitle, Zoom
from roughcut.schemas.recording import Recording

# Properties of a clip that show the user has already framed it.
UNTOUCHED = {
    "ZoomX": 1.0, "ZoomY": 1.0, "Opacity": 100.0, "CompositeMode": 0,
    **dict.fromkeys(("Pan", "Tilt", "RotationAngle", "Pitch", "Yaw", "FlipX", "FlipY", "CropLeft", "CropRight", "CropTop", "CropBottom"), 0.0),
}
SAME_SHAPE = 0.01  # difference between two pictures in width divided by height
CLOSE = 0.01  # difference that rounding in Resolve can cause


@dataclass(frozen=True)
class Finished:
    timeline: str | None  # None when there was nothing to add, so no copy was kept
    zooms: int
    skipped: list[tuple[Zoom | Music | Subtitle, str]]  # with the reason. Their markers stay.
    partial: list[tuple[Zoom | Music | Subtitle, str]]  # carried out, but not everywhere
    music: int = 0
    subtitles: int = 0


def edited_timeline(resolve, project_name: str):
    """The timeline that is open in Resolve."""
    timeline = open_project(resolve, project_name).GetCurrentTimeline()
    if not timeline:
        raise BuildError("open the timeline you have edited in Resolve first")
    if ZOOM_TRACK in _track_names(timeline):
        raise BuildError(f"{timeline.GetName()} already has a track with zooms. Open the timeline you have edited yourself")
    return timeline


def marker_keys(timeline) -> set[str]:
    """The plan entries whose markers are still there."""
    return {marker.get("customData", "") for marker in (timeline.GetMarkers() or {}).values()}


def finish_timeline(
    resolve, project_name: str, original, zooms: Sequence[tuple[Zoom, View | Highlight]], recordings: list[Recording], backup_dir: Path,
    music: Sequence[Music] = (), tunes: Mapping[str, Tune] | None = None, subtitles: Sequence[Subtitle] = (),
) -> Finished:
    """Back up the project, copy the timeline and add the zooms, the music and the subtitles to the copy. If anything fails, the copy is removed again.

    The tunes are the measured music files by name.
    """
    project = open_project(resolve, project_name)
    settings = original.GetSettings()
    size = int(settings["timelineResolutionWidth"]), int(settings["timelineResolutionHeight"])
    for recording in recordings:
        if recording.id in {zoom.recording for zoom, _ in zooms} and abs(recording.width / recording.height - size[0] / size[1]) > SAME_SHAPE:
            raise BuildError(f"{recording.path.name} has another shape than the timeline ({recording.width}x{recording.height} and {size[0]}x{size[1]}), so zooms cannot be placed")
    if subtitles:
        check_font(resolve)
    back_up(resolve.GetProjectManager(), project_name, backup_dir)
    name = free_name(project, f"{original.GetName()} finished")
    timeline = original.DuplicateTimeline(name)
    if not timeline:
        raise BuildError(f"Resolve did not copy the timeline {original.GetName()}")
    try:
        # Resolve only reads and changes the clips of the timeline that is open.
        if not project.SetCurrentTimeline(timeline):
            raise BuildError(f"Resolve did not open the timeline {name}")
        finished = read_pieces(timeline)
        parts, skipped, partial = _plan_parts([zoom for zoom, _ in zooms], finished.pieces, finished.frame_rate, recordings)
        placed: list[PlacedMusic] = []
        if music:
            taken = [(item.GetStart() - timeline.GetStartFrame(), item.GetEnd() - timeline.GetStartFrame()) for item in _music_items(timeline)]
            placed, silent, shortened = place_tunes(music, _all_footage(finished.pieces, finished.frame_rate, recordings), finished.frame_rate, tunes or {}, taken)
            skipped, partial = skipped + silent, partial + shortened
        lines: list[PlacedSubtitle] = []
        if subtitles:
            heard = _heard_footage(finished.pieces, finished.frame_rate, recordings)
            lines, unread, halved = place_subtitles(subtitles, heard, finished.frame_rate, timeline.GetEndFrame() - timeline.GetStartFrame())
            skipped, partial = skipped + unread, partial + halved
        done = {part.zoom.key for part in parts} | {part.music.key for part in placed} | {line.subtitle.key for line in lines}
        if not done:
            project.SetCurrentTimeline(original)
            project.GetMediaPool().DeleteTimelines([timeline])
        if parts:
            _add_zooms(project.GetMediaPool(), timeline, parts, finished.pieces, {zoom.key: view for zoom, view in zooms}, size, recordings)
        if placed:
            _add_music(project.GetMediaPool(), timeline, placed)
        if lines:
            add_subtitles(resolve, timeline, lines)
        for key in done:
            # What is left are the notes that nobody has carried out yet.
            timeline.DeleteMarkerByCustomData(key)
    except BaseException:
        project.SetCurrentTimeline(original)
        project.GetMediaPool().DeleteTimelines([timeline])
        raise
    return Finished(
        name if done else None, len({part.zoom.key for part in parts}), skipped, partial, len(placed), len({line.subtitle.key for line in lines}),
    )


def _plan_parts(
    zooms: list[Zoom], pieces: list[Piece], rate: Fraction, recordings: list[Recording],
) -> tuple[list[ZoomedPart], list[tuple[Zoom, str]], list[tuple[Zoom, str]]]:
    known = {path_key(recording.path): recording for recording in recordings}
    footage = _visible_footage(zooms, pieces, rate, known)
    problems = {shown.number: _problem(pieces[shown.number]) for shown in footage}
    shortest = SHORTEST_SECONDS * rate
    reasons: dict[str, str] = {}
    waiting = sorted(zooms, key=lambda zoom: (zoom.recording, zoom.start))
    while True:
        parts = zoomed_parts(waiting, footage, rate)
        good = [part for part in parts if not problems[part.footage.number]]
        refused = [zoom for zoom in waiting if _length(good, zoom) < shortest]
        # The zoom around a refused one goes on in its place. The innermost comes first, because that can make the outer one long enough.
        inner = next((zoom for zoom in reversed(refused) if _length(parts, zoom) and _is_inside(zoom, waiting)), None)
        for zoom in [inner] if inner else refused:
            reasons[zoom.key] = _why_refused(zoom, parts, problems, footage, rate) or _why_gone(zoom, pieces, known)
        if not inner:
            break
        waiting.remove(inner)
    done = [part for part in good if part.zoom.key not in reasons]
    skipped = [(zoom, reasons[zoom.key]) for zoom in zooms if zoom.key in reasons]
    partial = [
        (zoom, problem) for zoom in zooms if zoom.key not in reasons
        if (problem := next((problems[part.footage.number] for part in parts if part.zoom.key == zoom.key and problems[part.footage.number]), None))
    ]
    return done, skipped, partial


def _length(parts: list[ZoomedPart], zoom: Zoom) -> int:
    return sum(part.end - part.start for part in parts if part.zoom.key == zoom.key)


def _is_inside(zoom: Zoom, ordered: list[Zoom]) -> bool:
    """Whether it takes over from a zoom that started earlier."""
    return any(other.recording == zoom.recording and other.end > zoom.start for other in ordered[:ordered.index(zoom)])


def _why_refused(
    zoom: Zoom, parts: list[ZoomedPart], problems: dict[int, str | None], footage: list[Shown], rate: Fraction,
) -> str | None:
    """None when none of its footage can be seen."""
    problem = next((problems[part.footage.number] for part in parts if part.zoom.key == zoom.key and problems[part.footage.number]), None)
    if problem:
        return problem
    alone = zoomed_parts([zoom], footage, rate)
    if _length(alone, zoom) >= SHORTEST_SECONDS * rate:
        for part in parts:
            if part.zoom.key != zoom.key and any(part.start < own.end and part.end > own.start for own in alone):
                return f"the {part.zoom.size} zoom on {part.zoom.id} takes its place"
    return "less than half a second of its footage is left" if alone else None


def _source(piece: Piece, known: dict[str, Recording]) -> str | None:
    """The recording a piece shows."""
    return _recording(piece, known) if piece.media == "video" else None


def _recording(piece: Piece, known: dict[str, Recording]) -> str | None:
    recording = known.get(path_key(piece.path)) if piece.path else None
    return recording.id if recording else None


def _shows(piece: Piece, zoom: Zoom) -> bool:
    return piece.source_start / piece.frame_rate < zoom.end and piece.source_end / piece.frame_rate > zoom.start


def _why_gone(zoom: Zoom, pieces: list[Piece], known: dict[str, Recording]) -> str:
    left = [piece for piece in pieces if _source(piece, known) == zoom.recording and _shows(piece, zoom)]
    if not left:
        return "its footage is not on the timeline any more"
    if any(piece.speed > 0 for piece in left):
        return "other clips cover its footage"
    return "its footage is reversed or a freeze frame"


def _visible_footage(zooms: list[Zoom], pieces: list[Piece], rate: Fraction, known: dict[str, Recording]) -> list[Shown]:
    """The recordings as they are seen, without what another clip on a higher track covers."""
    sources = [_source(piece, known) for piece in pieces]
    zoomed = [piece.track for piece, source in zip(pieces, sources) if any(zoom.recording == source and _shows(piece, zoom) for zoom in zooms)]
    top = max(zoomed, default=0)
    # The zooms go above this track. What is higher stays in front of them, but a whole picture there would hide them.
    covers = [
        piece for piece, source in zip(pieces, sources)
        if piece.media == "video" and piece.kind != "transition" and (piece.track <= top or source)
    ]
    found = []
    for number, (piece, source) in enumerate(zip(pieces, sources)):
        if not source or piece.speed <= 0:
            continue
        for start, end in subtract([(piece.start, piece.end)], [(other.start, other.end) for other in covers if other.track > piece.track]):
            found.append(_part(piece, number, source, rate, start, end))
    return sorted(found, key=lambda shown: shown.start)


def _all_footage(pieces: list[Piece], rate: Fraction, recordings: list[Recording]) -> list[Shown]:
    """The recordings as they are seen or heard. Music also goes on while another clip covers them."""
    known = {path_key(recording.path): recording for recording in recordings}
    sources = [_recording(piece, known) for piece in pieces]
    return [_part(piece, number, source, rate, piece.start, piece.end) for number, (piece, source) in enumerate(zip(pieces, sources)) if source and piece.speed > 0]


def _heard_footage(pieces: list[Piece], rate: Fraction, recordings: list[Recording]) -> list[Shown]:
    """Where the voice is: the mic of each recording, or else its mix. The picture or other sound counts only without both."""
    by_recording: dict[str, list[Shown]] = {}
    for shown in _all_footage(pieces, rate, recordings):
        by_recording.setdefault(shown.recording, []).append(shown)
    heard: list[Shown] = []
    for footage in by_recording.values():
        tracks = ([shown for shown in footage if pieces[shown.number].audio_track == AUDIO_NAMES.index(name) + 1] for name in ("mic", "mix"))
        heard += next(filter(None, tracks), footage)
    return heard


def _part(piece: Piece, number: int, source: str, rate: Fraction, start: Fraction, end: Fraction) -> Shown:
    step = piece.frame_rate / rate * Fraction(round(piece.speed * 1000), 100_000)
    return Shown(source, start, end, piece.source_start + piece.rounding[0] + (start - piece.start) * step, step, piece.frame_rate, number)


def _problem(piece: Piece) -> str | None:
    """Why a copy of this footage would not look like the clip of the user."""
    if piece.speed != 100:
        return "you changed the speed there"
    if piece.fusion_comps:
        return "the clip has a Fusion effect"
    properties = piece.item.GetProperties() or {}
    if any(abs(properties.get(name, usual) - usual) > CLOSE for name, usual in UNTOUCHED.items()):
        return "you already zoomed, moved or changed the picture there"
    return None


def _add_zooms(pool, timeline, parts: list[ZoomedPart], pieces: list[Piece], views: dict[str, View | Highlight], size: tuple[int, int], recordings: list[Recording]) -> None:
    origin, rate = timeline.GetStartFrame(), float(timeline.GetSettings()["timelineFrameRate"])
    sizes = {recording.id: (recording.width, recording.height) for recording in recordings}
    track = _free_track(timeline, max(pieces[part.footage.number].track for part in parts) + 1)
    items = [
        {
            "mediaPoolItem": pieces[part.footage.number].item.GetMediaPoolItem(), "mediaType": 1, "trackIndex": track,
            "startFrame": part.source_start, "endFrame": part.source_end, "recordFrame": origin + part.start,
        }
        for part in parts
    ]
    if not pool.AppendToTimeline(items):
        raise BuildError("Resolve refused the zooms")
    placed = timeline.GetItemListInTrack("video", track) or []
    if len(placed) != len(parts):
        raise BuildError(f"Resolve placed {len(placed)} of {len(parts)} zooms")
    before = None
    for item, part in zip(placed, parts):
        at = f"{part.zoom.id} (frame {part.start})"
        if item.GetStart() != origin + part.start or abs(item.GetEnd() - origin - part.end) > 1 or item.GetSourceStartFrame() != part.source_start:
            raise BuildError(f"the zoom on {at} is not where it should be")
        # What is already zoomed goes on from there, also over a cut.
        before = before if before and before.end == part.start else None
        view, old = views[part.zoom.key], views[before.zoom.key] if before else FULL
        is_new, before = not before or before.zoom.key != part.zoom.key, part
        # The copy would otherwise lose the colors the user has set.
        if not pieces[part.footage.number].item.CopyGrades([item]):
            raise BuildError(f"Resolve did not copy the colors to the zoom on {at}")
        if isinstance(view, Highlight):
            highlight(item, _boxes(view, part), _shares(view.boxes[0][1]), view.factor, sizes[part.zoom.recording], rate, is_new)
            continue
        wanted = {
            "ZoomX": view.factor, "ZoomY": view.factor,
            "Pan": (0.5 - view.center[0]) * (view.factor - 1) * size[0], "Tilt": (view.center[1] - 0.5) * (view.factor - 1) * size[1],
        }
        item.SetProperties(wanted)
        found = item.GetProperties() or {}
        if any(abs(found.get(name, 0.0) - value) > max(CLOSE, abs(value) * CLOSE) for name, value in wanted.items()):
            raise BuildError(f"Resolve did not zoom {at} as asked")
        if is_new:
            ease_view(item, FULL if isinstance(old, Highlight) else old, view, rate)


def _shares(box: Box) -> Shares:
    return tuple(edge / 100 for edge in box)


def _boxes(view: Highlight, part: ZoomedPart) -> list[tuple[int, Shares]]:
    """The boxes as shares of the picture, with the frame of the clip from which each one counts."""
    boxes = [(max(round(part.footage.frame(seconds)) - part.start, 0), _shares(box)) for seconds, box in view.boxes]
    current = max((number for number, (first, _) in enumerate(boxes) if not first), default=0)
    return [entry for entry in boxes[current:] if entry[0] < part.end - part.start or entry is boxes[current]]


def _music_track(timeline) -> int | None:
    names = _track_names(timeline, "audio")
    return names.index(MUSIC_TRACK) + 1 if MUSIC_TRACK in names else None


def _music_items(timeline) -> list:
    """What the user has already put on the music track."""
    track = _music_track(timeline)
    return (timeline.GetItemListInTrack("audio", track) or []) if track else []


def _add_music(pool, timeline, placed: list[PlacedMusic]) -> None:
    track = _music_track(timeline)
    if not track:
        if not timeline.AddTrack("audio", "stereo"):
            raise BuildError("Resolve did not add a track for the music")
        track = timeline.GetTrackCount("audio")
        timeline.SetTrackName("audio", track, MUSIC_TRACK)
    is_locked = timeline.GetIsTrackLocked("audio", track)
    timeline.SetTrackLock("audio", track, False)
    if not timeline.GetIsTrackEnabled("audio", track):
        # What the user has silenced with the track stays silent.
        for item in timeline.GetItemListInTrack("audio", track) or []:
            if not item.SetClipEnabled(False):
                raise BuildError("Resolve did not turn off your own clips on the music track")
        timeline.SetTrackEnable("audio", track, True)
    clips = _joined(placed)
    items = add_sounds(pool, known_clips(pool), timeline, [part.sound for part in clips], track, "pieces of music")
    for item, part in zip(items, clips):
        if abs(item.GetDuration() - part.sound.length) > 2:
            raise BuildError(f"{part.music.file} does not have the length it should have")
        item.SetProperties({"AudioVolume": part.gain})
        if abs((item.GetProperties() or {}).get("AudioVolume", 0.0) - part.gain) > CLOSE:
            raise BuildError(f"Resolve did not set the volume of {part.music.file}")
        if not item.SetFades({"FadeIn": part.fade_in, "FadeOut": part.fade_out}):
            raise BuildError(f"Resolve did not fade {part.music.file}")
    timeline.SetTrackLock("audio", track, is_locked)


def _joined(placed: list[PlacedMusic]) -> list[PlacedMusic]:
    """Pieces that go on without a fade become one clip. Two clips can have a hole of a frame between them."""
    clips: list[PlacedMusic] = []
    for part in placed:
        if clips and not clips[-1].fade_out and not part.fade_in:
            before = clips.pop()
            part = replace(before, sound=replace(before.sound, length=before.sound.length + part.sound.length), fade_out=part.fade_out)
        clips.append(part)
    return clips


def _free_track(timeline, wanted: int) -> int:
    """An empty video track above the footage. Everything above it moves up, so pictures and titles stay in front of the zooms."""
    count = timeline.GetTrackCount("video")
    names = _track_names(timeline)
    if not timeline.AddTrack("video") or timeline.GetTrackCount("video") != count + 1:
        raise BuildError("Resolve did not add a video track")
    for track in range(count, wanted - 1, -1):
        is_enabled, is_locked = timeline.GetIsTrackEnabled("video", track), timeline.GetIsTrackLocked("video", track)
        timeline.SetTrackLock("video", track, False)
        items = timeline.GetItemListInTrack("video", track) or []
        before = [(item.GetName(), item.GetStart(), item.GetEnd()) for item in items]
        if items:
            timeline.MoveItems(items, {"trackIndex": track + 1, "startFrame": items[0].GetStart()}, False)
        moved = timeline.GetItemListInTrack("video", track + 1) or []
        if [(item.GetName(), item.GetStart(), item.GetEnd()) for item in moved] != before:
            raise BuildError(f"Resolve did not move the video track {names[track - 1]} up to make room for the zooms")
        timeline.SetTrackName("video", track + 1, names[track - 1])
        timeline.SetTrackEnable("video", track + 1, is_enabled)
        timeline.SetTrackLock("video", track + 1, is_locked)
    timeline.SetTrackEnable("video", wanted, True)
    timeline.SetTrackName("video", wanted, ZOOM_TRACK)
    return wanted


def _track_names(timeline, media: str = "video") -> list[str]:
    return [timeline.GetTrackName(media, track) for track in range(1, timeline.GetTrackCount(media) + 1)]
