"""Subtitles for single lines: how they are divided, where they land after the user's edit, and what the director may ask for."""

import random
from fractions import Fraction
from itertools import pairwise

import pytest
from talk import say
from test_director import Desk
from test_zooms import FIRST, LAST, SECOND, SPEECH, WHOLE, shown

from roughcut.intervals import overlap
from roughcut.plan.spans import plan_pins
from roughcut.plan.subtitles import place_subtitles
from roughcut.plan.zooms import Shown
from roughcut.schemas.edit_plan import Subtitle, SubtitleLine

LONG = "I really thought we had them there, but then the whole tower fell down"  # 70 characters


def write(*lines: list[tuple[float, float]], recording: str = "rec01") -> Subtitle:
    """The word times of each line. Its text is the number of the line."""
    start, end = lines[0][0][0], lines[-1][-1][1]
    return Subtitle(
        id=f"{recording}_seg_0001", lines=[SubtitleLine(text=str(number), words=words) for number, words in enumerate(lines)],
        recording=recording, start=start, end=end, at=start,
    )


def spoken(start: float, words: int = 4) -> list[tuple[float, float]]:
    """Words of 0.5 s without a pause."""
    return [(start + number / 2, start + number / 2 + 0.5) for number in range(words)]


def place(subtitles, pieces, length: int | None = None, rate: str = "60"):
    footage = shown(*pieces, rate=rate)
    return place_subtitles(subtitles, footage, Fraction(rate), length or max(piece[1] for piece in pieces))


