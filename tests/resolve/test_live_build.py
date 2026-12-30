"""Build timelines in the running Resolve. Only runs with ROUGHCUT_RESOLVE_TESTS=1."""

import subprocess
import zipfile

import pytest
from scratch import SCRATCH, live

from roughcut.errors import BuildError, RecordingError
from roughcut.media.probe import probe_recording
from roughcut.plan.sounds import place_sounds
from roughcut.plan.spans import Pin, Span
from roughcut.resolve.build_timeline import build_timeline
from roughcut.schemas.edit_plan import Marker, Sfx

pytestmark = live

TRACK_NAMES = ["Backup mix", "Mic", "Game", "SFX", "Music"]


@pytest.fixture(scope="module")
def recordings(make_obs_file, tmp_path_factory):
    folder = tmp_path_factory.mktemp("live media")
    rates = {"one.mkv": "60", "two.mp4": "60", "ntsc.mkv": "60000/1001"}
    paths = [make_obs_file(folder / name, seconds=4, rate=rate, size="640x360") for name, rate in rates.items()]
    return [probe_recording(path, f"rec{number:02d}") for number, path in enumerate(paths, start=1)]


def snapshot(project) -> dict[str, list]:
    timelines = (project.GetTimelineByIndex(index) for index in range(1, project.GetTimelineCount() + 1))
    return {timeline.GetName(): placed(timeline, "video", 1) for timeline in timelines}


def placed(timeline, kind: str, track: int) -> list[tuple[int, int]]:
    return [(item.GetStart(), item.GetEnd()) for item in timeline.GetItemListInTrack(kind, track) or []]


def test_cuts_tracks_and_names(resolve, recordings, tmp_path):
    one, two, _ = recordings
    spans = [Span(one, 0, 69), Span(one, 171, 240), Span(two, 30, 90)]
    project = resolve.GetProjectManager().GetCurrentProject()
    before = snapshot(project)

    markers = [
        Marker(id="rec01_seg_0001", kind=kind, note=f"{kind} idea", recording=recording, at=at)
        for kind, recording, at in (("meme", "rec01", 0.0), ("zoom", "rec01", 3.0), ("music", "rec01", 3.0), ("other", "rec02", 1.0))
    ]
    name = build_timeline(resolve, SCRATCH, "live cut", spans, tmp_path, markers)
    timeline = project.GetCurrentTimeline()
    assert timeline.GetName() == name
    assert float(timeline.GetSettings()["timelineFrameRate"]) == 60  # the scratch project itself is 24

    edges = [(216000, 216069), (216069, 216138), (216138, 216198)]
    assert placed(timeline, "video", 1) == edges
    assert [placed(timeline, "audio", track) for track in range(1, 6)] == [edges, edges, edges, [], []]
    items = timeline.GetItemListInTrack("video", 1)
    assert [item.GetSourceStartFrame() for item in items] == [0, 171, 30]
    assert [item.GetName() for item in items] == ["one.mkv", "one.mkv", "two.mp4"]
    assert [timeline.GetTrackName("audio", track) for track in range(1, 6)] == TRACK_NAMES
    assert [timeline.GetIsTrackEnabled("audio", track) for track in range(1, 6)] == [False, True, True, True, True]
    assert len(list(tmp_path.glob("*.drp"))) == 1
    assert {round(frame): (marker["color"], marker["name"], marker["note"]) for frame, marker in timeline.GetMarkers().items()} == {
        0: ("Blue", "meme", "meme idea"), 78: ("Pink", "zoom", "zoom idea"), 79: ("Purple", "music", "music idea"), 168: ("Sand", "other", "other idea"),
    }

    again = build_timeline(resolve, SCRATCH, "live cut", spans[:1], tmp_path)
    assert again == f"{name} (2)"
    assert snapshot(project) == before | {name: edges, again: edges[:1]}


def test_remuxed_60_fps_recording_is_refused_and_builds_after_the_repair(
    resolve, make_obs_file, remux_to_mp4, run_suggested_repair, tmp_path,
):
    """Resolve would read the remux as 59.94 fps."""
    remuxed = remux_to_mp4(make_obs_file(tmp_path / "clip.mkv", seconds=20, size="640x360"))
    with pytest.raises(RecordingError, match="Resolve would read the wrong frame rate") as error:
        probe_recording(remuxed, "rec01")
    repaired = probe_recording(run_suggested_repair(str(error.value)), "rec01")
    assert (repaired.rate_name, repaired.frame_count) == ("60", 1200)
    build_timeline(resolve, SCRATCH, "repaired", [Span(repaired, 60, 120), Span(repaired, 1140, 1200)], tmp_path)


@pytest.mark.parametrize("case", ["past the end", "zero length", "refused frame rate"])
def test_failed_build_leaves_the_project_as_it_was(resolve, recordings, tmp_path, case):
    one, _, ntsc = recordings
    spans = {
        "past the end": [Span(one, 200, 400)],
        "zero length": [Span(one, 0, 30), Span(one, 50, 50)],
        "refused frame rate": [Span(ntsc, 0, 60)],
    }[case]
    project = resolve.GetProjectManager().GetCurrentProject()
    build_timeline(resolve, SCRATCH, "before", [Span(one, 0, 30)], tmp_path)
    before, current = snapshot(project), project.GetCurrentTimeline().GetName()
    with pytest.raises(BuildError):
        build_timeline(resolve, SCRATCH, "broken", spans, tmp_path)
    assert snapshot(project) == before
    assert project.GetCurrentTimeline().GetName() == current


