"""Intro and voiceover scripts: their moment, their room and the page to read from."""

import pytest
from talk import say
from test_sounds import footage_of

from roughcut.plan.layout import Layout
from roughcut.plan.scripts import make_intro, place_voiceovers, read_voiceovers, script_paragraphs, words_per_second
from roughcut.plan.spans import plan_pins, plan_spans
from roughcut.plan.validate import validate_plan
from roughcut.schemas.edit_plan import EditPlan, Keep


@pytest.fixture
def footage():
    """Sentence 1 lasts from 1 to 2.1 s, sentence 2 from 10 to 10.7 s, and the recording to 20 s."""
    return footage_of([*say("We go left.", 1), *say("Game over.", 10)], [(0.9, 2.2), (9.9, 10.8)])


def request(name: str, place: str = "over", text: str = "one two three", **more) -> dict:
    return {"id": f"rec01_{name}", "place": place, "purpose": "context", "text": text} | more


def ranges(*kept) -> list[Keep]:
    return [Keep(recording="rec01", start=start, end=end, reason="x") for start, end in kept]


def placed(entries, keep, footage):
    wanted, problems = read_voiceovers(entries, footage)
    assert problems == []
    return place_voiceovers(wanted, Layout(keep), footage)


@pytest.mark.parametrize(("entry", "kept", "at", "room"), [
    pytest.param(request("gap_0001"), [(0.9, 10.8)], 2.2, 7.8, id="over a gap"),
    pytest.param(request("gap_0001"), [(0.9, 2.2), (5, 10.8)], 5, 5, id="over the kept part of a gap"),
    pytest.param(request("seg_0001", "after"), [(0.9, 10.8)], 2.1, 7.9, id="after a sentence"),
    pytest.param(request("gap_0002"), [(0.9, 2.2), (9.9, 14)], 10.8, 3.2, id="until the video ends"),
    pytest.param(request("gap_0001"), [(0.9, 7), (11, 14)], 2.2, 7.8, id="next words are cut"),
    pytest.param(request("seg_0001", to="rec01_gap_0002"), [(0.9, 14)], 0.9, 13.1, id="over a whole part"),
])
def test_moment_and_room(footage, entry, kept, at, room):
    item = placed([entry], ranges(*kept), footage)[0]
    assert (item.at, item.room) == (pytest.approx(at), pytest.approx(room))


def test_next_voiceover_ends_the_room(footage):
    entries = [request("gap_0002"), request("gap_0001")]
    items = placed(entries, ranges((0.9, 14)), footage)
    assert [(item.id, item.room) for item in items] == [("rec01_gap_0001", pytest.approx(7.8)), ("rec01_gap_0002", pytest.approx(3.2))]
    close = placed([request("seg_0001", "after"), request("gap_0001")], ranges((0.9, 14)), footage)
    assert [item.room for item in close] == [pytest.approx(0.1), pytest.approx(7.8)]


@pytest.mark.parametrize("is_first", [True, False])
def test_voiceover_that_is_cut_takes_no_room_from_others(new_recording, footage, is_first):
    """Only the one that is cut has a problem, and the director is told to fix only what is named."""
    entries = [request("seg_0001"), request("gap_0001")]
    keep = ranges((0.9, 2.2), (9.9, 10.8))
    items = placed(entries if is_first else entries[::-1], keep, footage)
    recording = new_recording(frames=1200)
    plan = EditPlan(video_id="v", planner={"name": "t"}, recordings=[recording], keep=keep, voiceovers=items)
    assert validate_plan(plan, [recording]) == ["rec01_gap_0001: has a voiceover, but is cut"]


def test_several_voiceovers_that_are_cut(footage):
    items = placed([request("gap_0001"), request("gap_0002"), request("seg_0001")], ranges((0.9, 2.2)), footage)
    assert [(item.id, item.room) for item in items] == [
        ("rec01_seg_0001", pytest.approx(1.3)), ("rec01_gap_0001", 0), ("rec01_gap_0002", 0),
    ]


