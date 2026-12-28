"""Background music: where every piece lands after the user's edit, how files are heard, and what the director may ask for."""

import random
import subprocess
import wave
from fractions import Fraction
from itertools import pairwise
from pathlib import Path

import numpy as np
import pytest
from talk import say
from test_director import Desk
from test_library import write_beeps
from test_zooms import FIRST, LAST, SECOND, SPEECH, shown

from roughcut.intervals import overlap, subtract
from roughcut.media.music import measure_tune
from roughcut.plan.music import Tune, place_tunes
from roughcut.plan.spans import plan_pins
from roughcut.schemas.edit_plan import Music

WHOLE = [(0, 6000, 0)]  # 100 s at 60 fps
TUNES = {
    "a": Tune(Path("a"), 0.0, 100.0, -10.0),
    "b": Tune(Path("b"), 0.0, 100.0, -10.0),
    "short": Tune(Path("short"), 0.0, 10.0, -10.0),
    "late": Tune(Path("late"), 5.0, 100.0, -10.0),  # five silent seconds first
}


def play(file: str, start: float, end: float, recording: str = "rec01", **more) -> Music:
    name = f"{recording}_seg_0001"
    return Music(id=name, to=name, file=file, recording=recording, start=start, end=end, at=start, **more)


def place(music, pieces=tuple(WHOLE), taken=(), tunes=TUNES, rate: str = "60"):
    return place_tunes(music, shown(*pieces, rate=rate), Fraction(rate), tunes, taken)


@pytest.mark.parametrize(("pieces", "music", "placed"), [
    pytest.param(WHOLE, [play("a", 10, 40)], [(0, 600, 1800, 0)], id="untouched"),
    pytest.param([(0, 1200, 0), (1200, 6000, 1800)], [play("a", 10, 40)], [(0, 600, 1200, 0)], id="over a cut"),
    pytest.param([(0, 1200, 0), (2400, 6000, 1200)], [play("a", 10, 40)], [(0, 600, 3000, 0)], id="over 20 s the user added"),
    pytest.param([(0, 1200, 0), (3000, 6000, 1200)], [play("a", 10, 40)], [(0, 600, 3600, 0)], id="exactly 30 s added"),
    pytest.param([(0, 1200, 0), (3001, 6000, 1200)], [play("a", 10, 40)], [(0, 3001, 1200, 0)], id="more than 30 s added, longest part"),
    pytest.param([(0, 6000, 0), (9000, 9600, 600)], [play("a", 10, 40)], [(0, 600, 1800, 0)], id="a part shown again later"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 40)], [(0, 600, 1200, 0), (1, 1800, 600, 0)], id="ends where the next starts"),
    pytest.param(WHOLE, [play("a", 10, 30), play("b", 30.25, 40)], [(0, 600, 1215, 0), (1, 1815, 585, 0)], id="0.25 s apart"),
    pytest.param(WHOLE, [play("a", 10, 30), play("b", 30.3, 40)], [(0, 600, 1200, 0), (1, 1818, 582, 0)], id="0.3 s apart"),
    pytest.param(WHOLE, [play("a", 10, 30, stop="cut"), play("b", 30.25, 40)], [(0, 600, 1200, 0), (1, 1815, 585, 0)], id="abrupt stop stays where it is"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 31.5)], [(0, 600, 3000, 0)], id="next one too short, the first goes on"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 40), play("a", 31, 50)], [(0, 600, 1260, 0), (2, 1860, 1140, 1260)], id="middle one left with 1 s"),
    pytest.param(WHOLE, [play("a", 10, 40), play("b", 10, 40)], [(1, 600, 1800, 0)], id="same moment"),
    pytest.param(WHOLE, [play("a", 10, 60), play("missing", 30, 40)], [(0, 600, 3000, 0)], id="next file is gone, the first goes on"),
    pytest.param(WHOLE, [play("a", 10, 30, stop="cut"), play("b", 30, 40), play("a", 45, 60)], [(0, 600, 1200, 0), (1, 1800, 600, 0), (2, 2700, 900, 1200)], id="same file goes on later"),
    pytest.param(WHOLE, [play("short", 10, 18), play("short", 30, 36)], [(0, 600, 480, 0), (1, 1800, 360, 0)], id="rest of the file too short, starts again"),
    pytest.param(WHOLE, [play("short", 10, 18), play("short", 30, 32)], [(0, 600, 480, 0), (1, 1800, 120, 480)], id="rest of the file fits exactly"),
    pytest.param(WHOLE, [play("late", 10, 40)], [(0, 600, 1800, 300)], id="silence at the start is left out"),
    pytest.param(WHOLE, [play("a", 10, 40, file_start=20.0)], [(0, 600, 1800, 1200)], id="from a moment of the file"),
    pytest.param(WHOLE, [play("a", 10, 20, file_start=20.0), play("a", 40, 50)], [(0, 600, 600, 1200), (1, 2400, 600, 1800)], id="goes on after an explicit start"),
    pytest.param([(0, 1200, 3000), (1200, 4200, 0)], [play("a", 10, 40), play("a", 50, 70)], [(1, 0, 1200, 0), (0, 1800, 1800, 1200)], id="later footage moved to the front"),
    pytest.param([(0, 6000, 0, "rec02")], [play("a", 10, 40)], [], id="same time in another recording"),
])
def test_where_music_lands(pieces, music, placed):
    found, skipped, _ = place(music, pieces)
    assert [(music.index(part.music), part.sound.frame, part.sound.length, part.sound.offset) for part in found] == placed
    assert len(found) + len(skipped) == len(music)


