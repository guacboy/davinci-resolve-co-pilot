"""Animated zooms, highlights, music and subtitles as Resolve renders them. Only runs with ROUGHCUT_RESOLVE_TESTS=1."""

import subprocess

import pytest
from scratch import SCRATCH, everything, items, live, places, rendered, timecode, track_named, white_area

from roughcut.errors import BuildError
from roughcut.media.probe import probe_recording
from roughcut.plan.music import Tune
from roughcut.plan.spans import Span
from roughcut.plan.subtitles import WIDEST_LINE, line_width
from roughcut.plan.zooms import Highlight, webcam_view
from roughcut.resolve import subtitles as subtitle_module
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.finish_timeline import finish_timeline
from roughcut.resolve.project import timelines
from roughcut.schemas.edit_plan import Music, Subtitle, SubtitleLine, Zoom

pytestmark = live

WEBCAM = [75, 75, 100, 100]  # a white corner
LARGER = [62.5, 62.5, 100, 100]  # that corner in a medium zoom
LINE, LONGER_LINE = [20, 10, 40, 20], [20, 10, 44, 20]  # a white line of text, which gets longer after 3 seconds
IN_THE_MIDDLE, LONGER_IN_THE_MIDDLE = [15, 32.5, 85, 67.5], [15, 32.5, 99, 67.5]  # 3.5 times as large
CORNER = "drawbox=x=iw*3/4:y=ih*3/4:w=iw/4:h=ih/4:c=white:t=fill"
TEXT = "drawbox=x=iw/5:y=ih/10:w=iw/5:h=ih/10:c=white:t=fill,drawbox=x=iw/5:y=ih/10:w=iw*6/25:h=ih/10:c=white:t=fill:enable='gte(t,3)'"
FOOTAGE = {
    "webcam 60": ("60", "640x360", CORNER), "webcam 30": ("30", "640x360", CORNER), "webcam 24": ("24", "640x360", CORNER),
    "text": ("60", "1280x720", TEXT), "text 1440p": ("60", "2560x1440", TEXT), "plain": ("60", "640x360", "null"),
}


@pytest.fixture(scope="module")
def recordings(make_obs_file, tmp_path_factory):
    folder = tmp_path_factory.mktemp("look footage")
    return {
        name: probe_recording(make_obs_file(folder / f"{name}.mkv", seconds=12, rate=rate, size=size, video_filter=picture), "rec01")
        for name, (rate, size, picture) in FOOTAGE.items()
    }


@pytest.fixture(scope="module")
def tunes(tmp_path_factory):
    folder = tmp_path_factory.mktemp("look music")
    found = {}
    for name in ("calm.wav", "fast.wav"):
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=48000:duration=8", "-ac", "2", str(folder / name)], check=True)
        found[name] = Tune(folder / name, 0.0, 8.0, -20.0)
    return found


@pytest.fixture(scope="module")
def project(resolve):
    project = resolve.GetProjectManager().GetCurrentProject()
    assert project.SetSetting("timelineFrameRate", "60")
    return project


@pytest.fixture
def build(resolve, project, recordings, tmp_path):
    """Two cuts, 0 to 5 s and 6 to 11 s of one recording, on the only timeline of the project."""
    def run(name="plain", cuts=((0, 5), (6, 11)), size=None):
        old, recording = timelines(project), recordings[name]
        rate = round(recording.frame_rate)
        build_timeline(resolve, SCRATCH, "edited", [Span(recording, round(start * rate), round(end * rate)) for start, end in cuts], tmp_path)
        if old:
            project.GetMediaPool().DeleteTimelines(old)
        timeline = project.GetCurrentTimeline()
        if size:
            timeline.SetSettings({"useCustomSettings": "1", "timelineResolutionWidth": str(size[0]), "timelineResolutionHeight": str(size[1])})
        return timeline

    return run


@pytest.fixture
def finish(resolve, project, recordings, tunes, tmp_path):
    def run(timeline, name="plain", zooms=(), music=(), subtitles=()):
        result = finish_timeline(resolve, SCRATCH, timeline, zooms, [recordings[name]], tmp_path / "backup", music, tunes, subtitles)
        return result, project.GetCurrentTimeline()

    return run


