"""Transcription, segments, quiet speech and the transcript cache."""

import json
import os
import shutil
from types import SimpleNamespace

import numpy as np
import pytest
from fakes import FakeTranscriber

from roughcut.config import DeadAir
from roughcut.ingest import index as ingest_index
from roughcut.ingest import transcribe
from roughcut.ingest.index import _without_pauses, index_recording
from roughcut.ingest.segments import make_segments
from roughcut.ingest.transcribe import Transcriber, split_points
from roughcut.media.audio import SAMPLE_RATE
from roughcut.media.probe import probe_recording
from roughcut.plan.blocks import make_blocks
from roughcut.planners.silence_baseline import draft_ranges, keep_ranges
from roughcut.schemas.chunk_index import Transcript, Word


def word(start: float, end: float, text: str = "hello") -> Word:
    return Word(start=start, end=end, text=text)


@pytest.mark.parametrize(("duration", "silences", "expected"), [
    (0, [], []),
    (600, [], [(0, 600)]),
    (1300, [], [(0, 600), (600, 1200), (1200, 1300)]),
    (1000, [(500, 520)], [(0, 510), (510, 1000)]),
    (1000, [(310, 330), (590, 610), (598, 604)], [(0, 600), (600, 1000)]),
    (1000, [(100, 200)], [(0, 600), (600, 1000)]),
    (1000, [(0, 1000)], [(0, 500), (500, 1000)]),
])
def test_split_points(duration, silences, expected):
    assert split_points(duration, silences) == expected


class FakeModel:
    """Hears one word at the loudest sample of each piece. Fails on a silent piece like faster-whisper."""

    def transcribe(self, piece, **_options):
        if not piece.any():
            raise IndexError("list index out of range")
        start = float(np.argmax(piece)) / SAMPLE_RATE
        return [SimpleNamespace(words=[SimpleNamespace(start=start, end=start + 0.25, word=" hi")])], None


def test_words_keep_their_time_after_a_split(monkeypatch, capsys):
    monkeypatch.setattr(transcribe, "PIECE_SECONDS", 10)
    transcriber = Transcriber("fake", "en")
    vars(transcriber)["_model"] = FakeModel()  # fills the cached property, so no model is loaded
    samples = np.zeros(35 * SAMPLE_RATE, dtype=np.int16)
    for second in (2, 9, 33):
        samples[second * SAMPLE_RATE] = 20000
    # Pieces: 0 to 8, 8 to 18, 18 to 28 (silent), 28 to 35.
    words = transcriber.words(samples, [(7, 9)])
    assert [(heard.start, heard.end, heard.text) for heard in words] == [(2, 2.25, "hi"), (9, 9.25, "hi"), (33, 33.25, "hi")]
    assert "no words recognized from 18 s to 28 s" in capsys.readouterr().out


def test_segments():
    words = [
        word(0.04, 0.5, "Um,"), word(0.52, 0.9, "Hello"), word(1.0, 1.26, "there."), word(1.3, 1.5, "Next"),
        word(2.2, 2.4, "pause"), word(2.5, 17.1, "long"), word(17.2, 17.6, "over"),
    ]
    found = [(part.id, part.start, part.end, part.text) for part in make_segments(words, "rec02")]
    assert found == [
        ("rec02_seg_0001", 0.5, 1.3, "Hello there."),
        ("rec02_seg_0002", 1.3, 1.5, "Next"),
        ("rec02_seg_0003", 2.2, 17.1, "pause long"),
        ("rec02_seg_0004", 17.2, 17.6, "over"),
    ]
    assert make_segments([], "rec01") == make_segments([word(0, 1, "uh")], "rec01") == []


@pytest.fixture(scope="module")
def silent_mic(make_obs_file, tmp_path_factory):
    """Six seconds without mic sound and one loud game moment from 4.0 to 4.5."""
    folder = tmp_path_factory.mktemp("silent mic")
    return make_obs_file(folder / "clip.mkv", seconds=6, game="0.3*sin(2*PI*440*t)*between(t,4,4.5)")


@pytest.fixture(scope="module")
def talking_mic(make_obs_file, tmp_path_factory):
    """Loud speech from 1.0 to 1.5 and 4.0 to 4.5, softer speech after it until 5.2."""
    folder = tmp_path_factory.mktemp("talking mic")
    mic = "sin(2*PI*440*t)*(0.2*between(t,1,1.5)+0.2*between(t,4,4.5)+0.02*between(t,4.5,5.2))"
    return make_obs_file(folder / "clip.mkv", seconds=6, mic=mic)