@pytest.mark.parametrize(("music", "taken", "placed", "refused", "shortened"), [
    pytest.param([play("a", 10, 40)], [(0, 6000)], [], [0], [], id="all"),
    pytest.param([play("a", 10, 40)], [(600, 660)], [(0, 660, 1740)], [], [0], id="same first frame"),
    pytest.param([play("a", 10, 40)], [(900, 1200)], [(0, 1200, 1200)], [], [0], id="in the middle, the longest part gets it"),
    pytest.param([play("a", 10, 40)], [(700, 2340)], [], [0], [], id="less than 2 s free on both sides"),
    pytest.param([play("a", 10, 40)], [(0, 600), (2400, 3000)], [(0, 600, 1800)], [], [], id="touching both ends"),
    pytest.param([play("a", 10, 40), play("b", 40, 60)], [(2000, 2800)], [(0, 600, 1400), (1, 2800, 800)], [], [0, 1], id="over the change of music"),
])
def test_sounds_the_user_has_placed(music, taken, placed, refused, shortened):
    found, skipped, partial = place(music, taken=taken)
    assert [(music.index(part.music), part.sound.frame, part.sound.length) for part in found] == placed
    assert ([music.index(item) for item, _ in skipped], [music.index(item) for item, _ in partial]) == (refused, shortened)


@pytest.mark.parametrize(("second", "fades", "offset"), [
    pytest.param(play("a", 30, 40), [(30, 0), (0, 60)], 1200, id="same file goes on"),
    pytest.param(play("a", 30, 40, file_start=20.0), [(30, 0), (0, 60)], 1200, id="explicit start at the same place"),
    pytest.param(play("a", 30, 40, file_start=50.0), [(30, 60), (30, 60)], 3000, id="another part of the file"),
    pytest.param(play("a", 30, 40, level=-20.0), [(30, 60), (30, 60)], 1200, id="another level"),
    pytest.param(play("b", 30, 40), [(30, 60), (30, 60)], 0, id="another file"),
    pytest.param(play("a", 30, 40, stop="cut"), [(30, 0), (0, 3)], 1200, id="abrupt stop at the end"),
])
def test_only_a_file_that_goes_on_has_no_fade(second, fades, offset):
    found, _, _ = place([play("a", 10, 30), second])
    assert [(part.fade_in, part.fade_out) for part in found] == fades
    assert found[1].sound.offset == offset


def test_gain_brings_every_file_to_its_level():
    tunes = {"a": Tune(Path("a"), 0, 100, -3.2), "b": Tune(Path("b"), 0, 100, -31.0)}
    found, _, _ = place([play("a", 10, 30), play("b", 30, 40, level=-20.0)], tunes=tunes)
    assert [part.gain for part in found] == [-21.8, 11.0]


@pytest.mark.parametrize(("loud", "level", "gain"), [(-55.0, -25.0, 30.0), (-55.1, -25.0, None), (-50.0, -20.0, 30.0), (0.0, -30.0, -30.0)])
def test_resolve_raises_a_clip_by_30_db_at_most(loud, level, gain):
    """Resolve ignores more without a word. The piece before one that is too quiet goes on."""
    tunes = TUNES | {"quiet": Tune(Path("quiet"), 0, 100, loud)}
    found, skipped, _ = place([play("a", 10, 60), play("quiet", 30, 40, level=level)], tunes=tunes)
    assert [part.gain for part in found] == [-15.0, *([] if gain is None else [gain])]
    assert [reason for _, reason in skipped] == ([] if gain is not None else ["the file is too quiet"])
    assert found[0].sound.length == (3000 if gain is None else 1200)


