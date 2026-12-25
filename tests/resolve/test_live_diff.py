"""Edit a rough cut in the running Resolve, then read it back. Only runs with ROUGHCUT_RESOLVE_TESTS=1."""

import subprocess

import pytest
from scratch import SCRATCH, live

from roughcut.diff.final_cut import make_final_cut
from roughcut.diff.report import compare
from roughcut.errors import DiffError
from roughcut.media.probe import probe_recording
from roughcut.plan.spans import Span
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.project import timelines
from roughcut.resolve.read_timeline import read_timeline
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex
from roughcut.schemas.edit_plan import EditPlan

pytestmark = live

# Used by every edit below unless it says otherwise: two cuts of recording 1, then one of recording 2.
CUTS = [(1, 100, 200), (1, 300, 400), (2, 50, 110)]
AUDIO_TRACKS = (1, 2, 3)


@pytest.fixture(scope="module")
def recordings(make_obs_file, tmp_path_factory):
    folder = tmp_path_factory.mktemp("live footage")
    rates = {"one.mkv": "60", "two.mkv": "60", "ntsc.mkv": "60000/1001", "half.mkv": "30"}
    paths = [make_obs_file(folder / name, seconds=20, rate=rate, size="320x180") for name, rate in rates.items()]
    return [probe_recording(path, f"rec{number:02d}") for number, path in enumerate(paths, start=1)]


@pytest.fixture(scope="module")
def project(resolve):
    return resolve.GetProjectManager().GetCurrentProject()


@pytest.fixture
def build(resolve, project, recordings, tmp_path):
    """Build a timeline and make it the only one in the project."""
    def run(cuts=CUTS):
        old = timelines(project)
        build_timeline(resolve, SCRATCH, "finished", [Span(recordings[number - 1], start, end) for number, start, end in cuts], tmp_path)
        if old:
            project.GetMediaPool().DeleteTimelines(old)
        return project.GetCurrentTimeline()

    return run


@pytest.fixture
def label(resolve, recordings):
    return lambda: make_final_cut(read_timeline(resolve, SCRATCH), "my-video", recordings, {})


def frames(ranges, recordings) -> list[tuple[int, int, int]]:
    rates = {recording.id: recording.frame_rate for recording in recordings}
    return [
        (int(item.recording[3:]), round(item.start * rates[item.recording]), round(item.end * rates[item.recording])) for item in ranges
    ]


def shot(timeline, number: int):
    return timeline.GetItemListInTrack("video", 1)[number]


def with_sound(timeline, *numbers: int) -> list:
    return [shot(timeline, number) for number in numbers] + [
        timeline.GetItemListInTrack("audio", track)[number] for track in AUDIO_TRACKS for number in numbers
    ]


def group(timeline, *numbers: int):
    timeline.CreateCompoundClip(with_sound(timeline, *numbers), {"name": "Group"})
    found = shot(timeline, numbers[0])
    assert found.GetCompoundClip(), "Resolve did not create the compound clip"
    return found


def trim(item, left: int, right: int) -> None:
    assert item.SetStart(item.GetStart() + left) and item.SetEnd(item.GetEnd() - right)


def trim_one_frame(timeline):
    trim(shot(timeline, 1), 0, 1)
    assert timeline.DeleteGaps()


def swap_order(timeline):
    items = with_sound(timeline, 0)
    assert timeline.MoveItems(items, {"startFrame": timeline.GetEndFrame()})
    assert timeline.DeleteGaps()


def disable_clip(timeline):
    assert shot(timeline, 1).SetClipEnabled(False)


def move_start_of_timeline(timeline):
    assert timeline.SetStartTimecode("00:00:10:00")


def add_title(timeline):
    timeline.SetCurrentTimecode(timeline.GetStartTimecode())
    assert timeline.InsertTitleIntoTimeline("Text")


def add_transition(timeline):
    options = {"type": "Cross Dissolve", "category": "simple", "position": "end", "alignment": "center", "duration": 20}
    assert shot(timeline, 0).AddTransition(options)


def fast(timeline):
    assert shot(timeline, 2).SetSpeed({"Percentage": 200.0})


def reverse(timeline):
    assert shot(timeline, 2).SetSpeed({"Percentage": -100.0})


def freeze(timeline):
    assert shot(timeline, 2).SetSpeed({"Percentage": 0.0})


def trimmed_group(timeline):
    trim(group(timeline, 0, 1), 30, 20)


def fast_trimmed_group(timeline):
    assert group(timeline, 0, 1).SetSpeed({"Percentage": 200.0})
    trim(shot(timeline, 0), 30, 20)


