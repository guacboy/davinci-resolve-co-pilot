"""What the director hears of a cut: silences that are left, and cuts while the user is still talking."""

import re

import numpy as np
import pytest
from talk import say
from test_director import Desk
from test_loudness import LOUD, QUIET

from roughcut.errors import RecordingError
from roughcut.ingest import levels as levels_module
from roughcut.ingest.levels import mic_levels, save_levels
from roughcut.media.probe import probe_recording
from roughcut.plan.speech import Voice
from roughcut.schemas.chunk_index import Word

FIRST, SECOND = "rec01_seg_0001", "rec01_seg_0002"
SILENCE = {"id": FIRST, "action": "trim", "reason": "pacing", "silence": True}
PAUSE = [*say("We go", 1), *say("left now okay.", 2.3)]  # one sentence with 0.6 s of silence in it
PAUSE_HEARD = [(1, 1.7), (2.3, 3.4)]


@pytest.fixture
def talk(tmp_path, new_recording):
    """A video of 30 s where the mic hears a voice in these ranges."""
    desk = Desk(tmp_path, new_recording)

    def make(words, voices, padding: int = 40):
        desk.set_padding(padding)
        desk.ingest((words, 30))
        heard = np.full(3000, QUIET, np.float32)
        for start, end in voices:
            heard[round(start * 100):round(end * 100)] = LOUD
        save_levels(heard, desk.video.load_index().recordings[0].recording, desk.workspace)
        desk.ask("get_chunk_index")
        return desk

    return make


def cut_lines(desk) -> list[str]:
    return [line for line in desk.ask("read_cut").splitlines() if re.search(r" rec01_|^\[\d+ sentences cut\]", line)]


# The saved loudness

@pytest.fixture
def decoded(monkeypatch):
    """Counts how often a recording is decoded. It is completely silent."""
    calls = []

    def decode(recording, _folder):
        calls.append(recording.id)
        return np.zeros(0, np.int16), None

    monkeypatch.setattr(levels_module, "decode_tracks", decode)
    return calls


def test_loudness_comes_from_the_recording_once(make_obs_file, tmp_path):
    path = make_obs_file(tmp_path / "clip.mkv", mic="0.5*sin(3000*t)*between(t,0.5,1)")
    recording = probe_recording(path, "rec01")
    measured = mic_levels(recording, tmp_path / "work")
    path.unlink()
    saved = mic_levels(recording, tmp_path / "work")
    assert (len(saved), saved[75] > -12, saved[20], saved[150]) == (200, True, QUIET, QUIET)
    assert saved == pytest.approx(measured, abs=0.05)
    assert [item.name for item in (tmp_path / "work").iterdir()] == ["levels"]
    with pytest.raises(RecordingError, match="clip.mkv"):
        mic_levels(recording, tmp_path / "other")