@pytest.mark.parametrize(("pieces", "music", "named"), [
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 40)], {0: "b"}, id="one inside"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 40), play("late", 45, 50)], {0: "b"}, id="two inside"),
    pytest.param(WHOLE, [play("a", 10, 90), play("b", 30, 80), play("late", 40, 50)], {0: "b", 1: "late"}, id="three deep"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 58)], {0: "b"}, id="exactly 2 s left"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 58.1)], {}, id="less than 2 s left"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 70)], {}, id="overlapping"),
    pytest.param(WHOLE, [play("a", 10, 60), play("b", 30, 31)], {}, id="the inner one is refused"),
    pytest.param([(0, 1200, 0), (1200, 1800, 4800), (1800, 4200, 1200)], [play("a", 10, 50), play("b", 80, 90)], {0: "b"}, id="footage moved inside by the user"),
])
def test_long_piece_that_does_not_come_back_is_listed(pieces, music, named):
    _, _, partial = place(music, pieces)
    assert {music.index(item): reason.partition(" takes over there")[0] for item, reason in partial} == named


@pytest.mark.parametrize("second", [play("a", 30, 60, file_start=99.0), play("b", 30, 40, file_start=99.0)])
def test_piece_with_nothing_to_hear_leaves_no_hole(second):
    """The file was replaced by a shorter one, or file_start is in the silence at its end."""
    found, skipped, _ = place([play("a", 10, 60), second])
    assert [item for item, _ in skipped] == [second]
    assert [(part.sound.frame, part.sound.length) for part in found] == [(600, 3000)]


def test_explicit_start_in_the_silence_before_the_music():
    """Silence at both ends of a file is not used."""
    assert place([play("late", 10, 40, file_start=0.0)])[0][0].sound.offset == 300


def test_file_that_is_too_short_is_named_once_and_with_a_useful_length():
    assert [reason for _, reason in place([play("short", 10, 40)])[2]] == ["the file ends 20 s too early"]
    assert "0 s too early" not in " ".join(reason for _, reason in place([play("short", 10, 20.1)])[2])


def test_a_refused_piece_is_not_also_called_partly_done():
    """Its footage is in two places, and the user has music in both."""
    pieces = [(0, 1200, 0), (6000, 7200, 1200)]
    found, skipped, partial = place([play("a", 10, 40)], pieces, taken=[(0, 9000)])
    assert (found, len(skipped), partial) == ([], 1, [])


@pytest.mark.parametrize("rate", ["60", "30", "24", "60000/1001"])
def test_random_edits(rate):
    """Pieces never overlap or cover the user's sounds, stay inside their file, and everything is accounted for once."""
    dice = random.Random(3)
    contradictions = 0
    for _ in range(200):
        pieces, position = [], 0
        for _ in range(dice.randint(1, 7)):
            position += dice.choice([0, 0, 200, 2500])
            length = dice.randint(1, 2500)
            pieces.append((position, position + length, dice.randint(0, 6000)))
            position += length
        music = [
            play(dice.choice(["a", "b", "short", "late", "missing"]), start, start + dice.uniform(2, 60),
                 stop=dice.choice(["fade", "cut"]), file_start=dice.choice([None, None, 7.0]))
            for start in (dice.uniform(0, 100) for _ in range(dice.randint(1, 6)))
        ]
        taken = [(start, start + dice.randint(1, 900)) for start in (dice.randint(0, position) for _ in range(dice.randint(0, 3)))]
        found, skipped, partial = place(music, pieces, taken, rate=rate)
        assert sorted(map(id, [*(part.music for part in found), *(item for item, _ in skipped)])) == sorted(map(id, music))
        contradictions += not {id(item) for item, _ in partial} <= {id(part.music) for part in found}
        blocked = subtract([(0, 10**6)], subtract([(0, 10**6)], taken))
        for part in found:
            start, end = part.sound.frame, part.sound.frame + part.sound.length
            tune = TUNES[part.music.file]
            assert end - start >= 2 * Fraction(rate) and not overlap(blocked, start, end)
            assert float(tune.start * Fraction(rate)) <= part.sound.offset
            assert part.sound.offset + part.sound.length <= float(tune.end * Fraction(rate))
            assert part.fade_in + part.fade_out <= part.sound.length
        assert all(before.sound.frame + before.sound.length <= after.sound.frame for before, after in pairwise(found))
    assert contradictions == 0, "partly done and refused at once"


