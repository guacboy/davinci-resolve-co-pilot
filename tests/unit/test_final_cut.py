"""Labels from a finished timeline: make_final_cut and the folder rules."""

import random
from fractions import Fraction
from math import floor
from pathlib import Path

import pytest

from roughcut.config import Config, Library, Project
from roughcut.diff.classify import classify, folder_kinds
from roughcut.diff.final_cut import make_final_cut
from roughcut.errors import DiffError
from roughcut.resolve.read_timeline import FinishedTimeline, Piece


@pytest.fixture
def label(new_recording):
    """Label pieces given as (timeline start, timeline end, source start, source end, options)."""
    def make(*pieces, rate: str = "60", timeline_rate: str = "60", folders=None):
        recordings = [new_recording(number, frames=1200, rate=rate) for number in (1, 2)]
        built = []
        for start, end, first, last, *options in pieces:
            values = {"kind": "media", "media": "video", "track": 1, "path": recordings[0].path, "frame_rate": Fraction(rate)}
            values |= options[0] if options else {}
            if "recording" in values:
                values["path"] = recordings[values.pop("recording") - 1].path
            path = values["path"]
            built.append(Piece(
                name=path.name if path else values["kind"], start=Fraction(start), end=Fraction(end),
                source_start=first, source_end=last, **values,
            ))
        timeline = FinishedTimeline("finished", Fraction(timeline_rate), built)
        return make_final_cut(timeline, "my-video", recordings, folders or {})

    return make


def frames(ranges, rate: str = "60") -> list[tuple]:
    return [(int(item.recording[3:]), round(item.start * Fraction(rate)), round(item.end * Fraction(rate))) for item in ranges]


SECOND = {"recording": 2}
UPPER = {"track": 2}
MIC = {"media": "audio", "audio_track": 2}


@pytest.mark.parametrize(("pieces", "kept", "shown", "repeated"), [
    pytest.param([(0, 50, 0, 50), (50, 100, 50, 100)], [(1, 0, 100)], [(1, 0, 100)], [], id="split, nothing removed"),
    pytest.param([(0, 50, 0, 50), (50, 99, 51, 100)], [(1, 0, 50), (1, 51, 100)], [(1, 0, 50), (1, 51, 100)], [], id="one frame removed"),
    pytest.param([(0, 50, 0, 50), (51, 100, 51, 100)], [(1, 0, 50), (1, 51, 100)], [(1, 0, 50), (1, 51, 100)], [], id="one frame removed, gap left open"),
    pytest.param([(0, 50, 0, 50), (90, 140, 50, 100)], [(1, 0, 100)], [(1, 0, 50), (1, 50, 100)], [], id="second half moved"),
    pytest.param([(0, 50, 50, 100), (50, 100, 0, 50)], [(1, 0, 100)], [(1, 50, 100), (1, 0, 50)], [], id="halves swapped"),
    pytest.param([(0, 100, 0, 100), (100, 160, 20, 80)], [(1, 0, 100)], [(1, 0, 100), (1, 20, 80)], [(1, 20, 80)], id="used twice"),
    pytest.param([(0, 50, 0, 50), (50, 100, 0, 50), (100, 150, 0, 50)], [(1, 0, 50)], [(1, 0, 50)] * 3, [(1, 0, 50)], id="used three times"),
    pytest.param([(0, 100, 0, 100), (100, 150, 50, 150)], [(1, 0, 150)], [(1, 0, 100), (1, 50, 150)], [(1, 50, 100)], id="partly used twice"),
    pytest.param([(0, 100, 0, 100), (20, 60, 20, 60, UPPER)], [(1, 0, 100)], [(1, 0, 100)], [], id="copy on top, in sync"),
    pytest.param([(0, 100, 0, 100), (20, 60, 21, 61, UPPER)], [(1, 0, 100)], [(1, 0, 100), (1, 21, 61)], [(1, 21, 61)], id="copy on top, one frame off"),
    pytest.param([(0, 100, 0, 100), (90, 150, 90, 150, UPPER)], [(1, 0, 150)], [(1, 0, 150)], [], id="copy on top runs on"),
    pytest.param([(0, 100, 0, 100), (0, 50, 0, 100, UPPER | {"speed": 200.0})], [(1, 0, 100)], [(1, 0, 100)] * 2, [(1, 0, 100)], id="copy on top, faster"),
    pytest.param([(0, 50, 0, 50), (50, 80, 0, 30, SECOND), (80, 130, 50, 100)], [(1, 0, 100), (2, 0, 30)],
                 [(1, 0, 50), (2, 0, 30), (1, 50, 100)], [], id="other recording in between"),
    pytest.param([(0, 50, 50, 100, {"speed": -100.0}), (50, 100, 0, 50, {"speed": -100.0})], [(1, 0, 100)],
                 [(1, 50, 100), (1, 0, 50)], [], id="reversed"),
    pytest.param([(0, 100, 0, 100), (100, 130, 99, 100, {"speed": 0.0})], [(1, 0, 100)], [(1, 0, 100), (1, 99, 100)], [(1, 99, 100)], id="ends on a freeze frame"),
    pytest.param([(0, 62, 1140, 1202)], [(1, 1140, 1200)], [(1, 1140, 1200)], [], id="Resolve counts past the last frame"),
    pytest.param([(0, 2, 1200, 1202)], [(1, 1199, 1200)], [(1, 1199, 1200)], [], id="only frames past the end"),
])
def test_kept_shown_and_repeated(label, pieces, kept, shown, repeated):
    final = label(*pieces)
    assert (frames(final.kept), frames(final.shown), frames(final.repeated)) == (kept, shown, repeated)


