"""Zooms on a copy of an edited timeline, in the running Resolve. Only runs with ROUGHCUT_RESOLVE_TESTS=1."""

import cv2
import numpy as np
import pytest
from scratch import SCRATCH, live

from roughcut.diff.final_cut import make_final_cut
from roughcut.media.probe import probe_recording
from roughcut.plan.spans import Span
from roughcut.plan.zooms import webcam_view
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.finish_timeline import finish_timeline
from roughcut.resolve.project import timelines
from roughcut.resolve.read_timeline import read_pieces
from roughcut.schemas.edit_plan import Zoom

pytestmark = live

WEBCAM = [75, 75, 100, 100]  # a white corner in every recording
GAME_AND_WEBCAM = "drawbox=x=480:y=270:w=160:h=90:c=white:t=fill"
CUTS = [(1, 0, 300), (1, 360, 660)]


@pytest.fixture(scope="module")
def recordings(make_obs_file, tmp_path_factory):
    folder = tmp_path_factory.mktemp("zoom footage")
    rates = {"one.mkv": "60", "two.mkv": "60", "ntsc.mkv": "60000/1001"}
    paths = [make_obs_file(folder / name, seconds=12, rate=rate, size="640x360", video_filter=GAME_AND_WEBCAM) for name, rate in rates.items()]
    return [probe_recording(path, f"rec{number:02d}") for number, path in enumerate(paths, start=1)]


@pytest.fixture(scope="module")
def project(resolve):
    project = resolve.GetProjectManager().GetCurrentProject()
    assert project.SetSetting("timelineFrameRate", "60")
    return project


@pytest.fixture
def build(resolve, project, recordings, tmp_path):
    """Build a timeline and make it the only one in the project."""
    def run(cuts=CUTS, size=None):
        old = timelines(project)
        build_timeline(resolve, SCRATCH, "edited", [Span(recordings[number - 1], start, end) for number, start, end in cuts], tmp_path)
        if old:
            project.GetMediaPool().DeleteTimelines(old)
        timeline = project.GetCurrentTimeline()
        if size:
            timeline.SetSettings({"useCustomSettings": "1", "timelineResolutionWidth": str(size[0]), "timelineResolutionHeight": str(size[1])})
            settings = timeline.GetSettings()
            assert (int(settings["timelineResolutionWidth"]), int(settings["timelineResolutionHeight"])) == size
        return timeline

    return run


@pytest.fixture
def finish(resolve, recordings, tmp_path):
    def run(timeline, *zooms):
        views = [(zoom, webcam_view(WEBCAM, zoom.size)) for zoom in zooms]
        return finish_timeline(resolve, SCRATCH, timeline, views, recordings, tmp_path / "backup")

    return run


def zoom(start: float, end: float, recording: int = 1, size: str = "medium") -> Zoom:
    return Zoom(id=f"rec{recording:02d}_seg_0001", size=size, recording=f"rec{recording:02d}", start=start, end=end, at=start)


def items(timeline, track: int, kind: str = "video") -> list[tuple]:
    origin = timeline.GetStartFrame()
    return [(item.GetType(), item.GetName(), item.GetStart() - origin, item.GetEnd() - origin) for item in timeline.GetItemListInTrack(kind, track) or []]


def places(timeline, track: int) -> list[tuple[int, int]]:
    return [place[2:] for place in items(timeline, track)]


def everything(timeline) -> list:
    return [(kind, track, items(timeline, track, kind)) for kind in ("video", "audio") for track in range(1, timeline.GetTrackCount(kind) + 1)]


def overlay(project, timeline, clip_of: int, *spans: tuple[int, int, int]) -> list:
    """Clips with sound on video track 2: source start, source end and timeline frame."""
    assert timeline.AddTrack("video")
    clip = timeline.GetItemListInTrack("video", 1)[clip_of].GetMediaPoolItem()
    placed = project.GetMediaPool().AppendToTimeline([
        {"mediaPoolItem": clip, "startFrame": start, "endFrame": end, "trackIndex": 2, "recordFrame": timeline.GetStartFrame() + at} for start, end, at in spans
    ])
    assert placed and len(items(timeline, 2)) == len(spans)
    return timeline.GetItemListInTrack("video", 2)


