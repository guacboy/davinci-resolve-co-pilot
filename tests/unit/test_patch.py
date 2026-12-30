"""Blocks of a recording, and the kept ranges that edits of them give."""

from itertools import permutations

import pytest
from talk import say

from roughcut.ingest.chapters import make_chapters
from roughcut.ingest.segments import make_segments
from roughcut.intervals import subtract
from roughcut.plan.blocks import in_chapter, make_blocks, segments_version
from roughcut.plan.patch import Footage, apply_edits, place_marker, read_edits, read_markers
from roughcut.schemas.chunk_index import RecordingIndex, Word
from roughcut.schemas.edit_plan import Keep

PADDING = 0.1
# Sentence 1 lasts from 1 to 2.1 s, 2 from 2.6 to 4.1 s and 3 from 10 to 10.7 s.
WORDS = [*say("We go left.", 1), *say("I don't, no, don't.", 2.6), *say("Game over!", 10)]
DURATION = 20.0
DRAFT = [(0.9, 4.2), (9.9, 10.8)]


def blocks_of(words, duration=DURATION):
    return {block.id.removeprefix("rec01_"): block for block in make_blocks("rec01", duration, words, PADDING)}


@pytest.fixture
def footage(new_recording):
    blocks = blocks_of(WORDS)
    item = RecordingIndex(
        recording=new_recording(frames=1200), mic_silences=[], voice_peaks=[], game_events=[], segments=make_segments(WORDS, "rec01"),
    )
    return Footage(
        blocks={block.id: block for block in blocks.values()},
        chapters={chapter.id: chapter for chapter in make_chapters([item], {"rec01": list(blocks.values())})},
        dead_air={"rec01": subtract([(0.0, DURATION)], DRAFT)}, padding=PADDING,
    )


def edit(name: str, action: str, **more) -> dict:
    return {"id": name if name.startswith("ch") else f"rec01_{name}", "action": action, "reason": "test"} | more


def kept(entries: list[dict], footage: Footage) -> list[tuple[float, float]]:
    edits, problems = read_edits(entries, footage)
    assert problems == []
    draft = [Keep(recording="rec01", start=start, end=end, reason="not_dead_air") for start, end in DRAFT]
    return [(keep.start, keep.end) for keep in apply_edits(draft, [item for item in edits.values() if item], footage)]


def test_blocks_of_a_recording():
    """A pause under 2 s belongs to the sentences around it. Padding stays with the sentence it protects."""
    ranges = {name: (round(block.start, 3), round(block.end, 3), round(block.anchor, 3)) for name, block in blocks_of(WORDS).items()}
    assert ranges == {
        "seg_0001": (0, 2.5, 0.9), "seg_0002": (2.2, 4.2, 2.5), "gap_0002": (4.2, 9.9, 4.2),
        "seg_0003": (9.9, 10.8, 9.9), "gap_0003": (10.8, 20, 10.8),
    }


def test_long_gaps_are_divided():
    names = [name for name in blocks_of([*say("Hi.", 0), *say("Bye.", 61)], 61.3)]
    assert names == ["seg_0001", "gap_0001_1", "gap_0001_2", "gap_0001_3", "seg_0002"]


@pytest.mark.parametrize(("words", "duration"), [
    ([], 1.5),
    ([], 700.0),
    ([word for minute in range(40) for word in say("Same line again.", minute * 60 + 5)], 2400.0),
    (say("no stops " * 2000, 0), 1600.0),
    ([Word(start=1, end=3, text="One."), Word(start=1.5, end=2, text="Two."), Word(start=3, end=3, text="Three."), Word(start=5, end=5, text="Four.")], 6.0),
], ids=["shorter than a gap", "no speech", "a line per minute", "no pauses", "odd times"])
def test_every_block_is_in_exactly_one_chapter(new_recording, words, duration):
    item = RecordingIndex(
        recording=new_recording(frames=round(duration * 60)), mic_silences=[], voice_peaks=[], game_events=[],
        segments=make_segments(words, "rec01"),
    )
    blocks = make_blocks("rec01", duration, words, PADDING)
    chapters = make_chapters([item], {"rec01": blocks})
    assert [sum(in_chapter(block, chapter) for chapter in chapters) for block in blocks] == [1] * len(blocks)
    assert [chapters[0].start, *(chapter.end for chapter in chapters)] == [*(chapter.start for chapter in chapters), duration]
    assert [block.id for block in blocks if block.words] == [segment.id for segment in item.segments]