@pytest.fixture
def show(project, tmp_path):
    """The rendered picture at a frame."""
    def run(timeline, frame, rate=60):
        return rendered(project, timeline, timecode(frame, rate), tmp_path / f"{frame}.png")

    return run


def webcam_zoom(start, end):
    return Zoom(id="rec01_seg_0001", size="medium", recording="rec01", start=start, end=end, at=start), webcam_view(WEBCAM, "medium")


def line_highlight(start, end, *boxes):
    zoom = Zoom(id="rec01_seg_0001", size="highlight", box=LINE, recording="rec01", start=start, end=end, at=start)
    return zoom, Highlight(tuple(boxes or [(start, LINE)]))


def tune(start, end, number=1, file="calm.wav", stop="fade"):
    block = f"rec01_seg_{number:04d}"
    return Music(id=block, to=block, file=file, stop=stop, level=-26.0, recording="rec01", start=start, end=end, at=start)


def subtitle(*lines, number=1):
    """Lines as text, start and end."""
    made = [SubtitleLine(text=text, words=[(start, end)]) for text, start, end in lines]
    return Subtitle(id=f"rec01_seg_{number:04d}", lines=made, recording="rec01", start=lines[0][1], end=lines[-1][2], at=lines[0][1])


@pytest.mark.parametrize("rate", [24, 30, 60])
def test_everything_at_once(build, finish, show, rate):
    name = f"webcam {rate}"
    original = build(name)
    before = everything(original)
    result, made = finish(original, name, [webcam_zoom(1, 3)], [tune(1, 4)], [subtitle(("hi there", 6.5, 7.5))])
    assert (result.zooms, result.music, result.subtitles, result.skipped, result.partial) == (1, 1, 1, [], [])

    assert places(made, track_named(made, "Zooms")) == [(rate, 3 * rate)]
    steps = [white_area(show(made, frame, rate))[0] for frame in (rate, rate + 2, rate + round(rate / 6))]
    assert steps[0] == pytest.approx(75, abs=0.5)
    assert 63.5 < steps[1] < 74
    assert steps[2] == pytest.approx(62.5, abs=0.5)
    assert white_area(show(made, 3 * rate - 1, rate)) == pytest.approx(LARGER, abs=0.5)
    assert white_area(show(made, 3 * rate, rate)) == pytest.approx(WEBCAM, abs=0.5)

    track = track_named(made, "Music", "audio")
    (start, end), = places(made, track, "audio")
    assert start == rate and abs(end - 4 * rate) <= 1
    piece = made.GetItemListInTrack("audio", track)[0]
    assert piece.GetProperties()["AudioVolume"] == pytest.approx(-6, abs=0.05)
    assert list(piece.GetFades().values()) == [round(rate / 6)] * 2

    first, after = round(5.5 * rate), round(6.5 * rate)
    assert places(made, track_named(made, "Subtitles")) == [(first, after)]
    assert not white_area(show(made, first - 1, rate), 74)
    small, large = (white_area(show(made, frame, rate), 74) for frame in (first, after - 1))
    assert (small[2] - small[0]) / (large[2] - large[0]) == pytest.approx(0.4, abs=0.08)
    assert (large[0] + large[2]) / 2 == pytest.approx(50, abs=1)
    assert (large[1] + large[3]) / 2 == pytest.approx(75, abs=3)
    assert not white_area(show(made, after, rate), 74)
    assert everything(original) == before


@pytest.mark.parametrize(("name", "size"), [("text", None), ("text 1440p", None), ("text 1440p", (1920, 1080)), ("text", (3840, 2160))])
def test_highlight(build, finish, show, name, size):
    """The recording and the timeline can have different sizes."""
    original = build(name, size=size)
    result, made = finish(original, name, [line_highlight(1, 2.5)])
    assert result.zooms == 1
    assert white_area(show(made, 60)) == pytest.approx(LINE, abs=0.5)
    assert white_area(show(made, 75)) == pytest.approx(IN_THE_MIDDLE, abs=0.5)
    corners = [show(timeline, 75)[-20:, -20:].mean() for timeline in (original, made)]
    assert corners[1] / corners[0] == pytest.approx(0.5, abs=0.05)