def test_backup_holds_work_that_was_not_saved_yet(resolve, recordings, tmp_path):
    manager = resolve.GetProjectManager()
    project = manager.GetCurrentProject()
    spans = [Span(recordings[0], 0, 30)]

    def backed_up(folder: str, timeline: str) -> bool:
        """Build once and look for a timeline name in the backup made just before."""
        assert project.GetMediaPool().CreateEmptyTimeline(timeline)
        if folder == "saved":
            assert manager.SaveProject()
        build_timeline(resolve, SCRATCH, "backup check", spans, tmp_path / folder)
        with zipfile.ZipFile(next((tmp_path / folder).glob("*.drp"))) as backup:
            return any(timeline.encode() in backup.read(name) for name in backup.namelist())

    assert backed_up("saved", "SAVED_WORK"), "the name is not readable in a .drp, so this test proves nothing"
    assert backed_up("unsaved", "UNSAVED_WORK")


SOUNDS = {"stereo.wav": (1.0, 48000, 2), "mono.wav": (0.5, 44100, 1), "short.wav": (0.02, 48000, 1), "long.mp3": (9.0, 48000, 2)}


@pytest.fixture(scope="module")
def library(tmp_path_factory):
    folder = tmp_path_factory.mktemp("live sounds")
    for name, (seconds, rate, channels) in SOUNDS.items():
        source = f"sine=frequency=440:sample_rate={rate}:duration={seconds}"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, "-ac", str(channels), str(folder / name)], check=True)
    return folder


def sounds_at(spans, library, *wanted: tuple[str, float]):
    sfx = [Sfx(id="rec01_seg_0001", file=file, reason="test", recording="rec01", at=at) for file, at in wanted]
    return place_sounds(sfx, spans, {name: [(0.0, seconds)] for name, (seconds, _, _) in SOUNDS.items()}, library)


def test_sounds_on_their_tracks(resolve, recordings, library, tmp_path):
    """Three at once, one that is free again on the first track, one frame of a long one, and an empty music track at the end."""
    spans = [Span(recordings[0], 0, 240)]
    wanted = [("stereo.wav", 0.0), ("mono.wav", 0.5), ("stereo.wav", 0.75), ("short.wav", 1.5), ("long.mp3", 3.0), ("long.mp3", 239 / 60)]
    build_timeline(resolve, SCRATCH, "live sounds", spans, tmp_path, sounds=sounds_at(spans, library, *wanted))
    timeline = resolve.GetProjectManager().GetCurrentProject().GetCurrentTimeline()
    names = [timeline.GetTrackName("audio", track) for track in range(1, timeline.GetTrackCount("audio") + 1)]
    assert names == ["Backup mix", "Mic", "Game", "SFX", "SFX 2", "SFX 3", "Music"]
    found = [[(start - 216000, end - start) for start, end in placed(timeline, "audio", track)] for track in range(4, 8)]
    starts = [[start for start, _ in track] for track in found]
    assert starts == [[0, 90, 180], [30, 239], [45], []]
    for (start, length), wanted_length in zip([*found[0], *found[1], *found[2]], (60, 1, 60, 30, 1, 60)):
        assert wanted_length <= length <= wanted_length + 2, f"the sound at frame {start} has {length} frames"
    # A sound cannot be shorter than one frame of the project, which has 24 fps here.
    assert timeline.GetEndFrame() <= 216241


def test_sound_with_marks_in_the_media_pool(resolve, recordings, library, tmp_path):
    """Editors set in and out points there while they listen. The plan means the whole sound."""
    spans = [Span(recordings[0], 0, 240)]
    sounds = sounds_at(spans, library, ("stereo.wav", 0.5))
    build_timeline(resolve, SCRATCH, "live marks", spans, tmp_path, sounds=sounds)
    project = resolve.GetProjectManager().GetCurrentProject()
    clip = project.GetCurrentTimeline().GetItemListInTrack("audio", 4)[0].GetMediaPoolItem()
    assert clip.SetMarkInOut(6, 12, "all")
    try:
        build_timeline(resolve, SCRATCH, "live marks", spans, tmp_path, sounds=sounds)
        start, end = placed(project.GetCurrentTimeline(), "audio", 4)[0]
        assert (start, 60 <= end - start <= 62) == (216030, True)
    finally:
        clip.ClearMarkInOut("all")


def test_longest_script_fits_in_its_marker(resolve, recordings, tmp_path):
    """800 characters and ten block IDs for the cold open."""
    note = "\u00e9\U0001f3ae" * 400 + "\nCold open ideas: " + ", ".join(["rec01_gap_0001_10"] * 10)
    build_timeline(resolve, SCRATCH, "live script", [Span(recordings[0], 0, 60)], tmp_path, [Pin("intro", "intro", note, "rec01", 0.0)])
    markers = resolve.GetProjectManager().GetCurrentProject().GetCurrentTimeline().GetMarkers()
    assert [marker["note"] for marker in markers.values()] == [note]
