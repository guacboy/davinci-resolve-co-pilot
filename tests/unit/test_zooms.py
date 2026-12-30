"""Zooms: how the picture moves, where they land after the user's edit, and what the director may ask for."""

import random
from fractions import Fraction
from itertools import pairwise

import pytest
from talk import say
from test_director import Desk

from roughcut.config import load_project
from roughcut.errors import ConfigError
from roughcut.plan.spans import plan_pins
from roughcut.plan.zooms import Shown, detail_view, webcam_view, zoomed_parts
from roughcut.schemas.edit_plan import Zoom

FIRST, SECOND, LAST = "rec01_seg_0001", "rec01_seg_0002", "rec01_seg_0003"
SPEECH = [*say("First we go left.", 1), *say("Then it explodes.", 12), *say("Game over.", 80)]


def zoom(start: float, end: float, recording: str = "rec01", size: str = "medium") -> Zoom:
    return Zoom(id=f"{recording}_seg_0001", size=size, recording=recording, start=start, end=end, at=start)


def shown(*pieces: tuple, source_rate: str = "60", rate: str = "60") -> list[Shown]:
    """Timeline start and end, first source frame, and the recording when it is not the first."""
    source = Fraction(source_rate)
    return [
        Shown(name[0] if name else "rec01", Fraction(start), Fraction(end), Fraction(first), source / Fraction(rate), source, number)
        for number, (start, end, first, *name) in enumerate(pieces)
    ]


WHOLE = [(0, 600, 0)]


@pytest.mark.parametrize(("pieces", "zooms", "parts"), [
    pytest.param(WHOLE, [(1, 3)], [(0, 60, 180, 60)], id="untouched"),
    pytest.param([(0, 300, 600), (300, 900, 0)], [(1, 3)], [(0, 360, 480, 60)], id="moved behind later footage"),
    pytest.param([(0, 120, 0), (120, 600, 120)], [(1, 3)], [(0, 60, 120, 60), (0, 120, 180, 120)], id="split"),
    pytest.param([(0, 500, 100)], [(1, 3)], [(0, 0, 80, 100)], id="start trimmed"),
    pytest.param([(0, 100, 0)], [(1, 3)], [(0, 60, 100, 60)], id="end trimmed"),
    pytest.param([(0, 100, 0), (100, 400, 200)], [(1, 5)], [(0, 60, 100, 60), (0, 100, 200, 200)], id="over a cut"),
    pytest.param([(0, 600, 0), (600, 1200, 0)], [(1, 3)], [(0, 60, 180, 60)], id="shown twice"),
    pytest.param([(0, 120, 0), (120, 720, 0)], [(1, 3)], [(0, 60, 120, 60), (0, 240, 300, 120)], id="the first time only half of it"),
    pytest.param([(0, 600, 1200)], [(1, 3)], [], id="deleted"),
    pytest.param([(0, 600, 0, "rec02"), (600, 1200, 0)], [(1, 3)], [(0, 660, 780, 60)], id="same time in another recording"),
    pytest.param(WHOLE, [(1, 9), (3, 5)], [(0, 60, 180, 60), (1, 180, 300, 180), (0, 300, 540, 300)], id="one inside another"),
    pytest.param(WHOLE, [(3, 5), (1, 9)], [(1, 60, 180, 60), (0, 180, 300, 180), (1, 300, 540, 300)], id="one inside another, other order"),
    pytest.param(WHOLE, [(1, 5), (3, 8)], [(0, 60, 180, 60), (1, 180, 480, 180)], id="overlapping"),
    pytest.param([(0, 600, 240)], [(1, 9), (3, 6)], [(1, 0, 120, 240), (0, 120, 300, 360)], id="trimmed to where both run"),
    pytest.param(WHOLE, [(1, 3), (3.25, 5)], [(0, 60, 195, 60), (1, 195, 300, 195)], id="0.25 s apart"),
    pytest.param(WHOLE, [(1, 3), (3.3, 5)], [(0, 60, 180, 60), (1, 198, 300, 198)], id="0.3 s apart"),
    pytest.param([(0, 600, 45)], [(1, 3)], [(0, 0, 135, 45)], id="starts 0.25 s after a cut"),
    pytest.param([(0, 600, 42)], [(1, 3)], [(0, 18, 138, 60)], id="starts 0.3 s after a cut"),
    pytest.param([(0, 195, 0)], [(1, 3)], [(0, 60, 195, 60)], id="ends 0.25 s before a cut"),
    pytest.param([(0, 198, 0)], [(1, 3)], [(0, 60, 180, 60)], id="ends 0.3 s before a cut"),
    pytest.param([(0, 120, 0), (120, 600, 180)], [(1, 3.2)], [(0, 60, 120, 60)], id="ends 0.2 s after a cut"),
    pytest.param([(0, 120, 0), (120, 600, 180)], [(1.8, 5)], [(0, 120, 240, 180)], id="starts 0.2 s before a cut"),
    pytest.param(WHOLE, [(1, 5), (3, 4.8)], [(0, 60, 180, 60), (1, 180, 300, 180)], id="ends 0.2 s before the zoom around it"),
    pytest.param(WHOLE, [(1, 5), (1.15, 3)], [(1, 60, 180, 60), (0, 180, 300, 180)], id="starts 0.15 s into the zoom around it"),
    pytest.param(WHOLE, [(1, 9), (2, 4), (4.2, 6)], [(0, 60, 120, 60), (1, 120, 240, 120), (2, 240, 360, 240), (0, 360, 540, 360)], id="two inside one, 0.2 s apart"),
    pytest.param([(0, 120, 0), (120, 132, 300), (132, 600, 312)], [(1, 9)], [(0, 60, 120, 60), (0, 120, 132, 300), (0, 132, 360, 312)], id="over a clip of 0.2 s"),
    pytest.param([(0, 72, 0), (72, 600, 300)], [(1, 1.6)], [(0, 60, 72, 60)], id="only 0.2 s left"),
])
def test_where_zooms_land(pieces, zooms, parts):
    wanted = [zoom(*times) for times in zooms]
    found = zoomed_parts(wanted, shown(*pieces), Fraction(60))
    assert [(wanted.index(part.zoom), part.start, part.end, part.source_start) for part in found] == parts