@pytest.mark.parametrize(("position", "left_end", "right_start"), [
    (501, 500, 500), (751, 750, 750), (900, 899, 899), (7, 7, 6), (250, 250, 249), (1100, 1099, 1098),
])
def test_split_59_94_footage_on_a_60_fps_timeline_is_not_a_cut(label, position, left_end, right_start):
    """Source frames as Resolve 21.2.2 reported them for one clip split at these timeline frames."""
    final = label((0, position, 0, left_end), (position, 1181, right_start, 1180), rate="60000/1001")
    assert frames(final.kept, "60000/1001") == [(1, 0, 1180)]
    assert (len(final.shown), final.repeated) == (1, [])


def test_split_between_two_timeline_frames_of_30_fps_footage_is_no_repeat(label):
    """Frame 15 is half on screen before the inserted clip and half after it, but never shown again."""
    final = label((0, 31, 0, 16), (31, 91, 0, 30, SECOND), (91, 150, 15, 45), rate="30")
    assert frames(final.kept, "30") == [(1, 0, 45), (2, 0, 30)]
    assert final.repeated == []


@pytest.mark.parametrize("speed", [100.0, 33.0, 87.43, 110.0, 250.0])
@pytest.mark.parametrize("rate", ["60", "60000/1001", "30", "24000/1001"])
def test_only_removals_become_cuts(label, rate, speed):
    """Random splits, some of which remove two or more source frames. Source starts are rounded down as in Resolve."""
    chance = random.Random(f"{rate} {speed}")
    step = Fraction(rate) / 60 * Fraction(str(speed)) / 100
    for _ in range(50):
        pieces, removals = [], 0
        position, source = chance.randint(0, 40000), Fraction(chance.randint(0, 50))
        for number in range(chance.randint(2, 8)):
            if number and chance.random() < 0.5:
                source += 2 + Fraction(chance.randint(0, 40), 10)
                removals += 1
            length = chance.randint(1, 40)
            first = floor(source)
            pieces.append((position, position + length, first, first + max(1, floor(length * step + Fraction(1, 2))), {"speed": speed}))
            position, source = position + length, source + length * step
        assert len(label(*pieces, rate=rate).shown) == removals + 1, pieces


def test_one_frame_cut_in_30_fps_footage_is_found(label):
    final = label((0, 40, 0, 20), (40, 100, 21, 51), rate="30")
    assert frames(final.kept, "30") == frames(final.shown, "30") == [(1, 0, 20), (1, 21, 51)]


def test_mic_without_its_picture(label):
    final = label(
        (0, 60, 100, 160), (0, 100, 100, 200, MIC),  # the voice runs on after the picture
        (100, 150, 500, 550, MIC | {"audio_track": 3}),  # game sound alone is not speech
        (150, 200, 700, 750, MIC | {"recording": 2}),
    )
    assert frames(final.mic_only) == [(1, 160, 200), (2, 700, 750)]
    assert [clip.audio for clip in final.clips] == [None, "mic", "game", "mic"]