@pytest.mark.parametrize(("pieces", "subtitles", "placed"), [
    pytest.param(WHOLE, [write(spoken(1))], [(0, 60, 180)], id="untouched"),
    pytest.param([(0, 300, 600), (300, 900, 0)], [write(spoken(1))], [(0, 360, 480)], id="moved behind later footage"),
    pytest.param([(0, 100, 0), (100, 600, 100)], [write(spoken(1))], [(0, 60, 180)], id="split"),
    pytest.param([(0, 600, 0), (600, 720, 60)], [write(spoken(1))], [(0, 60, 180)], id="replay behind it"),
    pytest.param([(0, 120, 60), (120, 720, 0)], [write(spoken(1))], [(0, 0, 120)], id="teaser of all of it"),
    pytest.param([(0, 60, 60), (60, 660, 0)], [write(spoken(1))], [(0, 120, 240)], id="teaser of the first half right before it"),
    pytest.param([(0, 60, 120), (60, 660, 0)], [write(spoken(1))], [(0, 120, 240)], id="teaser of the second half right before it"),
    pytest.param([(0, 60, 60), (260, 860, 0)], [write(spoken(1))], [(0, 320, 440)], id="teaser of the first half 4 s before it"),
    pytest.param([(0, 60, 60), (600, 1200, 0)], [write(spoken(1, 2), spoken(2, 2))], [(0, 660, 720), (1, 720, 780)], id="teaser of the first of two lines"),
    pytest.param([(0, 60, 60), (60, 180, 0), (180, 600, 120)], [write(spoken(1))], [(0, 120, 240)], id="teaser of the first half, then split"),
    pytest.param([(0, 60, 120), (60, 180, 0), (180, 600, 120)], [write(spoken(1))], [(0, 120, 240)], id="teaser of the second half, then split"),
    pytest.param([(0, 60, 120), (60, 180, 0), (180, 600, 120)], [write(spoken(1, 2), spoken(2, 2))], [(0, 120, 180), (1, 180, 240)], id="teaser of the second line, then split"),
    pytest.param([(0, 84, 0), (84, 600, 84)], [write(spoken(1))], [(0, 60, 180)], id="split inside the first word"),
    pytest.param([(0, 156, 0), (156, 600, 156)], [write(spoken(1))], [(0, 60, 180)], id="split inside the last word"),
    pytest.param([(0, 60, 60), (600, 660, 120)], [write(spoken(1, 2), spoken(2, 2))], [(0, 0, 60), (1, 600, 660)], id="two lines that are only apart"),
    pytest.param([(0, 120, 0), (240, 600, 120)], [write(spoken(1))], [(0, 60, 300)], id="2 s put between the words"),
    pytest.param([(0, 120, 0), (241, 601, 120)], [write(spoken(1))], [], id="more than 2 s put between the words"),
    pytest.param([(0, 600, 87)], [write(spoken(1))], [(0, 0, 93)], id="0.05 s of the first word left"),
    pytest.param([(0, 600, 88)], [write(spoken(1))], [], id="less of the first word left"),
    pytest.param([(0, 120, 0), (120, 600, 150)], [write(spoken(1))], [], id="a word in the middle cut"),
    pytest.param([(0, 114, 0), (114, 600, 126)], [write(spoken(1))], [(0, 60, 168)], id="a silence cut inside two words"),
    pytest.param([(0, 600, 0, "rec02"), (600, 1200, 0)], [write(spoken(1))], [(0, 660, 780)], id="same time in another recording"),
    pytest.param(WHOLE, [write([(1, 1.2)])], [(0, 60, 102)], id="one quick word stays 0.7 s"),
    pytest.param(WHOLE, [write([(1, 1.2)]), write([(1.4, 2.4)])], [(0, 60, 84), (1, 84, 144)], id="quick word before the next line"),
    pytest.param(WHOLE, [write([(1, 1.2)]), write([(1.29, 2.4)])], [(1, 77, 144)], id="no time to read the first"),
    pytest.param(WHOLE, [write(spoken(1)), write(spoken(3.25))], [(0, 60, 195), (1, 195, 315)], id="0.25 s apart"),
    pytest.param(WHOLE, [write(spoken(1)), write(spoken(3.3))], [(0, 60, 180), (1, 198, 318)], id="0.3 s apart"),
    pytest.param(WHOLE, [write(spoken(1)), write(spoken(2))], [(0, 60, 120), (1, 120, 240)], id="overlapping"),
    pytest.param([(0, 90, 0)], [write([(1, 1.2)])], [(0, 60, 90)], id="shorter at the end of the timeline"),
    pytest.param([(0, 73, 0)], [write([(1, 1.2)])], [], id="flash at the end of the timeline"),
    pytest.param(WHOLE, [write(spoken(1), spoken(3))], [(0, 60, 180), (1, 180, 300)], id="two lines"),
    pytest.param(WHOLE, [write([(1, 1), (1, 1.5)])], [(0, 60, 102)], id="word without a length"),
    pytest.param(WHOLE, [write([(1, 1)])], [(0, 60, 102)], id="only a word without a length"),
    pytest.param([(0, 72, 0), (72, 600, 120)], [write([(1, 1.2), (1.5, 1.5), (2, 2.5)])], [], id="word without a length cut"),
])
def test_where_subtitles_land(pieces, subtitles, placed):
    found, _, _ = place(subtitles, pieces)
    assert [(subtitles.index(line.subtitle) if len(subtitles) > 1 else int(line.text), line.start, line.end) for line in found] == placed


def test_one_of_two_lines_is_listed_as_partial():
    whole, half, gone = write(spoken(1, 2), spoken(2, 2)), write(spoken(4, 2), spoken(5, 2)), write(spoken(20))
    found, skipped, partial = place([whole, half, gone], [(0, 300, 0)])
    assert [line.subtitle for line in found] == [whole, whole, half]
    assert ([item for item, _ in skipped], [item for item, _ in partial]) == ([gone], [half])


@pytest.mark.parametrize(("speed", "place_at"), [(2, (30, 90)), (Fraction(1, 2), (120, 360))])
def test_footage_with_another_speed(speed, place_at):
    piece = shown((0, 1200, 0))[0]
    faster = type(piece)(piece.recording, piece.start, piece.end, piece.source_start, Fraction(speed), piece.source_rate, 0)
    found, _, _ = place_subtitles([write(spoken(1))], [faster], Fraction(60), 1200)
    assert [(line.start, line.end) for line in found] == [place_at]