def test_level_and_silent_ends(tmp_path):
    write_beeps(tmp_path / "song.wav", (1, 0), (8, 0.5), (1, 0))
    tune = measure_tune(tmp_path / "song.wav")
    assert (tune.start, tune.end) == pytest.approx((0.98, 9.05), abs=0.02)
    assert tune.level == pytest.approx(-6.0, abs=0.3)


def test_long_silence_does_not_count_for_the_level(tmp_path):
    """Some files end with minutes of nothing. The music in them would otherwise be made far too loud."""
    write_beeps(tmp_path / "song.wav", (2, 0.5), (60, 0))
    assert measure_tune(tmp_path / "song.wav").level == pytest.approx(-6.0, abs=0.5)


@pytest.mark.parametrize("right", [1, 0, -1], ids=["same", "left only", "opposite"])
def test_level_of_stereo_is_what_the_meter_shows(tmp_path, right):
    """The meter shows each side. In a mono mix, sides that differ get quieter or cancel out."""
    left = (16000 * np.sin(np.arange(5 * 8000) * 0.3)).astype("<i2")
    with wave.open(str(tmp_path / "wide.wav"), "wb") as file:
        file.setparams((2, 2, 8000, 0, "NONE", ""))
        file.writeframes(np.column_stack([left, right * left]).tobytes())
    tune = measure_tune(tmp_path / "wide.wav")
    assert tune and tune.level == pytest.approx(-6.2, abs=0.5)


def test_loud_side_of_more_than_two_channels(tmp_path):
    """Only the fourth of six channels has sound."""
    sides = np.zeros((5 * 8000, 6), dtype="<i2")
    sides[:, 3] = 16000 * np.sin(np.arange(len(sides)) * 0.3)
    with wave.open(str(tmp_path / "wide.wav"), "wb") as file:
        file.setparams((6, 2, 8000, 0, "NONE", ""))
        file.writeframes(sides.tobytes())
    assert measure_tune(tmp_path / "wide.wav").level == pytest.approx(-6.2, abs=0.5)


def test_file_without_sound_but_with_a_picture(tmp_path):
    """A cover or a video that was named like music."""
    path = tmp_path / "cover.mp4"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=size=64x64:duration=1", str(path)], check=True)
    assert measure_tune(path) is None


@pytest.mark.parametrize("parts", [[], [(5, 0)], [(0.004, 0.5)]], ids=["empty", "silent", "4 ms"])
def test_file_that_is_no_music(tmp_path, parts):
    write_beeps(tmp_path / "x.wav", *(parts or [(0, 0)]))
    tune = measure_tune(tmp_path / "x.wav")
    assert tune is None or tune.end < 0.1


def test_damaged_file(tmp_path):
    (tmp_path / "x.mp3").write_bytes(b"not music")
    assert measure_tune(tmp_path / "x.mp3") is None


@pytest.fixture
def desk(tmp_path, new_recording, monkeypatch):
    desk = Desk(tmp_path, new_recording)
    folder = tmp_path / "lib" / "music" / "calm"
    folder.mkdir(parents=True)
    write_beeps(folder / "song.wav", (90, 0.5))
    write_beeps(folder / "sting.wav", (4, 0.5))
    desk.ingest((SPEECH, 100), (say("Hi there my friend.", 1), 10))
    desk.ask("get_chunk_index")
    # The recordings of this desk have no files behind them.
    monkeypatch.setattr("roughcut.video.probe_recording", lambda path, name: next(
        item.recording for item in desk.video.load_index().recordings if item.recording.id == name
    ))
    return desk


def song(**more) -> dict:
    return {"id": FIRST, "to": LAST, "file": "calm/song.wav"} | more


