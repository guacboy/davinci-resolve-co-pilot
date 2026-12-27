"""Where planned sound effects land in the source and on the timeline."""

from pathlib import Path

import pytest
from talk import say

from roughcut.intervals import subtract
from roughcut.plan.blocks import make_blocks
from roughcut.plan.layout import Layout
from roughcut.plan.patch import Footage, apply_edits, read_edits
from roughcut.plan.sounds import place_sfx, place_sounds, read_sfx
from roughcut.plan.spans import Span, marker_span, plan_spans
from roughcut.plan.validate import validate_plan
from roughcut.schemas.edit_plan import EditPlan, Keep, Sfx

LIBRARY = {"boom.wav": [(0.0, 1.0)], "voices/wow.mp3": [(0.0, 2.5)]}
DURATION = 20.0
PADDING = 0.1


def footage_of(words, kept) -> Footage:
    blocks = {block.id: block for block in make_blocks("rec01", DURATION, words, PADDING)}
    return Footage(blocks=blocks, chapters={}, dead_air={"rec01": subtract([(0.0, DURATION)], kept)}, padding=PADDING)


@pytest.fixture
def footage():
    """Sentence 1 lasts from 1 to 2.1 s, sentence 2 from 10 to 11.5 s."""
    return footage_of([*say("We go left.", 1), *say("no wait no stop.", 10)], [(0.9, 2.2), (9.9, 11.6)])


def request(name: str = "seg_0001", **more) -> dict:
    return {"id": f"rec01_{name}", "file": "boom.wav", "reason": "joke"} | more


@pytest.mark.parametrize(("entry", "at"), [
    (request(), 0.9),
    (request(after="We go"), 1.7),
    (request(after="we GO,", seconds=0.2), 1.9),
    (request(after="left"), 2.1),
    (request(seconds=0.5), 1.4),
    (request("gap_0001", seconds=3), 5.2),
])
def test_moment_of_a_sound(footage, entry, at):
    found, problems = read_sfx([entry], footage, LIBRARY)
    assert problems == []
    everything = Layout([Keep(recording="rec01", start=0, end=DURATION, reason="x")])
    assert place_sfx(found[0], everything, footage).at == pytest.approx(at)


@pytest.mark.parametrize(("entry", "problem"), [
    (request(file="Boom.WAV"), "sfx file not found: Boom.WAV"),
    (request(file="boom"), "similar names: boom.wav"),
    (request(file="x" * 500), "sfx file not found: " + "x" * 80),
    (request(file=""), "file"),
    (request("seg_0002", after="no"), "more than once"),
    (request(after="right"), "not in the sentence"),
    (request(after="..."), "text is empty"),
    (request("gap_0001", after="We"), "has no words, use seconds"),
    (request(seconds=9), "goes past the end of the block, which is"),
    (request(seconds=-1), "seconds"),
    (request("seg_0009"), "does not exist"),
    (request(reason="Very Funny"), "reason"),
    (request(volume=3), "volume"),
    ("boom.wav", "sfx[0]"),
    (None, "sfx[0]"),
])
def test_wrong_request_is_named(footage, entry, problem):
    found, problems = read_sfx([entry], footage, LIBRARY)
    assert found == []
    assert problem in problems[0]


@pytest.mark.parametrize("pause", [0, 0.01, 0.02, 0.04, 0.3])
@pytest.mark.parametrize("offset", [0, 0.003, 0.007, 0.011, 0.014])
def test_sound_after_the_last_word_before_a_cut(new_recording, pause, offset):
    """The word is kept, so there is always a frame for the sound, also when the next word follows at once."""
    words = [*say("We go", 1 + offset, length=0.4), *say("left now.", 1.8 + offset + pause, length=0.4)]
    footage = footage_of(words, [(0.9, 3)])
    edits, _ = read_edits([{"id": "rec01_seg_0001", "action": "trim", "reason": "x", "text": "We go"}], footage)
    keep = apply_edits([Keep(recording="rec01", start=0.9, end=3, reason="x")], list(edits.values()), footage)
    found, _ = read_sfx([request(after="go")], footage, LIBRARY)
    recording = new_recording(frames=1200)
    plan = EditPlan(
        video_id="v", planner={"name": "t"}, recordings=[recording], keep=keep, sfx=[place_sfx(found[0], Layout(keep), footage)],
    )
    assert validate_plan(plan, [recording], LIBRARY) == []