@pytest.mark.parametrize("rate", ["60", "24", "30", "60000/1001"])
def test_random_edits_never_overlap_and_only_show_words_that_are_heard(rate):
    dice = random.Random(5)
    frames = Fraction(rate)
    for _ in range(200):
        pieces, position = [], 0
        for _ in range(dice.randint(1, 8)):
            length = dice.randint(5, 300)
            pieces.append((position, position + length, dice.randint(0, 1200)))
            position += length + dice.choice([0, 0, 40])
        wanted = [write(spoken(start, dice.randint(1, 3)), spoken(start + 2, dice.randint(1, 3))) for start in dice.sample(range(20), 4)]
        end = pieces[-1][1]
        found, skipped, partial = place(wanted, pieces, rate=rate)
        assert all(before.end <= after.start for before, after in pairwise(found))
        assert all(0 <= line.start < line.end <= end and line.end - line.start >= 0.3 * frames - 1 for line in found)
        assert {line.subtitle.key for line in found}.isdisjoint(item.key for item, _ in skipped)
        assert len({line.subtitle.key for line in found}) + len(skipped) == len(wanted) and len(partial) <= len(wanted)
        kept = [piece.source for piece in shown(*pieces, rate=rate)]
        for line in found:
            words = line.subtitle.lines[int(line.text)].words
            assert all(max(overlap([source], *word) for source in kept) > 0 for word in words)


def test_random_teasers_never_take_the_subtitle():
    """A teaser without some of the words, then the sentence with its pauses cut, faster or slower, then a replay."""
    dice = random.Random(3)
    words = [(1 + number * 0.8, 1.5 + number * 0.8) for number in range(6)]  # with pauses of 0.3 s
    for _ in range(500):
        half = dice.randint(1, 5)
        first = dice.randint(0, 5)
        last = dice.randint(first, 5 if first else 4)
        speed = dice.choice([Fraction(1), Fraction(2), Fraction(1, 2)])
        ranges = [(round(words[first][0] * 60), round(words[last][1] * 60), Fraction(1))]
        cuts = [0, *sorted(dice.sample(range(1, 6), dice.randint(0, 5))), 6]
        ranges += [(round(words[left][0] * 60) - 6, round(words[right - 1][1] * 60) + 6, speed) for left, right in pairwise(cuts)]
        ranges.append((60, 340, Fraction(1)))
        footage, position = [], Fraction(0)
        for number, (start, end, step) in enumerate(ranges):
            length = (end - start) / step
            footage.append(Shown("rec01", position, position + length, Fraction(start), step, Fraction(60), number))
            position += length
        sentence = footage[1:-1]
        starts = [next(piece.frame(words[number][0]) for piece in sentence if piece.source[0] <= words[number][0] < piece.source[1]) for number in (0, half)]
        found, skipped, partial = place_subtitles([write(words[:half], words[half:])], footage, Fraction(60), int(position))
        assert ([(line.text, line.start) for line in found], skipped, partial) == ([("0", round(starts[0])), ("1", round(starts[1]))], [], [])


@pytest.fixture(autouse=True)
def unchanged_recordings(monkeypatch, new_recording):
    """The recordings of a desk have no files behind them."""
    lengths = {"rec01": 6000, "rec02": 600}
    monkeypatch.setattr("roughcut.video.probe_recording", lambda path, name: new_recording(int(name[3:]), frames=lengths[name], path=str(path)).model_copy(update={"modified_ns": None}))


@pytest.fixture
def desk(tmp_path, new_recording):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((SPEECH, 100), (say("Hi there my friend.", 1), 10))
    desk.ask("get_chunk_index")
    return desk