def test_director_places_music_with_its_marker(desk):
    answer = desk.patch(1, music=[song(note="calm"), song(id=SECOND, after="it", until="over", level=-20, stop="cut")])
    assert answer.startswith("saved version 2") and "fix only" not in answer
    saved = desk.plan(2).music
    assert [(item.id, item.start, item.end, item.level, item.stop) for item in saved] == [(FIRST, 0.85, 80.85, -25.0, "fade"), (SECOND, 12.7, 80.7, -20.0, "cut")]
    assert [(pin.id, pin.kind, pin.note) for pin in plan_pins(desk.plan(2))][0] == (f"music:{FIRST}@0.850", "music", f"calm/song.wav at -25 dB, up to {LAST}: calm")
    assert "2 pieces of music" in desk.ask("get_chunk_index")
    assert "{music calm/song.wav to rec01_seg_0003}" in desk.ask("get_chunk", chapter_id="ch01")


@pytest.mark.parametrize(("entry", "message"), [
    (song(file="calm/sing.wav"), "music file not found: calm/sing.wav, similar names: "),
    (song(file=""), "file"),
    (song(id=LAST, to=FIRST), "does not come after"),
    (song(to="rec02_seg_0001"), "same recording"),
    (song(to="rec01_seg_0099"), "rec01_seg_0099"),
    ({"id": FIRST, "file": "calm/song.wav"}, "to"),
    (song(level=-19.9), "level"), (song(level=-31), "level"), (song(level=float("nan")), "level"),
    (song(stop="loop"), "stop"),
    (song(to=FIRST), "at least 2 s"),
    (song(seconds=500), "0.0 s"),
    (song(after="never said"), "not in the sentence"),
    (song(until="never said"), "not in the sentence"),
    (song(id="rec01_gap_0001", after="left"), "has no words"),
    (song(to="rec01_gap_0001", until="left"), "has no words"),
    (song(file_start=89), "file_start is too late"),
    (song(file_start=-1), "file_start"), (song(file_start=float("nan")), "file_start"),
    (song(seconds="2"), "seconds"),
    ("song", "music[0]"),
])
def test_wrong_music_is_named_and_the_others_count(desk, entry, message):
    answer = desk.patch(1, music=[entry, song(id=SECOND)])
    assert answer.startswith("saved version 2") and message in answer
    assert [item.id for item in desk.plan(2).music] == [SECOND]


def test_file_too_short_for_its_part_is_reported(desk):
    keep = {"id": "rec01_gap_0001", "action": "keep", "reason": "joke"}
    answer = desk.patch(1, keep, music=[song(file="calm/sting.wav")])
    assert "calm/sting.wav only lasts 4 s from there" in answer
    assert "only lasts 4 s" in desk.ask("validate_plan")
    assert "only lasts" not in desk.patch(2, music=[song(), song(id=SECOND)])


def test_replace_move_and_remove(desk):
    desk.patch(1, music=[song()], zooms=[{"id": FIRST, "size": "medium"}])
    desk.patch(2, music=[song(level=-20)])
    assert [item.level for item in desk.plan(3).music] == [-20.0]
    answer = desk.patch(3, {"id": FIRST, "action": "cut", "reason": "off_topic"})
    assert desk.plan(4).music[0].at == pytest.approx(desk.kept(4)[0][0], abs=0.001)
    assert "the footage for" not in answer  # the music goes on after the block that was cut
    assert "has no music to remove" in desk.patch(4, notes=["x"], remove_music=[SECOND])
    desk.patch(5, remove_music=[FIRST])
    assert (desk.plan(6).music, len(desk.plan(6).zooms)) == ([], 1)


def test_cut_footage_is_reported(desk):
    desk.patch(1, music=[song(id="rec01_gap_0001", to=SECOND)])
    answer = desk.patch(2, {"id": SECOND, "action": "cut", "reason": "x"}, {"id": "rec01_gap_0001", "action": "cut", "reason": "x"})
    assert "rec01_gap_0001: the footage for calm/song.wav is cut" in answer


def test_plan_without_the_music_field(desk):
    desk.patch(1, notes=["hello"])
    path = desk.workspace / "plans" / "edit_plan_v002.json"
    path.write_text(desk.plan(2).model_dump_json(exclude={"music"}), encoding="utf-8")
    assert desk.plan(2).music == []
    assert desk.patch(2, music=[song()]).startswith("saved version 3")


def test_deleted_file_can_still_be_removed_from_the_plan(desk, tmp_path):
    desk.patch(1, music=[song()])
    (tmp_path / "lib" / "music" / "calm" / "song.wav").unlink()
    assert "music file not found: calm/song.wav" in desk.ask("validate_plan")
    assert desk.patch(2, remove_music=[FIRST]).startswith("saved version 3")
    assert desk.plan(3).music == []