def test_every_damaged_file_is_measured_again(new_recording, tmp_path, decoded):
    recording = new_recording(frames=1800)
    save_levels(np.random.default_rng(1).uniform(-90, 0, 3000), recording, tmp_path)
    [path] = (tmp_path / "levels").iterdir()
    good = path.read_bytes()
    flipped = [good[:at] + bytes([good[at] ^ 0xFF]) + good[at + 1:] for at in range(28, 1200, 42)]
    wrong = []
    for content in [b"", b"hello" * 50, good[:len(good) // 2], good[:-1], *flipped]:
        path.write_bytes(content)
        try:
            levels = mic_levels(recording, tmp_path)
        except Exception as error:  # any error here would reach the director
            wrong.append(repr(error))
        else:
            assert len(levels) == 3000
    assert wrong == []
    assert decoded


def test_loudness_of_an_older_recording_is_not_used(new_recording, tmp_path, decoded):
    old = new_recording(frames=1800).model_copy(update={"file_size": 10, "modified_ns": 1})
    save_levels(np.full(3000, LOUD), old, tmp_path)
    assert mic_levels(old, tmp_path).max() == LOUD
    assert decoded == []
    for changed in ({"file_size": 11}, {"modified_ns": 2}):
        assert mic_levels(old.model_copy(update=changed), tmp_path).max() == QUIET
    assert len(decoded) == 2


def test_recording_that_cannot_be_heard(tmp_path, new_recording):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((PAUSE, 30), (say("Hi there.", 1), 10))
    save_levels(np.full(3000, QUIET), desk.video.load_index().recordings[0].recording, desk.workspace)
    answer = desk.ask("read_cut")
    assert "The sound of some recordings cannot be read" in answer.splitlines()[0]
    assert "rec02_seg_0001 Hi there." in answer
    assert desk.patch(1, {"id": "rec02_seg_0001", "action": "cut", "reason": "x"}).startswith("saved version 2")


# Cuts while the user is talking

@pytest.mark.parametrize(("quiet", "goes_on"), [
    pytest.param((0, 0), True, id="never quiet"),
    pytest.param((1.03, 1.2), True, id="quiet just after"),
    pytest.param((1.02, 1.2), False, id="quiet 0.02 s later"),
    pytest.param((0.8, 0.97), True, id="quiet just before"),
    pytest.param((0.8, 0.98), False, id="quiet 0.02 s earlier"),
])
def test_quiet_moment_next_to_a_cut(quiet, goes_on):
    levels = np.full(200, LOUD)
    levels[round(quiet[0] * 100):round(quiet[1] * 100)] = QUIET
    assert Voice(levels, -42).goes_on(1.0) is goes_on


@pytest.mark.parametrize("at", [0, 0.02, 1.98, 2, 5])
def test_edge_of_a_recording_is_never_in_the_middle_of_speech(at):
    assert Voice(np.full(200, LOUD), -42).goes_on(at) is False


def test_cut_in_a_sentence_names_the_nearest_pauses(talk):
    desk = talk([*say("One two", 1), *say("three four five six", 2.3), *say("seven eight.", 4.3)], [(1, 1.7), (2.3, 3.8), (4.3, 5.0)])
    trim = {"id": FIRST, "action": "trim", "reason": "pacing", "text": "One two three four"}
    answer = desk.patch(1, trim)
    problem = f'{FIRST}: the voice goes on across the cut after "four". The nearest pauses: after "two" ({FIRST}), after "six" ({FIRST})'
    assert answer.startswith("saved version 2") and problem in answer
    assert "1 cuts are in the middle of speech" in desk.ask("read_cut")
    assert cut_lines(desk)[0].endswith("three four {voice goes on} (trimmed)")
    assert "the voice goes on" not in desk.patch(2, trim | {"text": "One two"})
    assert 'across the cut before "five"' in desk.patch(3, trim | {"text": "five six seven eight"})
    assert cut_lines(desk)[0].endswith(f"{FIRST} {{voice goes on}} five six {{0.5 s silent}} seven eight. (trimmed)")


def test_sentence_cut_away_from_its_neighbor(talk):
    desk = talk([*say("We go left.", 1), *say("Then right.", 2.2), *say("Bye.", 10)], [(1, 2.9), (10, 10.3)])
    answer = desk.patch(1, {"id": SECOND, "action": "cut", "reason": "off_topic"})
    assert f'{FIRST}: the voice goes on across the cut after "left."' in answer
    assert f"after \"right.\" ({SECOND})" in answer


# Silences

def test_silence_is_shown_and_removed(talk):
    desk = talk(PAUSE, PAUSE_HEARD)
    assert cut_lines(desk) == [f"0:00:00 {FIRST} We go {{0.6 s silent}} left now okay."]
    assert "1 silences over 0.3 s are left, 0.6 s together" in desk.ask("read_cut")
    desk.patch(1, SILENCE)
    assert desk.kept(2) == [(0.96, 1.74), (2.26, 3.44)]
    assert cut_lines(desk) == [f"0:00:00 {FIRST} We go left now okay."]
    assert "silences over" not in desk.ask("read_cut")
    assert "nothing changed" in desk.patch(2, SILENCE)


@pytest.mark.parametrize(("length", "is_shown"), [(0.3, False), (0.31, True)])
def test_shortest_silence_that_is_shown(talk, length, is_shown):
    desk = talk([*say("We", 1), *say("go.", 1.3 + length)], [(1, 1.3), (1.3 + length, 1.6 + length)])
    assert ("s silent}" in cut_lines(desk)[0]) is is_shown
    desk.patch(1, SILENCE)
    assert len(desk.kept(len(desk.plan_names()))) == 1 + is_shown


TEXT = {"id": FIRST, "action": "trim", "reason": "pacing", "text": "We go left now"}


@pytest.mark.parametrize("patches", [
    pytest.param([[TEXT | {"silence": True}]], id="one entry"),
    pytest.param([[TEXT], [SILENCE]], id="silence later"),
    pytest.param([[TEXT, SILENCE]], id="two entries of one patch"),
    pytest.param([[SILENCE, TEXT]], id="silence first"),
    pytest.param([[TEXT | {"text": "We go left"}], [TEXT, SILENCE]], id="over an earlier trim"),
    pytest.param([[TEXT | {"text": "We go left"}], [SILENCE, TEXT]], id="over an earlier trim, silence first"),
])
def test_silence_and_text_together(talk, patches):
    desk = talk(PAUSE, PAUSE_HEARD)
    for version, edits in enumerate(patches, start=1):
        desk.patch(version, *edits)
    assert desk.kept(len(patches) + 1) == [(0.96, 1.74), (2.26, 3.04)]
    assert cut_lines(desk)[0].startswith(f"0:00:00 {FIRST} We go left now ")


def test_silence_after_going_back_to_the_draft(talk):
    desk = talk(PAUSE, PAUSE_HEARD)
    desk.patch(1, TEXT)
    desk.patch(2, {"id": FIRST, "action": "draft"}, SILENCE)
    assert desk.kept(3) == [(0.96, 1.74), (2.26, 3.44)]
    desk.patch(3, TEXT)  # a new trim in a later patch replaces the silence
    assert desk.kept(4) == [(0.96, 3.04)]


@pytest.mark.parametrize("between", ["cut", "keep", "draft"])
def test_another_decision_forgets_the_silence(talk, between):
    """Only the last trim counts after the block got another decision in the same patch."""
    desk = talk(PAUSE, PAUSE_HEARD)
    desk.patch(1, SILENCE, {"id": FIRST, "action": between, "reason": "story"}, TEXT)
    assert desk.kept(2) == [(0.96, 3.04)]


@pytest.mark.parametrize(("length", "is_shown"), [(0.58, False), (0.62, True)])
def test_high_padding_only_shows_what_can_be_removed(talk, length, is_shown):
    """With 200 ms on both sides, a silence needs 0.6 s before a trim can remove 0.2 s of it."""
    desk = talk([*say("We", 1), *say("go.", 1.3 + length)], [(1, 1.3), (1.3 + length, 1.6 + length)], 200)
    assert ("s silent}" in cut_lines(desk)[0]) is is_shown
    assert ("silences over" in desk.ask("read_cut")) is is_shown
    desk.patch(1, SILENCE)
    assert len(desk.kept(len(desk.plan_names()))) == 1 + is_shown


def test_edits_after_the_silence_was_removed(talk):
    desk = talk(PAUSE, PAUSE_HEARD)
    draft = desk.kept(1)
    desk.patch(1, SILENCE)
    desk.patch(2, {"id": FIRST, "action": "cut", "reason": "off_topic"})
    assert desk.kept(3) == []
    desk.patch(3, {"id": FIRST, "action": "keep", "reason": "story"})
    assert desk.kept(4) == draft
    desk.patch(4, SILENCE)
    desk.patch(5, {"id": FIRST, "action": "draft"})
    assert (desk.kept(6), desk.plan(6).edits) == (draft, [])


def test_silence_between_two_sentences_is_shown_once(talk):
    desk = talk([*say("We go left.", 1), *say("Then right.", 2.7)], [(1, 2.1), (2.7, 3.4)])
    assert " ".join(cut_lines(desk)).count("s silent}") == 1
    desk.patch(1, SILENCE)
    assert desk.kept(2) == [(0.96, 2.14), (2.66, 3.44)]


@pytest.mark.parametrize(("spoken", "length"), [
    pytest.param((3.0, 3.3), 0.38, id="a word of 0.3 s"),
    pytest.param((3.0, 3.1), 0.18, id="a word of 0.1 s"),
])
def test_word_recognized_too_long_stays_between_two_silences(talk, spoken, length):
    """The middle of "so" is silent. Its sound still has to stay, and the director still has to read it."""
    desk = talk([*say("We go", 1), Word(start=1.8, end=5.0, text="so"), *say("left.", 5.1)], [(1, 1.7), spoken, (5.1, 5.4)])
    desk.patch(1, SILENCE)
    assert [round(end - start, 3) for start, end in desk.kept(2)] == [0.78, length, 0.38]
    assert cut_lines(desk) == [f"0:00:00 {FIRST} We go so left."]


@pytest.mark.parametrize("padding", [20, 40, 200])
@pytest.mark.parametrize(("words", "voices"), [
    pytest.param([Word(start=1, end=4, text="So"), *say("we go.", 4.1)], [(1, 1.1), (4.1, 4.8)], id="first word"),
    pytest.param([*say("We go", 1), Word(start=1.8, end=5, text="so.")], [(1, 1.7), (1.8, 1.9)], id="last word"),
    pytest.param([*say("We go", 1), Word(start=1.8, end=5, text="so.")], [(1, 1.7), (4.9, 5)], id="last word, heard at its end"),
])
def test_long_word_at_the_edge_of_a_sentence_stays(talk, words, voices, padding):
    desk = talk(words, voices, padding)
    desk.patch(1, SILENCE)
    for start, end in voices:
        assert any(left <= start and end <= right for left, right in desk.kept(2)), desk.kept(2)
    assert "trimmed" not in cut_lines(desk)[0]


def test_silent_gap_that_is_kept(talk):
    desk = talk([*say("We go left.", 1), *say("Bye.", 10)], [(1, 2.1), (5, 5.5), (10, 10.3)])
    gap = {"id": "rec01_gap_0001", "action": "keep", "reason": "joke"}
    desk.patch(1, gap)
    assert "2 silences over 0.3 s are left, 7.4 s together" in desk.ask("read_cut")
    assert "(no speech, 7.8 s)" in cut_lines(desk)[1]
    desk.patch(2, gap | {"action": "trim", "silence": True})
    assert (4.96, 5.54) in desk.kept(3)
    assert "silences over" not in desk.ask("read_cut")


@pytest.mark.parametrize(("entry", "problem"), [
    (SILENCE | {"id": SECOND}, "there is no silence to remove in this block"),
    (SILENCE | {"to": SECOND}, "trim works on one block at a time"),
    (SILENCE | {"action": "cut"}, "text, start, end and silence only work with trim"),
    (SILENCE | {"silence": "please"}, "silence"),
])
def test_silence_that_cannot_be_removed(talk, entry, problem):
    desk = talk([*PAUSE, *say("Bye now.", 10)], [*PAUSE_HEARD, (9.5, 11.2)])
    before = desk.kept(1)
    assert problem in desk.patch(1, entry)
    assert desk.kept(len(desk.plan_names())) == before