def test_footage_with_a_misread_rate_is_refused(label):
    with pytest.raises(DiffError, match="Resolve reads 59.9401 fps, but the file has 60 fps"):
        label((0, 50, 0, 50, {"frame_rate": Fraction(60000, 1001)}))


@pytest.mark.parametrize("pieces", [
    [],
    [(0, 50, 0, 50, {"path": Path("C:/Raw/other video.mkv")})],
    [(0, 50, 0, 50, MIC)],
    [(0, 50, 0, 0, {"kind": "unreadable", "path": None})],
], ids=["empty", "another video", "sound only", "Fusion clip only"])
def test_timeline_without_footage_of_this_video_is_refused(label, pieces):
    with pytest.raises(DiffError, match="belongs to another video or is empty"):
        label(*pieces)


def test_every_clip_is_listed_with_its_kind(label):
    folders = {Path("D:/Lib/SFX"): "sfx", Path("D:/Lib/PNG"): "png"}
    final = label(
        (0, 60, 120, 180, {"zoom": 1.5}),
        (10, 40, 0, 1, UPPER | {"path": Path("D:/Lib/PNG/face.png"), "speed": 0.0}),
        (10, 25, 24, 39, {"media": "audio", "track": 4, "path": Path("D:/Lib/SFX/pop.wav"), "frame_rate": Fraction(24)}),
        (20, 30, 0, 1, UPPER | {"path": Path("D:/Downloads/pop.wav")}),
        (30, 40, 0, 0, UPPER | {"kind": "generated", "path": None}),
        folders=folders,
    )
    assert [(clip.kind, clip.name, clip.start) for clip in final.clips] == [
        ("recording", "clip 1.mkv", 0), ("png", "face.png", 1 / 6), ("sfx", "pop.wav", 1 / 6),
        ("unknown", "pop.wav", 1 / 3), ("generated", "generated", 0.5),
    ]
    recording, _, sound, _, title = final.clips
    assert (recording.source.start, recording.source_start, recording.zoom) == (2, None, 1.5)
    assert (sound.source, sound.source_start, title.source_start) == (None, 1, None)
    assert final.edit_page_keyframes == "cannot tell"


@pytest.fixture
def folders() -> dict:
    """Library folders inside each other and inside the raw footage folder."""
    library = Library.model_construct(
        sfx_dir=Path("D:/Lib/SFX"), music_dir=Path("D:/Lib"), png_dir=Path("D:/Raw/Video/PNG"), green_screen_dir=Path("D:/Raw/Video/PNG/Green"),
    )
    config = Config.model_construct(library=library, workspace_dir=Path("D:/work"))
    return folder_kinds(config, Project.model_construct(raw_footage_dir=Path("D:/Raw/Video"), final_video_dir=Path("D:/Lib/SFX/Final")))


@pytest.mark.parametrize(("path", "kind"), [
    ("D:/Lib/song.mp3", "music"),
    ("D:/Lib/Other/song.mp3", "music"),
    ("D:/Lib/SFX/deep/er/pop.wav", "sfx"),
    ("d:\\LIB\\sfx\\POP.WAV", "sfx"),
    ("D:/Lib/SFX/../song.mp3", "music"),
    ("D:/Lib/SFX 2/pop.wav", "music"),
    ("D:/Lib/SFX/Final/video.mp4", "unknown"),
    ("D:/Library/song.mp3", "unknown"),
    ("D:/Raw/Video/PNG/face.png", "png"),
    ("D:/Raw/Video/PNG/Green/boom.mp4", "green_screen"),
    ("D:/Raw/Video/skipped take.mkv", "unknown"),
    ("E:/Lib/SFX/pop.wav", "unknown"),
])
def test_most_specific_folder_decides(folders, path, kind):
    assert classify(Path(path), folders) == kind


def test_library_on_the_root_of_a_drive():
    assert classify(Path("E:/deep/pop.wav"), {Path("E:/"): "sfx"}) == "sfx"
