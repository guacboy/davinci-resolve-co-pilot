"""The builder against a fake Resolve, and the .otio fallback."""

import json

import pytest
from fakes import FakeClip, FakeFolder, FakeItem, FakeResolve

from roughcut.errors import BuildError
from roughcut.plan.sounds import PlacedSound
from roughcut.plan.spans import Span
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.otio import write_otio

TRACK_NAMES = ["Backup mix", "Mic", "Game", "SFX", "Music"]


@pytest.fixture
def spans(new_recording) -> list[Span]:
    one, two = new_recording(1), new_recording(2)
    return [Span(one, 0, 69), Span(one, 171, 240), Span(two, 30, 90)]


@pytest.fixture
def resolve() -> FakeResolve:
    fake = FakeResolve()
    fake.add_timeline("Finished edit")
    return fake


@pytest.fixture
def build(resolve, spans, tmp_path):
    return lambda name="cut v001", spans=spans: build_timeline(resolve, "My Video", name, spans, tmp_path / "backups")


def test_timeline_follows_the_plan(resolve, build, tmp_path):
    assert build() == "cut v001"
    timeline = resolve.current
    assert timeline.name == "cut v001"
    assert timeline.settings["timelineFrameRate"] == "60"
    placed = [(item.start, item.end, item.source_start, item.source_end) for item in timeline.tracks["video"][1]]
    assert placed == [(216000, 216069, 0, 69), (216069, 216138, 171, 240), (216138, 216198, 30, 90)]
    assert [timeline.track_names[number] for number in sorted(timeline.track_names)] == TRACK_NAMES
    assert timeline.disabled == {("audio", 1)}
    assert timeline.GetTrackCount("audio") == 5
    assert resolve.log[:2] == ["backup", "create"]
    assert len(list((tmp_path / "backups").glob("*.drp"))) == 1


def test_taken_names_get_a_number(resolve, build):
    assert [build(), build(), build()] == ["cut v001", "cut v001 (2)", "cut v001 (3)"]
    assert [timeline.name for timeline in resolve.timelines] == ["Finished edit", "cut v001", "cut v001 (2)", "cut v001 (3)"]


def test_clips_already_in_the_project_are_reused(resolve, build):
    clips = [FakeClip("c:\\raw\\CLIP 1.mkv", "60"), FakeClip("C:\\Raw\\clip 2.mkv", "60"), FakeClip("", "")]
    resolve.root = FakeFolder(folders=[FakeFolder(folders=[FakeFolder(clips)])])
    build()
    assert "import" not in resolve.log


def test_slower_recording_on_a_60_fps_timeline(resolve, build, new_recording):
    resolve.fps = {"clip 2.mkv": "30"}
    build(spans=[Span(new_recording(1), 0, 60), Span(new_recording(2, rate="30"), 0, 45)])
    assert [item.GetDuration() for item in resolve.current.tracks["video"][1]] == [60, 90]


def test_source_end_may_read_back_one_frame_short(resolve, build):
    def shorten(timeline):
        for item in timeline.tracks["video"][1]:
            item.source_end -= 1

    resolve.after_append = shorten
    assert build() == "cut v001"


def damage(kind: str, track: int, **changes: int):
    """Change the last item of a track after Resolve placed it."""
    def apply(resolve):
        def after_append(timeline):
            for name, amount in changes.items():
                item = timeline.tracks[kind][track][-1]
                setattr(item, name, getattr(item, name) + amount)
        resolve.after_append = after_append
    return apply


def replace(**methods):
    def apply(resolve):
        for name, method in methods.items():
            setattr(resolve, name, method)
    return apply


def drop_last_audio(resolve):
    resolve.after_append = lambda timeline: timeline.tracks["audio"][3].pop()


def drop_game_track(resolve):
    resolve.after_append = lambda timeline: timeline.tracks["audio"].pop(3)


def add_extra_item(resolve):
    resolve.after_append = lambda timeline: timeline.tracks["video"][1].append(FakeItem(0, 1, 0, 1))


def add_extra_tracks(resolve):
    resolve.after_append = lambda timeline: timeline.tracks["audio"].update({number: [] for number in range(4, 8)})


def interrupt(_spans):
    raise KeyboardInterrupt