@pytest.mark.parametrize(("entries", "expected"), [
    ([], DRAFT),
    ([edit("seg_0001", "cut")], [(2.5, 4.2), (9.9, 10.8)]),
    ([edit("seg_0002", "cut")], [(0.9, 2.2), (9.9, 10.8)]),
    ([edit("seg_0001", "cut", to="rec01_seg_0002")], [(9.9, 10.8)]),
    ([edit("ch01", "cut")], []),
    ([edit("ch01", "cut"), edit("seg_0003", "keep")], [(9.9, 10.8)]),
    ([edit("ch01", "keep")], DRAFT),
    ([edit("gap_0002", "keep")], [(0.9, 10.8)]),
    ([edit("gap_0002", "trim", start=1, end=0.7)], [(0.9, 4.2), (5.2, 9.2), (9.9, 10.8)]),
    ([edit("seg_0002", "trim", text="i DONT no")], [(0.9, 3.75), (9.9, 10.8)]),
    ([edit("seg_0002", "trim", start=1)], [(0.9, 2.2), (3.75, 4.2), (9.9, 10.8)]),
    ([edit("seg_0003", "trim", text="over")], [(0.9, 4.2), (10.35, 10.8)]),
    ([edit("seg_0001", "cut"), edit("seg_0001", "draft")], DRAFT),
], ids=[
    "nothing", "first", "second", "range", "chapter", "exception in a chapter", "keep a chapter", "keep a gap", "trim a gap", "trim the end",
    "trim by seconds", "trim the first word", "undone",
])
def test_kept_ranges(footage, entries, expected):
    assert kept(entries, footage) == [pytest.approx(part, abs=0.001) for part in expected]


def test_order_of_the_edits_makes_no_difference(footage):
    entries = [edit("seg_0001", "cut"), edit("gap_0002", "keep"), edit("seg_0002", "trim", text="no")]
    assert len({tuple(kept(list(order), footage)) for order in permutations(entries)}) == 1


@pytest.mark.parametrize(("entry", "problem"), [
    (None, "edits[0]: entry"),
    ({}, "edits[0]: id: Field required"),
    ({"id": ["a"], "action": "cut"}, "id: Input should be a valid string"),
    (edit("seg_0009", "cut"), "rec01_seg_0009 does not exist"),
    ({"id": "seg_0001", "action": "cut", "reason": "test"}, "add the recording"),
    (edit("seg_0002", "cut", to="rec01_seg_0001"), "does not come after it"),
    (edit("ch01", "cut", to="rec01_seg_0001"), "cannot be combined"),
    (edit("seg_0001", "cut", reason=""), "reason is missing"),
    (edit("seg_0001", "cut", reason="Not a code"), "reason: String should match"),
    (edit("seg_0001", "cut", text="We"), "only work with trim"),
    (edit("seg_0001", "cut", extra=1), "extra: Extra inputs"),
    (edit("seg_0001", "trim"), "needs text, start and end, or silence"),
    (edit("seg_0001", "trim", text="We go left"), "removes no words"),
    (edit("seg_0001", "trim", text="go right"), "not in the sentence"),
    (edit("seg_0002", "trim", text="don't"), "more than once"),
    (edit("seg_0001", "trim", text="..."), "text is empty"),
    (edit("seg_0001", "trim", start=5), "nothing would stay"),
    (edit("seg_0001", "trim", start=-1), "greater than or equal to 0"),
    (edit("seg_0001", "trim", start=float("nan")), "finite number"),
    (edit("ch01", "trim", start=1), "one block at a time"),
    (edit("gap_0002", "trim", text="We"), "a gap has no words"),
    (edit("gap_0002", "trim", start=3, end=3), "only 5.7 s long"),
])
def test_wrong_entry_is_named_and_the_good_one_counts(footage, entry, problem):
    edits, problems = read_edits([entry, edit("seg_0003", "cut")], footage)
    assert list(edits) == ["rec01_seg_0003"]
    assert len(problems) == 1 and problem in problems[0]


def test_trim_text_with_typographic_apostrophe(footage):
    """Language models often write the curved one, while the transcript holds the straight one."""
    assert kept([edit("seg_0002", "trim", text="I don\u2019t")], footage) == kept([edit("seg_0002", "trim", text="I don't")], footage)


@pytest.mark.parametrize(("entries", "at"), [
    ([], 2.5), ([edit("seg_0001", "cut")], 2.5), ([edit("seg_0002", "trim", text="don't, no")], 2.95), ([edit("seg_0002", "cut")], 2.5),
])
def test_marker_sits_on_the_first_kept_moment(footage, entries, at):
    """On a block that is cut it stays where the block begins, and the validator reports it."""
    keep = [Keep(recording="rec01", start=start, end=end, reason="test") for start, end in kept(entries, footage)]
    assert place_marker("rec01_seg_0002", "meme", "note", keep, footage).at == pytest.approx(at, abs=0.001)


def test_wrong_markers_are_named(footage):
    good = {"id": "rec01_seg_0001", "kind": "meme", "note": "cat"}
    markers, problems = read_markers([good, good | {"kind": "sound"}, good | {"note": ""}, good | {"note": "x" * 201}, good | {"id": "ch01"}, 7], footage)
    assert [marker.model_dump(exclude_none=True) for marker in markers] == [good]
    assert len(problems) == 5


def test_segments_version_only_changes_with_the_words():
    versions = [
        segments_version(make_blocks("rec01", DURATION, words, padding))
        for words, padding in ((WORDS, 0.1), (WORDS, 0.2), (WORDS[1:], 0.1), ([*WORDS[:-1], WORDS[-1].model_copy(update={"end": 11.0})], 0.1))
    ]
    assert versions[0] == versions[1]
    assert len(set(versions)) == 3