def reversed_trimmed_group(timeline):
    assert group(timeline, 0, 1).SetSpeed({"Percentage": -100.0})
    trim(shot(timeline, 0), 30, 20)


def reversed_group_in_a_fast_group(timeline):
    assert group(timeline, 0, 1).SetSpeed({"Percentage": -100.0})
    timeline.CreateCompoundClip([shot(timeline, 0)], {"name": "Outer"})
    assert shot(timeline, 0).GetCompoundClip().GetItemListInTrack("video", 1)[0].GetCompoundClip(), "the groups are not nested"
    assert shot(timeline, 0).SetSpeed({"Percentage": 200.0})
    trim(shot(timeline, 0), 30, 20)


def disabled_clip_in_a_group(timeline):
    inside = group(timeline, 0, 1).GetCompoundClip()
    assert inside.GetItemListInTrack("video", 1)[0].SetClipEnabled(False)


SPEEDS = {fast: 200, reverse: -100, freeze: 0}


@pytest.mark.parametrize(("edit", "kept"), [
    (lambda timeline: None, CUTS),
    (trim_one_frame, [(1, 100, 200), (1, 300, 399), (2, 50, 110)]),
    (swap_order, CUTS),
    (disable_clip, [(1, 100, 200), (2, 50, 110)]),
    (move_start_of_timeline, CUTS),
    (add_title, CUTS),
    (add_transition, CUTS),
    (fast, [(1, 100, 200), (1, 300, 400), (2, 50, 170)]),  # Resolve keeps the length and plays more footage
    (reverse, CUTS),
    (freeze, [(1, 100, 200), (1, 300, 400), (2, 50, 51)]),
    (trimmed_group, [(1, 130, 200), (1, 300, 380), (2, 50, 110)]),
    (fast_trimmed_group, [(1, 160, 200), (1, 300, 360), (2, 50, 110)]),
    (reversed_trimmed_group, [(1, 120, 200), (1, 300, 370), (2, 50, 110)]),
    (reversed_group_in_a_fast_group, [(1, 140, 200), (1, 300, 340), (2, 50, 110)]),
    (disabled_clip_in_a_group, [(1, 300, 400), (2, 50, 110)]),
], ids=lambda value: getattr(value, "__name__", "").replace("<lambda>", "untouched") if callable(value) else "")
def test_known_edit_gives_the_exact_labels(build, label, recordings, edit, kept):
    edit(build())
    final = label()
    assert frames(final.kept, recordings) == kept
    assert final.repeated == []
    if edit in SPEEDS:
        assert [clip.speed for clip in final.clips if clip.media == "video"] == [100, 100, SPEEDS[edit]]
    order = {swap_order: (1, 2, 0), reversed_trimmed_group: (1, 0, 2), reversed_group_in_a_fast_group: (1, 0, 2)}.get(edit)
    assert frames(final.shown, recordings) == ([kept[number] for number in order] if order else kept)


def test_reading_changes_nothing(build, label, project):
    timeline = build()
    group(timeline, 0, 1)
    timeline.AddMarker(30, "Blue", "note", "", 1)

    def state():
        items = [
            (kind, track, item.GetUniqueId(), item.GetStart(), item.GetEnd(), item.GetSourceStartFrame(), item.GetSourceEndFrame())
            for kind in ("video", "audio") for track in range(1, timeline.GetTrackCount(kind) + 1)
            for item in timeline.GetItemListInTrack(kind, track)
        ]
        return items, timeline.GetMarkers(), [found.GetName() for found in timelines(project)], project.GetCurrentTimeline().GetName()

    before = state()
    label()
    assert state() == before


def test_second_timeline_is_refused(build, label, resolve, recordings, tmp_path):
    build()
    build_timeline(resolve, SCRATCH, "rebuilt", [Span(recordings[0], 0, 60)], tmp_path)
    with pytest.raises(DiffError, match="finished, rebuilt"):
        label()


def test_voice_that_runs_on_after_its_picture(build, label, recordings):
    timeline = build()
    timeline.SetClipsLinked(with_sound(timeline, 2), False)
    trim(shot(timeline, 2), 0, 40)
    final = label()
    assert frames(final.kept, recordings) == [(1, 100, 200), (1, 300, 400), (2, 50, 70)]
    assert frames(final.mic_only, recordings) == [(2, 70, 110)]