def test_sound_on_words_that_are_cut(new_recording, footage):
    found, _ = read_sfx([request(after="left")], footage, LIBRARY)
    keep = [Keep(recording="rec01", start=0.9, end=1.8, reason="x")]
    recording = new_recording(frames=1200)
    plan = EditPlan(video_id="v", planner={"name": "t"}, recordings=[recording], keep=keep, sfx=[place_sfx(found[0], Layout(keep), footage)])
    assert validate_plan(plan, [recording], LIBRARY) == ["rec01_seg_0001: the moment for boom.wav is cut"]


def sounds_at(new_recording, moments, length: float = 1.0, rate: str = "60", frames: int = 600):
    spans = [Span(new_recording(frames=1200, rate=rate), 0, frames)]
    sfx = [Sfx(id="rec01_seg_0001", file="a.wav", reason="joke", recording="rec01", at=at) for at in moments]
    assert all(marker_span(sound, spans) for sound in sfx)
    return [(sound.track, sound.frame, sound.length, sound.is_shortened) for sound in place_sounds(sfx, spans, {"a.wav": [(0.0, length)]}, Path("lib"))]


@pytest.mark.parametrize(("moments", "placed"), [
    pytest.param([0, 5], [(0, 0, 60, False), (0, 300, 60, False)], id="far apart"),
    pytest.param([0, 0.5, 0.75], [(0, 0, 60, False), (1, 30, 60, False), (2, 45, 60, False)], id="three at once"),
    pytest.param([2, 0, 0], [(0, 0, 60, False), (1, 0, 60, False), (0, 120, 60, False)], id="same frame, wrong order"),
    pytest.param([0, 0.5, 1.2], [(0, 0, 60, False), (1, 30, 60, False), (0, 72, 60, False)], id="first track is free again"),
    pytest.param([9.5], [(0, 570, 30, True)], id="goes past the end"),
    pytest.param([9], [(0, 540, 60, False)], id="ends with the picture"),
    pytest.param([599 / 60], [(0, 599, 1, True)], id="last frame"),
])
def test_tracks_and_lengths(new_recording, moments, placed):
    assert sounds_at(new_recording, moments) == placed


def test_very_short_sound_and_a_fractional_rate(new_recording):
    assert sounds_at(new_recording, [0], 0.001) == [(0, 0, 1, False)]
    assert sounds_at(new_recording, [1.001], 1.0, "60000/1001") == [(0, 60, 60, False)]


def test_moment_after_an_earlier_cut(new_recording):
    recording = new_recording(frames=1200)
    keep = [Keep(recording="rec01", start=1, end=2, reason="x"), Keep(recording="rec01", start=10, end=12, reason="x")]
    plan = EditPlan(video_id="v", planner={"name": "t"}, keep=keep, sfx=[Sfx(id="rec01_seg_0002", file="a.wav", reason="joke", recording="rec01", at=10.5)])
    assert place_sounds(plan.sfx, plan_spans(plan, [recording]), {"a.wav": [(0.0, 1.0)]}, Path("lib"))[0].frame == 90


TWO = {"two.wav": [(0.98, 1.55), (2.48, 2.85)]}


def two(at: float, part: int = 1) -> Sfx:
    return Sfx(id="rec01_seg_0001", file="two.wav", part=part, reason="joke", recording="rec01", at=at)


def test_parts_of_one_file(new_recording):
    spans = [Span(new_recording(frames=1200), 0, 600)]
    placed = place_sounds([two(2), two(2, 2), two(9.9, 2)], spans, TWO, Path("lib"))
    assert [(sound.track, sound.frame, sound.offset, sound.length, sound.is_shortened) for sound in placed] == [
        (0, 120, 58, 35, False), (1, 120, 148, 23, False), (0, 594, 148, 6, True),
    ]


def test_file_replaced_by_one_with_fewer_sounds(new_recording):
    [placed] = place_sounds([two(2, 2)], [Span(new_recording(frames=1200), 0, 600)], {"two.wav": [(0.5, 1.0)]}, Path("lib"))
    assert (placed.offset, placed.length) == (30, 30)


@pytest.mark.parametrize(("part", "problem"), [(2, None), (3, "part: two.wav holds only 2"), (0, "part"), (1.5, "part")])
def test_part_that_does_not_exist(footage, part, problem):
    found, problems = read_sfx([request(file="two.wav", part=part)], footage, TWO)
    assert (len(found), len(problems)) == ((1, 0) if problem is None else (0, 1))
    assert problem is None or problem in problems[0]