def lines_of(tmp_path, new_recording, said: str, **more) -> tuple[str, list[tuple[str, int]]]:
    """The answer, and the text and number of words of each line."""
    desk = Desk(tmp_path, new_recording)
    desk.ingest((say(said, 1), 100))
    desk.ask("get_chunk_index")
    answer = desk.patch(1, subtitles=[{"id": FIRST, **more}])
    return answer, [(line.text, len(line.words)) for item in desk.plan(2).subtitles for line in item.lines] if answer.startswith("saved") else []


@pytest.mark.parametrize(("said", "more", "lines"), [
    pytest.param("Then it EXPLODES.", {}, [("then it explodes", 3)], id="lowercase without a full stop"),
    pytest.param("Wait, what?!", {}, [("wait, what?!", 2)], id="question"),
    pytest.param("And then...", {}, [("and then...", 2)], id="dots stay"),
    pytest.param("And then\u2026", {}, [("and then\u2026", 2)], id="dots as one character stay"),
    pytest.param("Then it explodes, right there.", {"text": "Then it explodes"}, [("then it explodes", 3)], id="words with a comma behind"),
    pytest.param(f"{'a' * 15} {'b' * 16}.", {}, [(f"{'a' * 15} {'b' * 16}", 2)], id="93.5% of the width without the full stop"),
    pytest.param(f"{'a' * 15} {'b' * 17}", {}, [("a" * 15, 1), ("b" * 17, 1)], id="96.5% of the width"),
    pytest.param("How much money do we have right now?", {}, [("how much money do", 4), ("we have right now?", 4)], id="wide letters"),
    pytest.param("I'll fill it till it's full, little silly", {}, [("i'll fill it till it's full, little silly", 8)], id="narrow letters"),
    pytest.param(LONG, {}, [("i really thought we had them there", 7), ("but then the whole tower fell down", 7)], id="divided at the comma"),
    pytest.param("Then it explode.", {"show": "then it explodes"}, [("then it explodes", 3)], id="corrected"),
    pytest.param("Boom.", {"show": "\U0001f4a5 b\u00f6\u00f6m \u05e9\u05dc\u05d5\u05dd"}, [("\U0001f4a5 b\u00f6\u00f6m \u05e9\u05dc\u05d5\u05dd", 1)], id="emoji and other alphabets"),
    pytest.param("One two three four.", {"show": "a b\n\t c"}, [("a b c", 4)], id="line break and tab"),
    pytest.param("One two three four.", {"show": f"{'a' * 30} {'b' * 30}"}, [("a" * 30, 2), ("b" * 30, 2)], id="time divided in proportion"),
])
def test_text_is_divided_into_lines(tmp_path, new_recording, said, more, lines):
    assert lines_of(tmp_path, new_recording, said, **more)[1] == lines


@pytest.mark.parametrize(("said", "more", "message"), [
    ("word " * 17, {}, "do not fit on two lines"),
    ("Boom.", {"show": "a" * 41}, "do not fit on two lines"),
    ("Boom.", {"show": f"{'a' * 30} {'b' * 30}"}, "much longer than what is said"),
    ("Boom.", {"show": "a" * 82}, "show"),
    ("Boom.", {"show": ""}, "show"),
    ("Boom.", {"show": "  \n"}, "show is empty"),
    ("Boom.", {"text": "never said"}, "not in the sentence"),
    ("Boom.", {"text": ""}, "text is empty"),
    ("Boom boom.", {"text": "boom"}, "more than once"),
    ("Boom.", {"id": "rec01_seg_0099"}, "rec01_seg_0099"),
    ("Boom.", {"note": "a" * 201}, "note"),
    ("Boom.", {"size": "large"}, "size"),
])
def test_wrong_subtitle_is_named(tmp_path, new_recording, said, more, message):
    answer, lines = lines_of(tmp_path, new_recording, said, **more)
    assert message in answer
    assert lines == []