def test_png_and_sound_effect(build, resolve, project, recordings, tmp_path):
    folders = {tmp_path / "PNG": "png", tmp_path / "SFX": "sfx"}
    for folder in folders:
        folder.mkdir()
    picture, sound = tmp_path / "PNG" / "face.png", tmp_path / "SFX" / "pop.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=red:s=64x64", "-frames:v", "1", str(picture)], check=True)
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=r=44100:d=1", str(sound)], check=True)
    timeline = build()
    timeline.AddTrack("video")
    pool = project.GetMediaPool()
    at = timeline.GetStartFrame() + 30
    for path, kind, track in ((picture, 1, 2), (sound, 2, 4)):
        clip = pool.ImportMedia([str(path)])[0]
        assert pool.AppendToTimeline([{
            "mediaPoolItem": clip, "startFrame": 0, "endFrame": 10, "mediaType": kind, "trackIndex": track, "recordFrame": at,
        }])[0]
    final = make_final_cut(read_timeline(resolve, SCRATCH), "my-video", recordings, folders)
    added = [(clip.kind, clip.media, clip.track, clip.name, clip.start) for clip in final.clips if clip.kind != "recording"]
    assert added == [("png", "video", 2, "face.png", 0.5), ("sfx", "audio", 4, "pop.wav", 0.5)]
    assert frames(final.kept, recordings) == CUTS


def split(timeline, project, position: int, removed: int = 0, speed: float | None = None):
    """A razor cut in the second clip, made from two copies that are trimmed to meet at one timeline frame.

    removed timeline frames after the cut are taken out, and the rest closes the gap.
    """
    left = shot(timeline, 1)
    start = left.GetStart()
    timeline.AddTrack("video")
    right = project.GetMediaPool().AppendToTimeline([{
        "mediaPoolItem": left.GetMediaPoolItem(), "startFrame": left.GetSourceStartFrame(), "endFrame": left.GetSourceEndFrame(),
        "mediaType": 1, "trackIndex": 2, "recordFrame": start - removed,
    }])[0]
    if speed:
        assert left.SetSpeed({"Percentage": speed}) and right.SetSpeed({"Percentage": speed})
    assert abs(left.GetDuration() - right.GetDuration()) <= 1
    assert left.SetEnd(start + position) and right.SetStart(start + position)
    assert left.GetEnd() == right.GetStart() == start + position


def shown_of(final, recording) -> list:
    return [item for item in final.shown if item.recording == recording.id]


@pytest.mark.parametrize("number", [3, 4], ids=["59.94 fps", "30 fps"])
@pytest.mark.parametrize("position", [1, 7, 31, 250, 501, 750, 901, 1100])
def test_split_on_a_60_fps_timeline_is_not_a_cut(build, label, project, recordings, number, position):
    recording = recordings[number - 1]
    split(build([(1, 0, 10), (number, 0, recording.frame_count)]), project, position)
    final = label()
    assert len(shown_of(final, recording)) == 1
    assert final.repeated == []


@pytest.mark.parametrize("number", [1, 3], ids=["60 fps", "59.94 fps"])
@pytest.mark.parametrize("speed", [33.0, 87.43, 110.0, 250.0])
@pytest.mark.parametrize("position", [7, 31, 250])
def test_split_of_a_clip_with_changed_speed_is_not_a_cut(build, label, project, recordings, number, speed, position):
    recording = recordings[number - 1]
    split(build([(2, 0, 10), (number, 0, 400)]), project, position, speed=speed)
    final = label()
    assert {clip.speed for clip in final.clips if clip.media == "video"} == {100, speed}
    assert len(shown_of(final, recording)) == 1
    assert final.repeated == []


@pytest.mark.parametrize(("number", "removed", "cuts"), [(1, 1, 2), (1, 2, 2), (3, 1, 1), (3, 2, 2), (4, 4, 2)], ids=[
    "60 fps, one frame", "60 fps, two frames", "59.94 fps, one frame is missed", "59.94 fps, two frames", "30 fps, two frames",
])
@pytest.mark.parametrize("position", [7, 31, 250, 501])
def test_removed_frames_are_a_cut(build, label, project, recordings, number, removed, cuts, position):
    recording = recordings[number - 1]
    split(build([(2, 0, 10), (number, 0, 590)]), project, position, removed)
    final = label()
    assert len(shown_of(final, recording)) == cuts
    assert final.repeated == []
    # The label of the missing footage can be one frame shorter, because Resolve rounds.
    missing = sum(later.start - earlier.end for earlier, later in zip(final.kept[:-1], final.kept[1:]) if earlier.recording == later.recording)
    wanted = removed / 60 if cuts == 2 else 0
    assert wanted - 1 / recording.frame_rate - 0.001 <= missing <= wanted + 0.001