def timecode(frame: int) -> str:
    seconds, rest = divmod(frame, 60)
    return f"{seconds // 3600:02d}:{seconds // 60 % 60:02d}:{seconds % 60:02d}:{rest:02d}"


def white_area(project, timeline, frame: int, path) -> list[float]:
    """Edges of the white corner in a picture that Resolve rendered, in percent."""
    assert project.SetCurrentTimeline(timeline)
    assert timeline.SetCurrentTimecode(timecode(timeline.GetStartFrame() + frame))
    assert project.ExportCurrentFrameAsStill(str(path))
    picture = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)
    rows, columns = np.where(picture > 200)
    height, width = picture.shape
    return [columns.min() * 100 / width, rows.min() * 100 / height, (columns.max() + 1) * 100 / width, (rows.max() + 1) * 100 / height]


@pytest.mark.parametrize("size", [(1920, 1080), (3840, 2160)], ids=["HD", "4K"])
@pytest.mark.parametrize(("name", "edges"), [("medium", [50, 50, 100, 100]), ("large", [37.5, 37.5, 100, 100])])
def test_rendered_picture_shows_the_larger_webcam(build, finish, project, tmp_path, size, name, edges):
    original = build(size=size)
    result = finish(original, zoom(1, 3, size=name))
    made = project.GetCurrentTimeline()
    assert (made.GetName(), result.zooms, result.skipped) == (f"{original.GetName()} finished", 1, [])
    assert places(made, 2) == [(60, 180)]
    assert white_area(project, made, 120, tmp_path / "zoomed.png") == pytest.approx(edges, abs=0.5)
    assert white_area(project, made, 200, tmp_path / "after.png") == pytest.approx(WEBCAM, abs=0.5)
    assert white_area(project, original, 120, tmp_path / "original.png") == pytest.approx(WEBCAM, abs=0.5)


def test_transition_between_clips_above_moves_up(build, finish, project):
    original = build()
    first, _ = overlay(project, original, 0, (60, 160, 700), (260, 360, 800))
    assert first.AddTransition({"type": "Cross Dissolve", "category": "simple", "position": "end", "alignment": "center", "duration": 20})
    before = everything(original)
    above = items(original, 2)
    assert any(kind == "transition" for kind, *_ in above)
    assert finish(original, zoom(1, 3)).zooms == 1
    made = project.GetCurrentTimeline()
    assert places(made, 2) == [(60, 180)]
    assert items(made, 3) == above
    assert everything(original) == before


def test_sound_of_a_clip_that_moves_up_stays(build, finish, project):
    original = build()
    clip = overlay(project, original, 0, (60, 160, 700))[0]
    linked = len(clip.GetLinkedItems() or [])
    assert linked, "the clip has no linked sound, so this shows nothing"
    sounds = [entry for entry in everything(original) if entry[0] == "audio"]
    assert finish(original, zoom(1, 3)).zooms == 1
    made = project.GetCurrentTimeline()
    assert [entry for entry in everything(made) if entry[0] == "audio"] == sounds
    assert len(made.GetItemListInTrack("video", 3)[0].GetLinkedItems() or []) == linked