def test_highlight_gets_wider_and_goes_on_over_a_cut(build, finish, show):
    original = build("text", ((0, 4), (4.5, 8)))
    result, made = finish(original, "text", [line_highlight(1, 6, (1.0, LINE), (3.0, LONGER_LINE))])
    assert (result.zooms, places(made, 2)) == (1, [(60, 240), (240, 330)])
    seen = {frame: white_area(show(made, frame)) for frame in (179, 180, 239, 240, 329)}
    assert seen.pop(179) == pytest.approx(IN_THE_MIDDLE, abs=0.5)
    for frame, area in seen.items():
        assert area == pytest.approx(LONGER_IN_THE_MIDDLE, abs=0.5), f"frame {frame}"


def test_movement_is_complete_after_the_user_trims_the_zoom(build, finish, show):
    original = build("webcam 60")
    _, made = finish(original, "webcam 60", [webcam_zoom(1, 3)])
    zoomed = made.GetItemListInTrack("video", 2)[0]
    assert zoomed.SetStart(zoomed.GetStart() + 30)
    assert places(made, 2) == [(90, 180)]
    assert white_area(show(made, 90)) == pytest.approx(WEBCAM, abs=0.5)
    assert white_area(show(made, 100)) == pytest.approx(LARGER, abs=0.5)


@pytest.mark.parametrize("size", [(1920, 1080), (1080, 1920)], ids=["wide", "vertical"])
def test_long_lines_stay_in_the_picture(build, finish, show, size):
    """The first three fit, so they show whether the widths of the letters are right. The others are too wide and get smaller."""
    texts = [
        "mmmm " * 4 + "mm", "i'll fill it till it's full, little silly", "$1,000,000 & 95% (maybe) for zoe?",
        "we should make more mammoth homes ww", "how much money do we have right now?", "\U0001f4a5 b\u00f6\u00f6m \u05e9\u05dc\u05d5\u05dd " * 3,
        "\u3042\u306e\u5bb6\u306f\u5927\u304d\u3044" * 3,
    ]
    widths = [line_width(text) for text in texts]
    assert max(widths[:3]) <= WIDEST_LINE < min(widths[3:])
    subtitles = [subtitle((text, start, start + 0.8), number=number) for number, (text, start) in enumerate(zip(texts, (0, 1, 2, 3, 6, 7, 8)), start=1)]
    _, made = finish(build(size=size), subtitles=subtitles)
    for (start, end), text in zip(places(made, track_named(made, "Subtitles")), texts, strict=True):
        left, _, right, _ = white_area(show(made, end - 1))
        assert 2 < left < right < 98, text
        if text.isascii():  # other letters only have a guessed width
            assert right - left == pytest.approx(min(line_width(text), WIDEST_LINE), abs=3), text
        largest = white_area(show(made, start + 5))  # the pop-in goes a little past the real size
        assert 0 < largest[0] < largest[2] < 100, text


def test_two_lines_follow_each_other(build, finish, show):
    result, made = finish(build(), subtitles=[subtitle(("first half", 1, 2), ("second half", 2, 3)), subtitle(("next", 3.1, 4), number=2)])
    assert result.subtitles == 2
    assert places(made, track_named(made, "Subtitles")) == [(60, 120), (120, 186), (186, 240)]
    assert all(white_area(show(made, frame)) for frame in (119, 121, 185, 188, 239))


def test_subtitles_with_titles_and_track_states_of_the_user(build, finish, show):
    original = build()
    assert original.AddTrack("video")
    assert original.SetCurrentTimecode(timecode(original.GetEndFrame() - original.GetStartFrame()))
    title = original.InsertTitleIntoTimeline("Text")
    assert title and original.MoveItems([title], {"trackIndex": 2, "startFrame": original.GetStartFrame() + 60})
    original.SetTrackLock("video", 2, True)
    original.SetTrackLock("audio", 2, True)
    original.SetTrackEnable("video", 1, False)
    before = everything(original)
    result, made = finish(original, subtitles=[subtitle(("hi there", 6.5, 7.5))])
    assert (result.subtitles, track_named(made, "Subtitles")) == (1, 3)
    assert [entry for entry in everything(made) if entry[:2] != ("video", 3)] == before
    assert [made.GetIsTrackLocked(*place) for place in (("video", 1), ("video", 2), ("video", 3), ("audio", 1), ("audio", 2))] == [False, True, False, False, True]
    assert [made.GetIsTrackEnabled("video", track) for track in (1, 2, 3)] == [False, True, True]
    assert white_area(show(made, 360))