@pytest.mark.parametrize(("source_rate", "rate"), [("60", "60"), ("60000/1001", "60"), ("30", "60"), ("60", "30"), ("60", "60000/1001")])
def test_random_edits_never_overlap_or_leave_the_footage(source_rate, rate):
    dice = random.Random(7)
    source, timeline = Fraction(source_rate), Fraction(rate)
    for _ in range(150):
        pieces, position = [], 0
        for _ in range(dice.randint(1, 8)):
            length = dice.randint(1, 400)
            pieces.append((position, position + length, dice.randint(0, 1200)))
            position += length
        zooms = [zoom(start, start + dice.uniform(0.5, 9)) for start in (dice.uniform(0, 20) for _ in range(dice.randint(1, 5)))]
        found = zoomed_parts(zooms, shown(*pieces, source_rate=source_rate, rate=rate), timeline)
        assert all(before.end <= after.start for before, after in pairwise(found))
        for part in found:
            is_whole = (part.start, part.end) == (part.footage.start, part.footage.end)
            is_alone = sum(other.zoom == part.zoom for other in found) == 1
            assert is_whole or is_alone or part.end - part.start >= 0.3 * timeline - 1, "a flash"
            assert part.footage.start <= part.start < part.end <= part.footage.end
            assert part.source_end > part.source_start
            exact = part.footage.source_start + (part.start - part.footage.start) * source / timeline
            assert abs(part.source_start - exact) <= Fraction(1, 2)


def moved(box: list[float], view) -> list[float]:
    """Where the edges of the box are on the screen after the zoom, in percent."""
    centers = view.center * 2
    return [round((center + (edge / 100 - center) * view.factor) * 100, 6) for edge, center in zip(box, centers)]