@pytest.mark.parametrize("number", [3, 4], ids=["59.94 fps", "30 fps"])
def test_untouched_cuts_on_a_60_fps_timeline_show_no_edits(build, label, recordings, number):
    """The builder made these cuts, so the report must not say that the user removed something."""
    cuts = [(1, 0, 60), (number, 0, 100), (number, 150, 580)]
    if number == 3:
        cuts.append((number, 590, 1190))
    build(cuts)
    final = label()
    rates = {recording.id: recording.frame_rate for recording in recordings}
    keep = [
        {"recording": f"rec{owner:02d}", "start": float(start / rates[f"rec{owner:02d}"]), "end": float(end / rates[f"rec{owner:02d}"]), "reason": "test"}
        for owner, start, end in cuts
    ]
    plan = EditPlan(video_id="my-video", planner={"name": "test"}, recordings=recordings, keep=keep)
    index = ChunkIndex(video_id="my-video", recordings=[
        RecordingIndex(recording=recording, mic_silences=[], voice_peaks=[], game_events=[], segments=[]) for recording in recordings
    ])
    report = compare(plan, "edit_plan_v001.json", final, index)
    assert (report.removed, report.restored) == ([], [])


@pytest.mark.parametrize("number", [3, 4], ids=["59.94 fps", "30 fps"])
@pytest.mark.parametrize("position", [7, 31, 251])
def test_splits_inside_and_outside_a_compound_clip_are_no_cuts(build, label, project, recordings, number, position):
    """Footage is split and grouped, then the group is split again. Nothing is removed."""
    recording = recordings[number - 1]
    timeline = build([(1, 0, 10), (number, 0, recording.frame_count)])
    split(timeline, project, position)
    parts = [timeline.GetItemListInTrack("video", track)[-1] for track in (1, 2)]
    assert timeline.CreateCompoundClip(parts, {"name": "Group"})
    assert shot(timeline, 1).GetCompoundClip(), "Resolve did not create the compound clip"
    split(timeline, project, position + 51)
    final = label()
    assert len(shown_of(final, recording)) == 1
    assert final.repeated == []


def group_with_speeds(timeline, *speeds: float) -> None:
    """Give the second clip the first speed, then wrap it in one compound clip for each further speed."""
    assert shot(timeline, 1).SetSpeed({"Percentage": speeds[0]})
    for level, speed in enumerate(speeds[1:]):
        group(timeline, 1) if level == 0 else timeline.CreateCompoundClip([shot(timeline, 1)], {"name": "Outer"})
        assert shot(timeline, 1).GetCompoundClip(), "Resolve did not create the compound clip"
        assert shot(timeline, 1).SetSpeed({"Percentage": speed})


@pytest.mark.parametrize("position", [7, 31, 98])
@pytest.mark.parametrize(("inside", "outside"), [
    ((100.0,), 50.0), ((100.0,), 110.0), ((110.0,), 100.0), ((110.0,), 110.0), ((87.43,), 200.0),
    ((100.0, 110.0), 110.0), ((110.0, 50.0), 200.0), ((-100.0,), -100.0), ((-100.0, 110.0), -100.0),
    pytest.param((-110.0,), -110.0, marks=pytest.mark.xfail(strict=True, raises=AssertionError, reason="known limit, see docs/design.md")),
], ids=lambda value: str(value))
def test_split_of_a_group_with_changed_speed_is_not_a_cut(build, label, project, recordings, inside, outside, position):
    """60 fps footage in compound clips that are sped up, slowed down, nested or reversed twice."""
    timeline = build([(2, 0, 10), (1, 0, 400)])
    group_with_speeds(timeline, *inside, 100.0)
    split(timeline, project, position, speed=outside)
    final = label()
    assert len(shown_of(final, recordings[0])) == 1
    assert final.repeated == []


@pytest.mark.parametrize("position", [7, 31, 98])
@pytest.mark.parametrize("speed", [50.0, 110.0, 200.0])
def test_frames_removed_from_a_group_with_changed_speed_are_a_cut(build, label, project, recordings, speed, position):
    """The removed part is 5 source frames or more. Four is the least that is always found."""
    timeline = build([(2, 0, 20), (1, 0, 400)])
    group_with_speeds(timeline, 100.0, 100.0)
    split(timeline, project, position, removed=10 if speed == 50 else 5, speed=speed)
    final = label()
    assert len(shown_of(final, recordings[0])) == 2
    assert final.repeated == []