def test_music_and_subtitles_in_a_compound_clip(build, finish):
    original = build()
    clips = original.GetItemListInTrack("video", 1) + [item for track in (1, 2, 3) for item in original.GetItemListInTrack("audio", track)]
    original.CreateCompoundClip(clips, {"name": "Group"})
    assert original.GetItemListInTrack("video", 1)[0].GetCompoundClip()
    result, made = finish(original, music=[tune(1, 4)], subtitles=[subtitle(("hi there", 6.5, 7.5))])
    assert (result.music, result.subtitles) == (1, 1)
    assert places(made, track_named(made, "Music", "audio"), "audio")[0][0] == 60
    assert places(made, track_named(made, "Subtitles")) == [(330, 390)]


def test_missing_font_stops_before_anything_changes(build, finish, project, monkeypatch):
    original = build()
    monkeypatch.setattr(subtitle_module, "FONT", "No Such Font")
    with pytest.raises(BuildError, match="No Such Font"):
        finish(original, subtitles=[subtitle(("hi there", 1, 2))])
    assert [timeline.GetName() for timeline in timelines(project)] == [original.GetName()]


def test_music_that_goes_on_and_music_that_changes(build, finish):
    """The first two pieces are one, because the file just goes on."""
    result, made = finish(build(), music=[tune(0, 2), tune(2, 4, 2), tune(6, 9, 3, "fast.wav", "cut")])
    assert result.music == 3
    track = track_named(made, "Music", "audio")
    found = made.GetItemListInTrack("audio", track)
    assert [item.GetName() for item in found] == ["calm.wav", "fast.wav"]
    assert [start for start, _ in places(made, track, "audio")] == [0, 300]
    assert [end for _, end in places(made, track, "audio")] == pytest.approx([240, 480], abs=1)
    assert [[item.GetFades()[name] for name in ("FadeIn", "FadeOut")] for item in found] == [[10, 10], [10, 3]]


@pytest.mark.parametrize("case", ["alone", "crossfade", "linked"])
def test_music_track_the_user_turned_off(build, finish, project, tunes, case):
    """What the user silenced stays silent, and nothing else is turned off."""
    original = build()
    track = track_named(original, "Music", "audio")
    pool = project.GetMediaPool()
    clip = pool.ImportMedia([str(tunes["fast.wav"].path)])[0]
    placed = pool.AppendToTimeline([
        {"mediaPoolItem": clip, "mediaType": 2, "trackIndex": track, "startFrame": start, "endFrame": start + 90, "recordFrame": original.GetStartFrame() + at}
        for start, at in ((60, 400), (200, 490))
    ])
    assert len(placed) == 2
    if case == "crossfade":
        assert placed[0].AddTransition({"type": "Cross Fade 0 dB", "category": "audio", "position": "end", "alignment": "center", "duration": 20})
    if case == "linked":
        assert original.SetClipsLinked([original.GetItemListInTrack("video", 1)[1], placed[0]], True)
    original.SetTrackEnable("audio", track, False)
    own = items(original, track, "audio")
    result, made = finish(original, music=[tune(1, 4)])
    assert result.music == 1
    assert made.GetIsTrackEnabled("audio", track)
    new, *old = [item for item in made.GetItemListInTrack("audio", track)]
    assert new.GetClipEnabled()
    assert items(made, track, "audio")[1:] == own
    assert not any(item.GetClipEnabled() for item in old if item.GetType() != "transition")
    assert all(item.GetClipEnabled() for item in made.GetItemListInTrack("video", 1))
    assert all(item.GetClipEnabled() for item in original.GetItemListInTrack("audio", track) if item.GetType() != "transition")