@pytest.mark.parametrize(("box", "medium", "large"), [
    ([75, 75, 100, 100], [62.5, 62.5, 100, 100], [50, 50, 100, 100]),
    ([0, 0, 25, 25], [0, 0, 37.5, 37.5], [0, 0, 50, 50]),
    ([37.5, 75, 62.5, 100], [31.25, 62.5, 68.75, 100], [25, 50, 75, 100]),
    ([40, 40, 60, 60], [32.5, 32.5, 67.5, 67.5], [25, 25, 75, 75]),
    ([75, 30, 100, 55], [62.5, 31.25, 100, 68.75], [50, 25, 100, 75]),  # beside the middle, the gaps get even
    ([90, 5, 100, 55], [85.5, 7.25, 100, 79.75], [81, 2.5, 100, 97.5]),  # tall, so its height is the limit
])
def test_webcam_grows_inside_the_picture(box, medium, large):
    sizes = [moved(box, webcam_view(box, size)) for size in ("medium", "large")]
    assert sizes == [pytest.approx(medium, abs=1e-6), pytest.approx(large, abs=1e-6)]


@pytest.mark.parametrize("box", [[0, 0, 100, 100], [0, 0, 48, 30], [0, 0, 20, 100], [0, 0, 100, 10]])
def test_webcam_that_is_already_large(box):
    assert webcam_view(box, "medium") is None


@pytest.mark.parametrize("box", [
    [40, 40, 60, 60], [0, 0, 10, 10], [95, 95, 100, 100], [0, 90, 50, 100], [49.9, 49.9, 50, 50], [0, 45, 54, 55], [70, 0, 72, 50],
])
def test_detail_stays_whole_and_the_picture_has_no_border(box):
    view = detail_view(box)
    left, top, width, height = view.shown
    assert 1.1 <= view.factor <= 4
    assert left >= 0 and top >= 0 and left + width <= 1 + 1e-9 and top + height <= 1 + 1e-9
    assert all(-1e-6 <= edge <= 100 + 1e-6 for edge in moved(box, view))


@pytest.fixture
def desk(tmp_path, new_recording):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((SPEECH, 100), (say("Hi there my friend.", 1), 10))
    desk.ask("get_chunk_index")
    return desk


def test_director_places_a_zoom_with_its_marker(desk):
    answer = desk.patch(1, zooms=[
        {"id": SECOND, "size": "large", "text": "it explodes", "note": "his face"},
        {"id": SECOND, "size": "medium"},
        {"id": FIRST, "to": SECOND, "size": "detail", "box": [10, 10, 30, 30]},
    ])
    assert answer.startswith("saved version 2") and "fix only" not in answer
    saved = desk.plan(2).zooms
    assert [(item.id, item.to, item.size, item.start, item.end) for item in saved] == [
        (FIRST, SECOND, "detail", 0.85, 13.1), (SECOND, None, "medium", 11.85, 13.1), (SECOND, None, "large", 12.4, 13.1),
    ]
    assert [(pin.id, pin.kind, pin.note) for pin in plan_pins(desk.plan(2))][-1] == (f"{SECOND}@12.400", "zoom", "large zoom, 0.7 s: his face")
    assert "3 zooms" in desk.ask("get_chunk_index")


@pytest.mark.parametrize(("entry", "message"), [
    ({"id": SECOND, "size": "huge"}, "size"),
    ({"id": SECOND, "size": "detail"}, "size detail needs a box"),
    ({"id": SECOND, "size": "large", "box": [10, 10, 30, 30]}, "box only works with size detail"),
    ({"id": SECOND, "size": "detail", "box": [30, 10, 10, 30]}, "left before right"),
    ({"id": SECOND, "size": "detail", "box": [10, 10, 30]}, "box"),
    ({"id": SECOND, "size": "detail", "box": [10, 10, 30, 101]}, "from 0 to 100"),
    ({"id": SECOND, "size": "detail", "box": ["10", "10", "30", "30"]}, "box"),
    ({"id": SECOND, "size": "detail", "box": [10, 10, float("nan"), 30]}, "box"),
    ({"id": SECOND, "size": "detail", "box": [0, 0, 55, 20]}, "so large that nothing is zoomed"),
    ({"id": SECOND, "size": "large", "text": "explodes"}, "at least 0.5 s"),
    ({"id": SECOND, "size": "large", "text": "never said"}, "text is not in the sentence"),
    ({"id": SECOND, "size": "large", "start": "0.2"}, "start"),
    ({"id": SECOND, "size": "large", "start": 1.5}, "past the end of the block"),
    ({"id": SECOND, "size": "large", "seconds": 0.4}, "at least 0.5 s"),
    ({"id": SECOND, "size": "large", "text": "it explodes", "seconds": 1.0}, "either text, or start and seconds"),
    ({"id": SECOND, "size": "large", "to": LAST, "seconds": 1.0}, "to cannot be combined"),
    ({"id": SECOND, "size": "large", "to": FIRST}, "does not come after"),
    ({"id": SECOND, "size": "large", "to": "rec02_seg_0001"}, "same recording"),
    ({"id": "rec01_gap_0001", "size": "large", "text": "it"}, "a gap has no words"),
    ({"id": "rec01_seg_0099", "size": "large"}, "rec01_seg_0099"),
    ({"id": SECOND, "size": "highlight"}, "size highlight needs a box"),
    ({"id": SECOND, "size": "highlight", "box": [10, 10, 80, 14]}, "too large for a highlight"),
    ({"id": SECOND, "size": "highlight", "box": [10, 10, 20, 60]}, "too large for a highlight"),
    ("large", "zooms[0]"),
])
def test_wrong_zoom_is_named_and_the_others_count(desk, entry, message):
    answer = desk.patch(1, zooms=[entry, {"id": FIRST, "size": "medium"}])
    assert answer.startswith("saved version 2") and message in answer
    assert [item.id for item in desk.plan(2).zooms] == [FIRST]


