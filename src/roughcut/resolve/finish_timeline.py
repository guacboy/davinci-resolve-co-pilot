"""Carry out the director's zooms on a copy of the timeline the user has adjusted. The user's own timeline is never changed."""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from pathlib import Path

from roughcut.diff.classify import path_key
from roughcut.errors import BuildError
from roughcut.intervals import subtract
from roughcut.plan.zooms import SHORTEST_SECONDS, Shown, View, ZoomedPart, zoomed_parts
from roughcut.resolve.project import back_up, free_name, open_project
from roughcut.resolve.read_timeline import Piece, read_pieces
from roughcut.resolve.tracks import ZOOM_TRACK
from roughcut.schemas.edit_plan import Zoom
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
    skipped: list[tuple[Zoom, str]]  # with the reason. Their markers stay.
    partial: list[tuple[Zoom, str]]  # carried out, but not everywhere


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
    resolve, project_name: str, original, zooms: Sequence[tuple[Zoom, View]], recordings: list[Recording], backup_dir: Path,
) -> Finished:
    """Back up the project, copy the timeline and add the zooms to the copy. If anything fails, the copy is removed again."""
    project = open_project(resolve, project_name)
    settings = original.GetSettings()
    size = int(settings["timelineResolutionWidth"]), int(settings["timelineResolutionHeight"])
    for recording in recordings:
        if recording.id in {zoom.recording for zoom, _ in zooms} and abs(recording.width / recording.height - size[0] / size[1]) > SAME_SHAPE:
            raise BuildError(f"{recording.path.name} has another shape than the timeline ({recording.width}x{recording.height} and {size[0]}x{size[1]}), so zooms cannot be placed")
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
        if not parts:
            project.SetCurrentTimeline(original)
            project.GetMediaPool().DeleteTimelines([timeline])
        else:
            _add_zooms(project.GetMediaPool(), timeline, parts, finished.pieces, {zoom.key: view for zoom, view in zooms}, size)
        for key in {part.zoom.key for part in parts}:
            # What is left are the notes that nobody has carried out yet.
            timeline.DeleteMarkerByCustomData(key)
    except BaseException:
        project.SetCurrentTimeline(original)
        project.GetMediaPool().DeleteTimelines([timeline])
        raise
    return Finished(name if parts else None, len({part.zoom.key for part in parts}), skipped, partial)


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
    recording = known.get(path_key(piece.path)) if piece.media == "video" and piece.path else None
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
        step = piece.frame_rate / rate * Fraction(round(piece.speed * 1000), 100_000)
        first = piece.source_start + piece.rounding[0]
        for start, end in subtract([(piece.start, piece.end)], [(other.start, other.end) for other in covers if other.track > piece.track]):
            found.append(Shown(source, start, end, first + (start - piece.start) * step, step, piece.frame_rate, number))
    return sorted(found, key=lambda shown: shown.start)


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


def _add_zooms(pool, timeline, parts: list[ZoomedPart], pieces: list[Piece], views: dict[str, View], size: tuple[int, int]) -> None:
    origin = timeline.GetStartFrame()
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
    for item, part in zip(placed, parts):
        at = f"{part.zoom.id} (frame {part.start})"
        if item.GetStart() != origin + part.start or abs(item.GetEnd() - origin - part.end) > 1 or item.GetSourceStartFrame() != part.source_start:
            raise BuildError(f"the zoom on {at} is not where it should be")
        view = views[part.zoom.key]
        wanted = {
            "ZoomX": view.factor, "ZoomY": view.factor,
            "Pan": (0.5 - view.center[0]) * (view.factor - 1) * size[0], "Tilt": (view.center[1] - 0.5) * (view.factor - 1) * size[1],
        }
        item.SetProperties(wanted)
        found = item.GetProperties() or {}
        if any(abs(found.get(name, 0.0) - value) > max(CLOSE, abs(value) * CLOSE) for name, value in wanted.items()):
            raise BuildError(f"Resolve did not zoom {at} as asked")
        # The copy would otherwise lose the colors the user has set.
        if not pieces[part.footage.number].item.CopyGrades([item]):
            raise BuildError(f"Resolve did not copy the colors to the zoom on {at}")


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


def _track_names(timeline) -> list[str]:
    return [timeline.GetTrackName("video", track) for track in range(1, timeline.GetTrackCount("video") + 1)]