@pytest.fixture
def index_copy(tmp_path):
    """Index a private copy of a clip, so a test can change the file."""
    def prepare(clip):
        path = shutil.copy2(clip, tmp_path / "clip.mkv")
        return lambda transcriber, **settings: index_recording(
            probe_recording(path, "rec01"), DeadAir(**settings), transcriber, tmp_path / "workspace",
        )

    return prepare


@pytest.fixture
def index(silent_mic, index_copy):
    return index_copy(silent_mic)


@pytest.fixture
def index_talk(talking_mic, index_copy):
    return index_copy(talking_mic)


@pytest.fixture
def transcript(tmp_path):
    return tmp_path / "workspace" / "transcripts" / "clip.mkv.json"


def test_quiet_word_and_game_event_are_kept(index):
    found = index(FakeTranscriber(words=[word(1, 1.5)]))
    assert found.mic_silences == [pytest.approx((0, 1)), pytest.approx((1.5, 6))]
    assert found.game_events == [pytest.approx((3.85, 4.65), abs=0.021)]
    assert [part.text for part in found.segments] == ["hello"]
    kept = keep_ranges(found.mic_silences, found.game_events, found.recording.duration, 0.15)
    assert kept == [pytest.approx((0.85, 1.65)), pytest.approx((3.7, 4.8), abs=0.021)]


def test_quiet_word_without_length_is_kept(index):
    """Whisper gives some short words the same start and end time."""
    found = index(FakeTranscriber(words=[word(2, 2)]))
    kept = keep_ranges(found.mic_silences, [], found.recording.duration, 0.15)
    assert any(start < 2 < end for start, end in kept), f"the word at 2 s is cut, kept: {kept}"


def test_silences_between_words_can_be_too_short(index):
    found = index(FakeTranscriber(words=[word(0.35, 1), word(1.35, 5.65)]))
    assert found.mic_silences == []


def test_cache_is_reused_only_while_nothing_changed(index, tmp_path):
    first = FakeTranscriber(words=[word(1, 1.5, "first")])
    index(first)
    again = FakeTranscriber(words=[word(1, 1.5, "again")])
    assert index(again).segments[0].text == "first"
    assert (first.calls, again.calls) == (1, 0)

    for changed in (FakeTranscriber(model="large"), FakeTranscriber(model="large", language="nl")):
        index(changed)
        assert changed.calls == 1

    clip = tmp_path / "clip.mkv"
    os.utime(clip, ns=(0, clip.stat().st_mtime_ns + 1_000_000))
    touched = FakeTranscriber(model="large", language="nl")
    index(touched)
    assert touched.calls == 1