def test_other_quotes_and_case_still_find_the_words(tmp_path, new_recording):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((say("I can\u2019t believe it.", 1), 10))
    desk.ask("get_chunk_index")
    desk.patch(1, zooms=[{"id": FIRST, "size": "large", "text": "CAN'T believe"}])
    assert [(item.start, item.end) for item in desk.plan(2).zooms] == [(1.4, 2.1)]


def test_highlight_needs_a_sound_that_starts_with_it(desk):
    desk.add_sounds(whoosh=0.5)
    wanted = [{"id": SECOND, "size": "highlight", "box": [0, 40, 25, 43]}]
    sound = {"id": SECOND, "file": "whoosh.wav", "reason": "transition"}
    assert "its highlight has no sound" in desk.patch(1, zooms=wanted, sfx=[sound | {"seconds": 0.5}])
    assert "its highlight has no sound" not in desk.patch(2, sfx=[sound], remove_sfx=[SECOND])
    assert desk.plan(3).zooms[0].box == [0, 40, 25, 43]


def test_cutting_a_zoomed_block_later_is_reported(desk):
    desk.patch(1, zooms=[{"id": SECOND, "size": "large"}])
    answer = desk.patch(2, {"id": SECOND, "action": "cut", "reason": "off_topic"})
    assert f"{SECOND}: the footage of its large zoom is cut" in answer
    assert "fix only" not in desk.patch(3, remove_zooms=[SECOND])
    assert desk.plan(4).zooms == []
    assert "has no zoom to remove" in desk.patch(4, remove_zooms=[SECOND])


def test_marker_moves_to_the_first_kept_moment(desk):
    desk.patch(1, zooms=[{"id": FIRST, "to": SECOND, "size": "large"}])
    desk.patch(2, {"id": FIRST, "action": "cut", "reason": "off_topic"})
    placed = desk.plan(3).zooms[0]
    assert (placed.start, placed.key) == (0.85, f"{FIRST}@0.850")
    assert placed.at == pytest.approx(desk.kept(3)[0][0], abs=0.001)


def test_zoom_at_the_same_moment_replaces_the_earlier_one(desk):
    desk.patch(1, zooms=[{"id": SECOND, "size": "medium"}])
    desk.patch(2, zooms=[{"id": SECOND, "size": "large", "seconds": 1}])
    assert [item.size for item in desk.plan(3).zooms] == ["large"]


@pytest.mark.parametrize("value", ["[75, 75, 100]", "[80, 75, 70, 100]", "[0, 0, 101, 50]", "corner", "[.nan, 0, 50, 50]"])
def test_bad_webcam_setting_is_refused(desk, value):
    desk.project.write_text(f"{desk.project.read_text(encoding='utf-8')}webcam: {value}\n", encoding="utf-8")
    with pytest.raises(ConfigError, match="webcam"):
        load_project(desk.project)
