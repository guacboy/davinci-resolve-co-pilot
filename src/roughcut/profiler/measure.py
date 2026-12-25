"""Measure finished videos and combine them into profiles."""

import hashlib
import tempfile
from fractions import Fraction
from pathlib import Path

from roughcut.config import Reference, ReferenceVideo
from roughcut.errors import PlanError, ProfileError, RecordingError, RoughcutError
from roughcut.ingest.loudness import find_silences, measure_levels
from roughcut.ingest.transcribe import Transcriber
from roughcut.media.probe import read_streams, video_seconds
from roughcut.media.recordings import list_videos
from roughcut.profiler.combine import average
from roughcut.profiler.picture import Picture, measure_picture, read_picture
from roughcut.profiler.separation import Separator, read_sound
from roughcut.profiler.sound import measure_events, measure_speech
from roughcut.schemas.style_profile import CreatorProfile, Metrics, TargetProfile, VideoProfile, WeightedCreator, WeightedVideo
from roughcut.timebase import snap_rate

METHOD = 1  # raise this when a metric is measured differently, so cached results are measured again
EXTENSIONS = {".mkv", ".mp4", ".mov", ".webm"}
SHORTEST_VIDEO_SECONDS = 10
HIGHEST_REAL_RATE = 240
CUT_OFF_SECONDS = 0.5
QUIET_VOICE_DB = -50.0  # only decides where long videos are divided for speech recognition
FINGERPRINT_BYTES = 1 << 20


def profile_creator(
    reference: Reference, folder: Path, transcriber: Transcriber, separator: Separator, seen: dict[str, str],
) -> CreatorProfile | None:
    """Measure every video of a creator. Videos that cannot be used are named and skipped.

    seen holds the fingerprints of all videos so far, because a copy would count twice.
    """
    if not reference.folder.is_dir():
        raise ProfileError(f"references.{reference.creator}: folder not found: {reference.folder}")
    settings = {name.lower(): video for name, video in reference.videos.items()}
    # Videos with settings come first, so a copy never takes their place.
    paths = sorted(list_videos(reference.folder, EXTENSIONS), key=lambda path: (path.name.lower() not in settings, path.name.lower()))
    unknown = set(settings) - {path.name.lower() for path in paths}
    if unknown:
        raise ProfileError(f"references.{reference.creator}: not in {reference.folder}: {', '.join(sorted(unknown))}")

    measured: list[tuple[WeightedVideo, Metrics]] = []
    for path in paths:
        try:
            profile = profile_video(path, folder / "videos" / f"{path.name}.json", transcriber, separator)
        except RoughcutError as error:
            print(f"skipped: {error}")
            continue
        twin = seen.setdefault(profile.fingerprint, str(path))
        if twin != str(path):
            print(f"skipped: {path.name} is a copy of {twin}")
            continue
        chosen = settings.get(path.name.lower(), ReferenceVideo())
        metrics = profile.metrics.model_copy(update={"hook_seconds": chosen.hook_seconds})
        measured.append((WeightedVideo(file_name=path.name, weight=chosen.weight), metrics))
    if not measured:
        return None
    combined = average([(metrics, video.weight) for video, metrics in measured])
    creator = CreatorProfile(creator=reference.creator, videos=[video for video, _ in measured], metrics=combined)
    creator.save(folder / "reference_profile.json")
    return creator


def make_target(profiles: list[tuple[CreatorProfile, float]]) -> TargetProfile:
    return TargetProfile(
        creators=[WeightedCreator(creator=profile.creator, weight=weight) for profile, weight in profiles],
        metrics=average([(profile.metrics, weight) for profile, weight in profiles]),
    )


def profile_video(path: Path, cache: Path, transcriber: Transcriber, separator: Separator) -> VideoProfile:
    file = path.stat()
    current = {
        "method": METHOD, "speech_model": transcriber.model_name, "language": transcriber.language,
        "file_size": file.st_size, "modified_ns": file.st_mtime_ns,
    }
    try:
        cached = VideoProfile.load(cache)
        if cached.model_dump(include=set(current)) == current:
            _warn_if_cut_off(cached)
            return cached
    except PlanError:
        pass  # not measured yet, damaged or from an older version

    print(f"measuring {path.name}", flush=True)
    # The first of each kind. A cover picture is stored like a video.
    streams = {
        stream["codec_type"]: stream for stream in reversed(read_streams(path)) if not stream.get("disposition", {}).get("attached_pic")
    }
    if "video" not in streams:
        raise ProfileError(f"{path.name}: has no picture")
    video = streams["video"]
    picture = read_picture(path, _frame_rate(path, video))
    if picture.duration < SHORTEST_VIDEO_SECONDS:
        raise ProfileError(f"{path.name}: is shorter than {SHORTEST_VIDEO_SECONDS} seconds")
    cache.parent.mkdir(parents=True, exist_ok=True)
    sound = _measure_sound(path, picture, cache.parent, transcriber, separator) if "audio" in streams else {}
    profile = VideoProfile(
        **current, file_name=path.name, fingerprint=_fingerprint(path), duration=round(picture.duration, 2),
        missing_seconds=round(max(_expected_seconds(path, video) - picture.duration, 0), 1),
        webcam_found=picture.webcam_found, ignored_game_changes=len(picture.times("game")), metrics=Metrics(**measure_picture(picture), **sound),
    )
    profile.save(cache)
    _warn_if_cut_off(profile)
    return profile


def _frame_rate(path: Path, video: dict) -> Fraction:
    """Some files with a variable rate claim 1000 or 90000, and then the average is right."""
    for name in ("r_frame_rate", "avg_frame_rate"):
        above, below = map(int, video[name].split("/"))
        if below and 0 < above / below <= HIGHEST_REAL_RATE:
            return snap_rate(Fraction(above, below))
    raise ProfileError(f"{path.name}: has no usable frame rate")


def _expected_seconds(path: Path, video: dict) -> float:
    try:
        return float(video_seconds(path, video))
    except RecordingError:
        return 0.0  # the file does not say


def _warn_if_cut_off(profile: VideoProfile) -> None:
    if profile.missing_seconds > CUT_OFF_SECONDS:
        print(
            f"warning: {profile.file_name} ends {profile.missing_seconds:g} seconds too early, so it looks incomplete. "
            "Only the part that exists was measured"
        )


def _measure_sound(path: Path, picture: Picture, folder: Path, transcriber: Transcriber, separator: Separator) -> dict[str, float | None]:
    with tempfile.TemporaryDirectory(dir=folder) as temporary:
        sound = read_sound(path, Path(temporary))
    if sound is None:
        return {}
    voice, others = separator.split(sound)
    voice_levels, other_levels = (measure_levels(samples, picture.duration) for samples in (voice, others))
    words = transcriber.words(voice, find_silences(voice_levels, QUIET_VOICE_DB))
    return measure_speech(words, voice_levels, picture.duration) | measure_events(
        other_levels, voice_levels, picture.times("cut", "zoom"), picture.duration,
    )


def _fingerprint(path: Path) -> str:
    """Hash of the size, beginning and end. Reading a whole video would take long."""
    size = path.stat().st_size
    found = hashlib.sha256(str(size).encode())
    with path.open("rb") as file:
        found.update(file.read(FINGERPRINT_BYTES))
        file.seek(max(size - FINGERPRINT_BYTES, 0))
        found.update(file.read())
    return found.hexdigest()