@pytest.mark.parametrize("damage", [
    lambda data: b"",
    lambda data: data[:len(data) // 2],
    lambda data: b"\xff\xfe" + data,
    lambda data: data.replace(b'"schema_version": 1', b'"schema_version": 2'),
], ids=["empty", "cut off", "wrong encoding", "newer version"])
def test_damaged_cache_is_rebuilt(index, tmp_path, damage):
    index(FakeTranscriber())
    cache = tmp_path / "workspace" / "transcripts" / "clip.mkv.json"
    intact = cache.read_bytes()
    assert damage(intact) != intact
    cache.write_bytes(damage(intact))
    fresh = FakeTranscriber()
    index(fresh)
    assert fresh.calls == 1
    assert cache.read_bytes() == intact


def test_failed_transcription_leaves_no_audio_behind(index, tmp_path):
    """Decoded audio is about 230 MB per hour of recording."""
    class OutOfMemory(FakeTranscriber):
        def words(self, samples, silences):
            raise RuntimeError("CUDA out of memory")

    with pytest.raises(RuntimeError, match="CUDA"):
        index(OutOfMemory())
    assert [path.name for path in (tmp_path / "workspace").rglob("*.pcm")] == []


@pytest.mark.parametrize(("spoken", "quiet", "expected"), [
    pytest.param((1, 3), [(1.5, 4)], (1, 1.5), id="pause after the word"),
    pytest.param((1, 3), [(0, 2.5)], (2.5, 3), id="pause before the word"),
    pytest.param((1, 3), [(1.2, 2)], (2, 3), id="longer part is second"),
    pytest.param((1, 3), [(1.5, 2.5)], (1, 1.5), id="equal parts"),
    pytest.param((1, 5), [(1.5, 2), (3, 3.5), (4, 4.5)], (2, 3), id="several pauses"),
    pytest.param((1, 3), [(1.5, 1.75), (2, 2.25)], (1, 3), id="only short dips"),
    pytest.param((1, 3), [(0, 1.25), (2.75, 4)], (1.25, 2.75), id="little of a long pause is inside"),
    pytest.param((1, 3), [(1, 1.1), (2.9, 3)], (1.1, 2.9), id="short quiet at both edges"),
    pytest.param((1, 3), [(0.9, 1.2), (2, 2.25)], (1.2, 3), id="quiet start and a short dip"),
    pytest.param((1, 3), [(0.9, 1.2), (1.6, 2)], (2, 3), id="quiet start and a pause"),
    pytest.param((1, 3), [(0, 1), (3, 4)], (1, 3), id="pauses touch the word"),
    pytest.param((1, 3), [(1, 1.5), (2.5, 3)], (1.5, 2.5), id="pauses start and end with the word"),
    pytest.param((1, 3), [(1, 3)], (1, 3), id="quiet as a whole"),
    pytest.param((1, 3), [(0.5, 2.96)], (1, 3), id="hardly any sound"),
    pytest.param((1, 3), [(0.5, 2.94)], (2.94, 3), id="just enough sound"),
    pytest.param((2, 2), [(1, 3)], (2, 2), id="no length"),
    pytest.param((1, 3), [], (1, 3), id="no quiet"),
])
def test_word_stretched_over_a_pause(spoken, quiet, expected):
    exact = _without_pauses([word(*spoken)], quiet)
    assert exact == [word(*expected)]
    assert _without_pauses(exact, quiet) == exact


def test_soft_first_consonant_stays(make_obs_file, index_copy, transcript, tmp_path):
    """Whisper starts the word 0.2 s too early. It really starts with 0.1 s at -50 dB."""
    mic = "sin(2*PI*440*t)*(0.2*between(t,1,1.5)+0.0045*between(t,0.9,1))"
    found = index_copy(make_obs_file(tmp_path / "soft.mkv", seconds=3, mic=mic))(FakeTranscriber(words=[word(0.7, 1.7)]))
    [spoken] = Transcript.load(transcript).best_words
    assert (spoken.start, spoken.end) == pytest.approx((0.9, 1.5), abs=0.03)
    assert draft_ranges(found, 0.1) == [pytest.approx((0.8, 1.6), abs=0.03)]


def test_overlapping_and_unsorted_words_are_shortened_on_their_own():
    words = [word(4, 6, "last"), word(1, 3, "first"), word(1.2, 3.1, "second")]
    assert _without_pauses(words, [(1.5, 2.9), (4.4, 7)]) == [word(4, 4.4, "last"), word(1, 1.5, "first"), word(1.2, 1.5, "second")]


@pytest.mark.parametrize("start", [2.0, 5.0, 60.6])
def test_pause_of_exactly_300_ms_counts_everywhere(start):
    """The loudness is measured every 10 ms, so real pauses often have exactly this length."""
    assert _without_pauses([word(start - 0.5, start + 0.3)], [(start, start + 0.3)]) == [word(round(start - 0.5, 3), start)]


def test_pause_inside_a_stretched_word_is_cut(index_talk, transcript):
    found = index_talk(FakeTranscriber(words=[word(1, 3.4, "well"), word(3.4, 5.2, "yes")]))
    exact = [(1, 1.5), (4, 5.2)]
    assert [(item.start, item.end) for item in Transcript.load(transcript).best_words] == [pytest.approx(pair, abs=0.03) for pair in exact]
    assert [part.text for part in found.segments] == ["well", "yes"]
    assert draft_ranges(found, 0.1) == [pytest.approx(pair, abs=0.03) for pair in [(0.9, 1.6), (3.9, 5.3)]]


def test_shorter_part_of_a_word_is_never_cut(index_talk):
    found = index_talk(FakeTranscriber(words=[word(1, 5.2)]))
    assert [(part.start, part.end) for part in found.segments] == [(4.0, 5.2)]
    assert draft_ranges(found, 0.1) == [pytest.approx(pair, abs=0.03) for pair in [(0.9, 1.6), (3.9, 5.3)]]


def test_second_ingest_changes_nothing(index_talk, transcript):
    talk = FakeTranscriber(words=[word(1, 3.4, "well"), word(3.4, 5.2, "yes")])
    first = index_talk(talk)
    saved = transcript.read_bytes(), transcript.stat().st_mtime_ns
    assert index_talk(talk) == first
    assert (transcript.read_bytes(), transcript.stat().st_mtime_ns) == saved
    assert talk.calls == 1


def test_older_transcript_is_corrected_without_listening_again(index_talk, transcript):
    talk = FakeTranscriber(words=[word(1, 3.4)])
    fresh = index_talk(talk)
    corrected = transcript.read_bytes()
    older = json.loads(corrected)
    del older["exact_words"]
    transcript.write_text(json.dumps(older), encoding="utf-8")
    assert index_talk(talk) == fresh
    assert transcript.read_bytes() == corrected
    assert talk.calls == 1


@pytest.mark.parametrize("spoken", [(3.4, 5.2), (4, 5.2)], ids=["shortened both times", "shortened by the other loudness only"])
def test_trying_another_loudness_does_not_damage_the_words(index_talk, transcript, spoken):
    """The README says to change dead_air and run cut again, so going back must give the first result."""
    talk = FakeTranscriber(words=[word(*spoken)])
    first, words = index_talk(talk), Transcript.load(transcript).best_words
    index_talk(talk, mic_silence_db=-15)
    [other] = Transcript.load(transcript).best_words
    assert (other.start, other.end) == pytest.approx((4, 4.5), abs=0.03)
    assert index_talk(talk) == first
    assert Transcript.load(transcript).best_words == words
    assert Transcript.load(transcript).words == talk.heard
    assert talk.calls == 1


@pytest.mark.parametrize(("murmur", "settings", "end"), [
    pytest.param("between(t,1.5,2.5)", {}, 2.5, id="soft end of a word"),
    pytest.param("1", {}, 3.4, id="noisy mic"),
    pytest.param("0", {}, 1.5, id="silence"),
    pytest.param("0", {"mic_silence_db": -90}, 1.6, id="lower limit below the quietest level"),
])
def test_sound_that_is_too_soft_for_the_mic_still_belongs_to_a_word(make_obs_file, index_copy, transcript, tmp_path, murmur, settings, end):
    """The murmur is at -50 dB, between the limit for silence (-42) and the one inside words (-60)."""
    mic = f"sin(2*PI*440*t)*(0.2*between(t,1,1.5)+0.0045*{murmur})"
    found = index_copy(make_obs_file(tmp_path / "murmur.mkv", seconds=5, mic=mic))(FakeTranscriber(words=[word(1, 3.4)]), **settings)
    [spoken] = Transcript.load(transcript).best_words
    assert (spoken.start, spoken.end) == pytest.approx((1, end), abs=0.03)
    assert draft_ranges(found, 0.1) == [pytest.approx((0.9, end + 0.1), abs=0.03)]


LOUD, SOFT, BREATH = -20, -45, -55  # louder than mic_silence_db, a little below it, and what counts as a breath


@pytest.fixture
def heard(silent_mic, index_copy, transcript, monkeypatch):
    """Word times after ingest of a 6 s recording. The mic is silent outside the sounds, given as (start, end, dB)."""
    index = index_copy(silent_mic)
    monkeypatch.setattr(ingest_index, "find_scene_changes", lambda _recording: [])
    monkeypatch.setattr(ingest_index, "decode_tracks", lambda *_: ("mic", "game"))

    def ingest(words, sounds, background=-100.0):
        levels = {"mic": np.full(600, float(background)), "game": np.full(600, -100.0)}
        for start, end, level in sounds:
            levels["mic"][round(start * 100):round(end * 100)] = level
        monkeypatch.setattr(ingest_index, "measure_levels", lambda samples, _duration: levels[samples])
        found = index(FakeTranscriber(words=words))
        return [(item.start, item.end) for item in Transcript.load(transcript).best_words], found

    return ingest


@pytest.mark.parametrize(("words", "sounds", "expected"), [
    pytest.param([(1.3, 1.8)], [(1, 1.8, LOUD)], [(1, 1.8)], id="recognized too late"),
    pytest.param([(1, 1.5)], [(1, 1.8, LOUD)], [(1, 1.8)], id="ends too early"),
    pytest.param([(2, 2.5)], [(1, 4, LOUD)], [(1.5, 3)], id="long laughter around a word"),
    pytest.param([(2, 2.5)], [(1, 1.8, LOUD), (2, 2.5, LOUD), (2.7, 3, LOUD)], [(2, 2.5)], id="sound after a pause is not part of it"),
    pytest.param([(1.4, 1.8)], [(1, 1.1, LOUD), (1.19, 1.8, LOUD)], [(1, 1.8)], id="closed lips inside a word"),
    pytest.param([(0.3, 0.8), (5.4, 5.8)], [(0, 0.8, LOUD), (0.2, 0.21, -30), (5.4, 6, LOUD), (5.9, 5.91, -30)], [(0, 0.8), (5.4, 6)], id="edges of the recording"),
    pytest.param([(1, 1.5), (2, 2.5)], [(1, 2.5, LOUD), (1.7, 1.71, -30)], [(1, 1.705), (1.705, 2.5)], id="divided where it is quietest"),
    pytest.param([(1, 1.5), (4.5, 5)], [(1, 5, LOUD), (3, 3.01, -30)], [(1, 2), (4, 5)], id="too much sound between two words"),
    pytest.param([(1, 1.5), (3, 3.5)], [(1, 1.8, LOUD), (2.7, 3.5, LOUD)], [(1, 1.8), (2.7, 3.5)], id="pause between two words"),
    pytest.param([(1, 1.5), (1.5, 2)], [(0.8, 2.2, LOUD)], [(0.8, 1.5), (1.5, 2.2)], id="words that touch"),
    pytest.param([(1, 1.6), (1.5, 2)], [(0.8, 2.2, LOUD)], [(0.8, 1.6), (1.5, 2.2)], id="overlapping words"),
    pytest.param([(1, 3), (1.5, 1.6), (3.4, 4)], [(0.8, 4.2, LOUD), (3.2, 3.21, -30)], [(0.8, 3.205), (1.5, 1.6), (3.205, 4.2)], id="word inside another"),
    pytest.param([(3, 3.5), (1, 1.5)], [(0.8, 1.5, LOUD), (2.8, 3.5, LOUD)], [(2.8, 3.5), (0.8, 1.5)], id="unsorted words"),
    pytest.param([(1.2, 1.2)], [(1, 1.4, LOUD)], [(1, 1.4)], id="no length"),
    pytest.param([(5.8, 6.4)], [(5.5, 6, LOUD)], [(5.5, 6.4)], id="ends after the recording"),
    pytest.param([(1, 1.8)], [(1, 1.08, BREATH), (1.08, 1.8, LOUD)], [(1, 1.8)], id="soft first consonant"),
    pytest.param([(1, 2.5)], [(1, 1.5, BREATH), (1.5, 2, LOUD), (2, 2.5, BREATH)], [(1.4, 2.1)], id="breaths on both sides"),
    pytest.param([(1, 2.5)], [(1, 1.5, SOFT), (1.5, 2, LOUD), (2, 2.5, SOFT)], [(1, 2.5)], id="soft speech on both sides"),
    pytest.param([(1, 1.8)], [(1, 1.8, BREATH)], [(1, 1.8)], id="quiet as a whole"),
    pytest.param([(1, 1.8)], [(1, 1.8, BREATH), (1.3, 1.34, LOUD)], [(1, 1.8)], id="quiet word and a click"),
    pytest.param([(1, 1.8)], [(1, 1.8, BREATH), (1.3, 1.36, SOFT)], [(1, 1.8)], id="quiet word with a slightly louder moment"),
    pytest.param([], [(1, 4, LOUD)], [], id="no words"),
])
def test_word_times_follow_the_sound(heard, words, sounds, expected):
    spoken = [word(*times) for times in words]
    times, found = heard(spoken, sounds)
    assert times == expected
    assert heard(spoken, sounds) == (times, found)  # nothing moves further when ingest runs again


def test_mic_that_is_never_quiet(heard):
    """Without any pause a word gets at most 0.5 s on each side, and nothing is cut."""
    times, found = heard([word(1, 1.5), word(4, 4.5)], [], background=-30)
    assert times == [(0.5, 1.505), (3.5, 5)]
    assert draft_ranges(found, 0.04) == [(0, 6)]


def test_sound_is_shared_with_a_filler_word(heard):
    """The filler takes what is before the quietest moment, so cutting it does not clip the next word."""
    times, found = heard([word(1, 1.4, "Um,"), word(2, 2.5, "Pickaxe.")], [(1, 2.5, LOUD), (1.7, 1.71, -30)])
    assert times == [(1, 1.705), (1.705, 2.5)]
    assert [(part.start, part.end, part.text) for part in found.segments] == [(1.7, 2.5, "Pickaxe.")]


def test_word_recognized_too_late_is_whole_when_the_sentence_before_it_is_cut(heard):
    """"Pickaxe." started 0.3 s after its sound, so its beginning went with the sentence before it."""
    words = [word(1, 2, "Okay."), word(2.8, 3.4, "Pickaxe.")]
    times, _ = heard(words, [(1, 2, LOUD), (2.5, 3.4, LOUD)])
    exact = [spoken.model_copy(update={"start": start, "end": end}) for spoken, (start, end) in zip(words, times)]
    before, after, _gap = make_blocks("rec01", 6, exact, 0.04)
    assert before.end == pytest.approx(2.46)
    assert after.words[0].start == 2.5
