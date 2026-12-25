"""Build timelines in the running Resolve. Only runs with ROUGHCUT_RESOLVE_TESTS=1.

Everything happens in a scratch project, which is deleted afterwards. The tests refuse to start when
another project is open or a scratch project is left over from an earlier run.
"""

import os
import zipfile

import pytest

from roughcut.errors import BuildError, RecordingError
from roughcut.media.probe import probe_recording
from roughcut.plan.spans import Span
from roughcut.resolve.bridge import connect
from roughcut.resolve.build_timeline import build_timeline

pytestmark = pytest.mark.skipif(os.environ.get("ROUGHCUT_RESOLVE_TESTS") != "1", reason="set ROUGHCUT_RESOLVE_TESTS=1")

SCRATCH = "ROUGHCUT_TEST_SCRATCH"
PLACEHOLDER = "ROUGHCUT_TEST_PLACEHOLDER"  # Resolve closes a project only when it can open another
EMPTY_PROJECT = "Untitled Project"
TRACK_NAMES = ["Backup mix", "Mic", "Game", "SFX", "Music"]


def is_empty(project) -> bool:
    root = project.GetMediaPool().GetRootFolder()
    contents = project.GetTimelineCount() or root.GetClipList() or root.GetSubFolderList()
    return project.GetName() == EMPTY_PROJECT and not contents


@pytest.fixture(scope="module")
def resolve():
    found = connect()
    manager = found.GetProjectManager()
    current = manager.GetCurrentProject()
    if current and not is_empty(current):
        pytest.exit(f"close the open project first: {current.GetName()}", returncode=1)
    leftovers = {SCRATCH, PLACEHOLDER} & set(manager.GetProjectListInCurrentFolder())
    if leftovers:
        pytest.exit(f"delete these projects first: {leftovers}", returncode=1)
    project = manager.CreateProject(SCRATCH)
    assert project, "Resolve did not create the scratch project"
    assert manager.SaveProject()  # Resolve cannot export a project that was never saved
    yield found
    placeholder = manager.CreateProject(PLACEHOLDER)
    manager.CloseProject(project)
    manager.DeleteProject(SCRATCH)
    manager.CloseProject(placeholder)
    # A placeholder that was never saved disappears on its own.
    if PLACEHOLDER in manager.GetProjectListInCurrentFolder():
        manager.DeleteProject(PLACEHOLDER)
    assert not {SCRATCH, PLACEHOLDER} & set(manager.GetProjectListInCurrentFolder())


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

    name = build_timeline(resolve, SCRATCH, "live cut", spans, tmp_path)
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