def test_director_places_subtitles_with_their_markers(desk):
    answer = desk.patch(1, subtitles=[{"id": SECOND, "note": "punchline"}, {"id": FIRST, "text": "go left", "show": "go right"}, "boom", {"id": "rec01_gap_0001"}])
    assert answer.startswith("saved version 2") and "subtitles[2]" in answer and "a gap has no words" in answer
    saved = desk.plan(2).subtitles
    assert [(item.key, item.start, item.end, item.lines[0].text, item.lines[0].words) for item in saved] == [
        (f"subtitle:{FIRST}@1.800", 1.8, 2.5, "go right", [(1.8, 2.1), (2.2, 2.5)]),
        (f"subtitle:{SECOND}@12.000", 12.0, 13.1, "then it explodes", [(12.0, 12.3), (12.4, 12.7), (12.8, 13.1)]),
    ]
    assert [(pin.id, pin.note) for pin in plan_pins(desk.plan(2)) if pin.kind == "subtitle"] == [
        (saved[0].key, "go right"), (saved[1].key, "then it explodes (punchline)"),
    ]
    assert "2 subtitles" in desk.ask("get_chunk_index") and "2 subtitles" in desk.ask("validate_plan")
    assert "{subtitle go right}" in desk.ask("get_chunk", chapter_id="ch01")


def test_same_moment_replaces_and_removing_removes(desk):
    desk.patch(1, subtitles=[{"id": SECOND}, {"id": LAST}])
    desk.patch(2, subtitles=[{"id": SECOND, "show": "boom"}])
    assert [item.lines[0].text for item in desk.plan(3).subtitles] == ["boom", "game over"]
    desk.patch(3, remove_subtitles=[SECOND])
    assert [item.id for item in desk.plan(4).subtitles] == [LAST]
    assert "has no subtitle to remove" in desk.patch(4, remove_subtitles=[SECOND])


def test_cut_words_are_reported(desk):
    """Some of the words are a warning. When all are cut, the plan is not valid."""
    desk.patch(1, subtitles=[{"id": SECOND}])
    answer = desk.patch(2, {"id": SECOND, "action": "trim", "reason": "repeated", "text": "Then it"})
    assert f"{SECOND}: a part of the words of its subtitle is cut" in answer
    assert "a part of the words" in desk.ask("validate_plan")
    answer = desk.patch(3, {"id": SECOND, "action": "cut", "reason": "off_topic"})
    assert f"{SECOND}: has a subtitle, but its words are cut" in answer


def test_every_overlapping_subtitle_is_reported(desk):
    """The long one also covers the third, although the second lies between them."""
    answer = desk.patch(1, subtitles=[{"id": FIRST}, {"id": FIRST, "text": "we"}, {"id": FIRST, "text": "left"}])
    assert answer.count("its subtitle starts before") == 2


def test_overlaps_count_per_recording(desk):
    answer = desk.patch(1, subtitles=[
        {"id": FIRST}, {"id": FIRST, "text": "left"}, {"id": "rec02_seg_0001"}, {"id": "rec02_seg_0001", "text": "there my"}, {"id": SECOND},
    ])
    assert [line.partition(":")[0] for line in answer.splitlines() if "its subtitle starts before" in line] == [FIRST, "rec02_seg_0001"]


def test_word_without_a_length(tmp_path, new_recording):
    """The recognizer gives some words no length. This one is not cut."""
    desk = Desk(tmp_path, new_recording)
    words = say("Oh no it broke.", 1)
    words[1] = words[1].model_copy(update={"end": words[1].start})
    desk.ingest((words, 100))
    desk.ask("get_chunk_index")
    answer = desk.patch(1, subtitles=[{"id": FIRST, "text": "no"}])
    assert "cut" not in answer.partition("subtitle")[2] and "fix only" not in answer
    assert desk.ask("validate_plan").startswith("version 2 is valid")