@pytest.mark.parametrize(("words", "fits"), [(5, True), (6, False)])
def test_text_that_is_too_long_for_its_room(new_recording, footage, words, fits):
    """2.5 words in a second, and half a second more than there is."""
    keep = ranges((0.9, 2.2), (9.9, 12.4))
    items = placed([request("gap_0002", text="word " * words)], keep, footage)
    recording = new_recording(frames=1200)
    plan = EditPlan(video_id="v", planner={"name": "t"}, recordings=[recording], keep=keep, voiceovers=items)
    problems = validate_plan(plan, [recording])
    assert problems == [] if fits else "takes about 2.4 s, but only 1.6 s are free" in problems[0]


@pytest.mark.parametrize(("entry", "problem"), [
    (request("gap_0001", text=" ... "), "text is empty"),
    (request("gap_0001", text=""), "text is empty"),
    (request("gap_0001", text="x" * 501), "text"),
    (request("gap_0001", "under"), "place"),
    (request("gap_0001", purpose="fun"), "purpose"),
    (request("gap_0001", "after", to="rec01_seg_0002"), "to only works with over"),
    (request("seg_0002", to="rec01_seg_0001"), "to does not come after id"),
    (request("gap_0001", to="rec02_seg_0001"), "does not exist"),
    (7, "voiceovers[0]"),
])
def test_wrong_voiceover_is_named(footage, entry, problem):
    wanted, problems = read_voiceovers([entry], footage)
    assert wanted == []
    assert problem in problems[0]


@pytest.mark.parametrize(("entry", "problem"), [
    ({"text": "?!"}, "text is empty"), ({"text": "x" * 801}, "text"), ({"cold_open": []}, "text"), ("Hello there", "intro"),
    ({"text": "Hi", "cold_open": ["rec01_seg_0009"]}, "rec01_seg_0009 does not exist"),
    ({"text": "Hi", "cold_open": ["rec01_seg_0001"] * 11}, "cold_open"),
])
def test_wrong_intro_is_named(footage, entry, problem):
    intro, problems = make_intro(entry, footage)
    assert intro is None
    assert problem in problems[0]


def test_speaking_speed_comes_from_the_transcript():
    assert words_per_second(footage_of(say("word " * 49, 0), [])) == 2.5
    assert words_per_second(footage_of(say("word " * 40, 0, 0.2, 0.25), [])) == 2.5
    assert words_per_second(footage_of(say("word " * 50, 0, 0.25, 0.25), [])) == pytest.approx(4)
    assert words_per_second(footage_of(say("word " * 50, 0, 0.05, 0.05), [])) == 5


def test_page_and_markers_name_the_same_moments(new_recording, footage):
    keep = ranges((0.9, 2.2), (5, 10.8))
    recording = new_recording(frames=1200)
    intro, _ = make_intro({"text": "Caf\u00e9 \U0001f3ae?", "cold_open": ["rec01_seg_0002"]}, footage)
    plan = EditPlan(
        video_id="v", planner={"name": "t"}, recordings=[recording], keep=keep, intro=intro,
        voiceovers=placed([request("gap_0001", text="We skip this.")], keep, footage),
    )
    page = script_paragraphs(plan, "edit_plan_v002.json", plan_spans(plan, [recording]))
    assert ("Script", "Caf\u00e9 \U0001f3ae?") in page and any("rec01_seg_0002" in text for _, text in page)
    assert page[-3:] == [
        ("Heading1", "2. Voiceover at 01:00:01:18 (about 1 s)"), ("Script", "We skip this."), ("Quiet", "Context. Plays over rec01_gap_0001, with 5.0 s of room."),
    ]
    assert [(pin.kind, pin.at) for pin in plan_pins(plan)] == [("intro", 0.9), ("voiceover", 5)]
    assert plan_pins(plan)[1].note == "Say part 2 of the script, about 1 s: We skip this."