def test_title_and_track_state_move_up(build, finish, project):
    original = build()
    assert original.AddTrack("video")
    # Resolve inserts a title on the first track, at the playhead. Behind the footage it moves nothing.
    end = original.GetEndFrame()
    assert original.SetCurrentTimecode(timecode(end))
    title = original.InsertTitleIntoTimeline("Text")
    assert title and original.MoveItems([title], {"trackIndex": 2, "startFrame": original.GetStartFrame() + 90})
    title = items(original, 2)
    assert len(title) == 1 and title[0][2] == 90
    original.SetTrackName("video", 2, "Titles")
    original.SetTrackLock("video", 2, True)
    assert finish(original, zoom(1, 3)).zooms == 1
    made = project.GetCurrentTimeline()
    assert [made.GetTrackName("video", number) for number in (2, 3)] == ["Zooms", "Titles"]
    assert items(made, 3) == title
    assert made.GetIsTrackLocked("video", 3) and not made.GetIsTrackLocked("video", 2)


def test_zoom_over_a_cross_dissolve(build, finish, project):
    original = build()
    first = original.GetItemListInTrack("video", 1)[0]
    assert first.AddTransition({"type": "Cross Dissolve", "category": "simple", "position": "end", "alignment": "center", "duration": 20})
    footage = items(original, 1)
    assert finish(original, zoom(3, 8)).zooms == 1
    made = project.GetCurrentTimeline()
    assert places(made, 2) == [(180, 300), (300, 420)]
    assert items(made, 1) == footage


def test_59_94_footage_at_many_places(build, finish, project):
    """Resolve rounds source frames here, and a start that reads back differently stops the whole command."""
    original = build([(1, 0, 60), (3, 0, 700)])
    wanted = [zoom(0.517 + 1.103 * number, 1.117 + 1.103 * number, recording=3) for number in range(9)]
    wanted = [item.model_copy(update={"id": f"rec03_seg_{number:04d}"}) for number, item in enumerate(wanted, start=1)]
    result = finish(original, *wanted)
    assert (result.zooms, result.skipped) == (9, [])
    starts = [start for start, _ in places(project.GetCurrentTimeline(), 2)]
    assert starts == pytest.approx([60 + item.start * 60 for item in wanted], abs=1)


@pytest.mark.parametrize("trimmed", [0, 90])
def test_footage_inside_a_compound_clip(build, finish, project, trimmed):
    original = build()
    clips = original.GetItemListInTrack("video", 1) + [item for track in (1, 2, 3) for item in original.GetItemListInTrack("audio", track)]
    original.CreateCompoundClip(clips, {"name": "Group"})
    found = original.GetItemListInTrack("video", 1)[0]
    assert found.GetCompoundClip()
    if trimmed:
        assert found.SetStart(found.GetStart() + trimmed)
    assert finish(original, zoom(2, 3)).zooms == 1
    made = project.GetCurrentTimeline()
    assert places(made, 2) == [(120, 180)]
    assert made.GetItemListInTrack("video", 2)[0].GetSourceStartFrame() == 120


@pytest.mark.parametrize("change", [{"FlipX": True}, {"RotationAngle": 5.0}, {"Opacity": 40.0}, {"ZoomX": 1.3, "ZoomY": 1.3}])
def test_clip_the_user_changed_is_left_alone(build, finish, project, change):
    original = build()
    assert original.GetItemListInTrack("video", 1)[0].SetProperties(change)
    result = finish(original, zoom(1, 3))
    assert (result.timeline, len(result.skipped)) == (None, 1)
    assert [timeline.GetName() for timeline in timelines(project)] == [original.GetName()]
    assert project.GetCurrentTimeline().GetName() == original.GetName()


def test_labels_and_original_stay_the_same(build, finish, project, recordings):
    original = build()
    before = everything(original)
    labels = [make_final_cut(read_pieces(original), "my-video", recordings, {})]
    assert finish(original, zoom(1, 3), zoom(4, 7).model_copy(update={"id": "rec01_seg_0002"})).zooms == 2
    labels.append(make_final_cut(read_pieces(project.GetCurrentTimeline()), "my-video", recordings, {}))
    assert [(final.kept, final.shown, final.repeated) for final in labels][0] == [(final.kept, final.shown, final.repeated) for final in labels][1]
    assert project.SetCurrentTimeline(original)
    assert everything(original) == before