@pytest.mark.parametrize(("sabotage", "error"), [
    pytest.param(replace(AppendToTimeline=lambda spans: None), BuildError, id="append returns None"),
    pytest.param(replace(AppendToTimeline=lambda spans: [None]), BuildError, id="append returns an empty item"),
    pytest.param(replace(AppendToTimeline=interrupt), KeyboardInterrupt, id="interrupted by the user"),
    pytest.param(replace(ImportMedia=lambda paths: None), BuildError, id="import refused"),
    pytest.param(replace(ImportMedia=lambda paths: []), BuildError, id="nothing imported"),
    pytest.param(replace(fps={"clip 2.mkv": "59.94"}), BuildError, id="Resolve reads another frame rate"),
    pytest.param(replace(refused_rates=("60",)), BuildError, id="frame rate refused"),
    pytest.param(damage("video", 1, start=1, end=1), BuildError, id="shifted by one frame"),
    pytest.param(damage("video", 1, source_start=1, source_end=1), BuildError, id="wrong source frames"),
    pytest.param(damage("video", 1, source_end=2), BuildError, id="source too long"),
    pytest.param(damage("video", 1, end=2), BuildError, id="item too long"),
    pytest.param(damage("audio", 2, start=1), BuildError, id="mic starts late"),
    pytest.param(drop_last_audio, BuildError, id="game clip missing"),
    pytest.param(drop_game_track, BuildError, id="game track missing"),
    pytest.param(add_extra_item, BuildError, id="one item too many"),
    pytest.param(add_extra_tracks, BuildError, id="too many audio tracks"),
])
@pytest.mark.parametrize("has_previous", [True, False], ids=["with timelines", "empty project"])
def test_failure_removes_only_the_new_timeline(resolve, build, sabotage, error, has_previous):
    if not has_previous:
        resolve.timelines, resolve.current = [], None
    before, current = list(resolve.timelines), resolve.current
    sabotage(resolve)
    with pytest.raises(error):
        build()
    assert resolve.timelines == before
    if has_previous:
        assert resolve.current is current


@pytest.mark.parametrize("export", [lambda *_: False, lambda *_: True], ids=["refused", "claims success without a file"])
def test_failed_backup_changes_nothing(resolve, build, export):
    resolve.ExportProject = export
    with pytest.raises(BuildError, match="backup failed"):
        build()
    assert resolve.log == []
    assert [timeline.name for timeline in resolve.timelines] == ["Finished edit"]


@pytest.mark.parametrize("open_project", ["Other", "my video", None])
def test_wrong_or_no_project_changes_nothing(resolve, build, open_project):
    resolve.name = open_project
    with pytest.raises(BuildError, match="open the project My Video"):
        build()
    assert resolve.log == []


def test_otio_layout(tmp_path, new_recording):
    recording = new_recording(1, rate="60000/1001", path="D:/Raw/caf\u00e9.mkv")
    path = tmp_path / "new" / "cut.otio"
    write_otio(path, "cut", [Span(recording, 0, 69), Span(recording, 171, 240)])
    timeline = json.loads(path.read_text(encoding="utf-8"))
    assert timeline["global_start_time"]["value"] == 216000
    video, *audio = timeline["tracks"]["children"]
    assert [(track["name"], track["enabled"], len(track["children"])) for track in audio] == [
        ("Backup mix", False, 2), ("Mic", True, 2), ("Game", True, 2), ("SFX", True, 0), ("Music", True, 0),
    ]
    for source_track, track in enumerate(audio[:3]):
        for link, (sound, picture) in enumerate(zip(track["children"], video["children"], strict=True), start=1):
            metadata = sound["metadata"]["Resolve_OTIO"]
            assert {channel["Source Track ID"] for channel in metadata["Channels"]} == {source_track}
            assert metadata["Link Group ID"] == picture["metadata"]["Resolve_OTIO"]["Link Group ID"] == link
            assert sound["source_range"] == picture["source_range"]
    ranges = [clip["source_range"] for clip in video["children"]]
    assert [(part["start_time"]["value"], part["duration"]["value"]) for part in ranges] == [(0, 69), (171, 69)]
    assert ranges[0]["start_time"]["rate"] == pytest.approx(60000 / 1001)
    media = video["children"][0]["media_references"]["DEFAULT_MEDIA"]
    assert media["target_url"] == str(recording.path)
    assert media["available_range"]["duration"]["value"] == 600


@pytest.mark.parametrize(("is_shortened", "source"), [(False, (23, 37)), (True, (23, 36))])
def test_sound_that_starts_inside_its_file(resolve, spans, tmp_path, is_shortened, source):
    """The project counts at 24 fps and the timeline at 60, so frame 58 of the timeline is frame 23 of the sound."""
    resolve.fps = {"two.wav": "24"}
    asked, append = [], resolve.AppendToTimeline
    resolve.AppendToTimeline = lambda items: (asked.append(items), append(items))[1]
    sound = PlacedSound(tmp_path / "two.wav", 0, 100, 34, is_shortened, offset=58)
    build_timeline(resolve, "My Video", "cut", spans, tmp_path / "backups", sounds=[sound])
    [item] = asked[-1]
    assert (item["startFrame"], item["endFrame"], item["recordFrame"]) == (*source, 216100)


def test_offset_in_the_otio_file(spans, tmp_path):
    write_otio(tmp_path / "cut.otio", "cut", spans, sounds=[PlacedSound(tmp_path / "two.wav", 0, 100, 34, offset=58)])
    tracks = json.loads((tmp_path / "cut.otio").read_text(encoding="utf-8"))["tracks"]["children"]
    [clip] = [item for track in tracks for item in track["children"] if item["name"] == "two.wav"]
    media = clip["media_references"]["DEFAULT_MEDIA"]["available_range"]
    assert [(part["start_time"]["value"], part["duration"]["value"]) for part in (clip["source_range"], media)] == [(58, 34), (0, 92)]
