"""Movements of zooms, highlights and subtitles, and the start of a subtitle with the voice."""

import re
import subprocess
import tracemalloc

import cv2
import numpy as np
import pytest
from test_finish_timeline import Composition, Item, edit, on_track, recording, resolve, zoom  # noqa: F401 (fixtures)

from roughcut.media import edges
from roughcut.media.edges import fit_box
from roughcut.plan.subtitles import start_with_voice
from roughcut.plan.zooms import FULL, Highlight, View
from roughcut.resolve.animate import ease_view, highlight, pop_in
from roughcut.resolve.finish_timeline import finish_timeline
from roughcut.schemas.edit_plan import Subtitle, SubtitleLine


def at(expression: str, time: int, first: int = 0):
    """The value of a Fusion expression at a frame."""
    code = re.sub(r"\biif\(", "choose(", expression).replace("comp.RenderStart", str(first)).replace("^", "**")
    return eval(code, {"min": min, "max": max, "time": time, "choose": lambda test, yes, no: yes if test else no, "Point": lambda x, y: (x, y)})


def tool(item, kind: str, number: int = 1):
    return item.composition.GetToolList(False, kind)[number]


@pytest.mark.parametrize("first", [0, 20])
@pytest.mark.parametrize("before", [FULL, View(1.5, (1.0, 0.3))])
def test_zoom_starts_with_the_view_before_it(before, first):
    item, view = Item(0, 100), View(2.5, (1.0, 0.4))
    ease_view(item, before, view, 60)
    move = tool(item, "Transform").moving
    left, top, share, _ = view.shown
    for corner in (0.0, 1.0):
        size, (x, y) = at(move["Size"], first, first), at(move["Center"], first, first)
        seen = ((x + size * (corner - 0.5) - left) / share, (1 - y + size * (corner - 0.5) - top) / share)
        old_left, old_top, old_share, _ = before.shown
        assert seen == pytest.approx(((corner - old_left) / old_share, (corner - old_top) / old_share), abs=1e-5)
    for time in (first + 10, first + 90):
        assert (at(move["Size"], time, first), *at(move["Center"], time, first)) == pytest.approx((1, 0.5, 0.5))
    sizes = [at(move["Size"], first + frame, first) for frame in range(11)]
    assert sizes == sorted(sizes)


def test_highlight_moves_its_box_to_the_middle():
    item = Item(0, 100)
    highlight(item, [(0, (0.0, 0.4, 0.25, 0.45)), (30, (0.0, 0.4, 0.3, 0.45))], (0.0, 0.4, 0.25, 0.45), 2.0, (1920, 1080), 60, is_moving=True)
    move, frame, dark = tool(item, "Transform"), tool(item, "RectangleMask").moving, tool(item, "BrightnessContrast").moving
    assert move.inputs["Pivot"] == pytest.approx([0.125, 0.575])
    # Fusion puts the pivot at pivot + center - 0.5.
    places = [[pivot + center - 0.5 for pivot, center in zip(move.inputs["Pivot"], at(move.moving["Center"], time))] for time in (0, 10)]
    assert places == [pytest.approx([0.125, 0.575]), pytest.approx([0.5, 0.5])]
    assert [at(move.moving["Size"], time) for time in (0, 10)] == pytest.approx([1, 2])
    assert [at(dark["Gain"], time) for time in (0, 10)] == pytest.approx([1, 0.5])
    assert [at(frame["Width"], time) for time in (0, 29, 30)] == pytest.approx([0.25, 0.25, 0.3])


def test_subtitle_pops_in():
    composition = Composition("TextPlus", "MediaOut")
    pop_in(composition, composition.tools[0], [0.5, 0.25], 60)
    move = composition.GetToolList(False, "Transform")[1]
    sizes = [at(move.moving["Size"], time) for time in range(12)]
    assert sizes[0] == pytest.approx(0.4) and 1.03 < max(sizes) < 1.1 and sizes[8:] == pytest.approx([1] * 4)


@pytest.mark.parametrize(("silences", "start"), [
    pytest.param([(0.5, 1.2)], 1.2, id="begins in a pause"),
    pytest.param([(1.08, 1.3)], 1.3, id="after the end of the word before"),
    pytest.param([(1.2, 1.3)], 1.0, id="pause inside the word"),
    pytest.param([(0.5, 1.98)], 1.0, id="nearly all of it is silent"),
    pytest.param([], 1.0, id="no pause"),
])
def test_subtitle_starts_with_the_voice(silences, start):
    line = SubtitleLine(text="well then", words=[(1.0, 2.0), (2.0, 2.5)])
    subtitle = Subtitle(id="rec01_seg_0001", lines=[line], recording="rec01", start=1, end=2.5, at=1)
    moved = start_with_voice(subtitle, silences)
    assert moved.lines[0].words == [(start, 2.0), (2.0, 2.5)] and moved.key == subtitle.key


@pytest.mark.parametrize("given", [[0, 40.4, 27.2, 43.9], [0.8, 41, 26.5, 43], [0, 39.5, 28, 44.5]])
def test_box_is_fitted_to_the_background_of_a_text(new_recording, monkeypatch, given):
    dice = np.random.default_rng(3)
    frames = []
    for number in range(30):
        frame = np.full((1080, 1920, 3), 150 + number, np.uint8)
        for top, right in ((400, 340), (436, 520 if number < 15 else 532), (472, 700)):
            frame[top:top + 36, 4:right] = 70 + number
        for x in range(10, 500, 14):
            frame[442 + dice.integers(0, 4):464, x:x + 4] = 230
        frames.append(cv2.GaussianBlur(frame, (1, 1), 0))
    stack = np.stack(frames)
    monkeypatch.setattr(edges, "_read", lambda path, start, end, area: [stack[:, area[1]:area[3], area[0]:area[2]]])
    found = fit_box(new_recording(), 10, 10.5, given)
    pixels = [(second, [round(edge * size / 100, 3) for edge, size in zip(box, (1920, 1080, 1920, 1080))]) for second, box in found]
    assert pixels == [(10, [4, 436, 520, 472]), (10.25, [4, 436, 532, 472])]


def test_box_stays_when_nothing_can_be_read(new_recording):
    assert fit_box(new_recording(path="C:/gone.mkv"), 1, 2, [10, 10, 20, 20]) == ((1, [10, 10, 20, 20]),)


@pytest.mark.parametrize("given", [[80, 40, 100, 44], [80, 96, 100, 100], [60, 10, 99.99, 14], [0, 0, 20, 4]])
def test_box_at_the_edge_of_the_picture_without_a_background(new_recording, monkeypatch, given):
    """There is no edge to find, so the box stays, within a pixel."""
    monkeypatch.setattr(edges, "_read", lambda path, start, end, area: [np.full((6, area[3] - area[1], area[2] - area[0], 3), 90, np.uint8)])
    (start, box), = fit_box(new_recording(), 1, 1.1, given)
    assert (start, box) == (1, pytest.approx(given, abs=0.1))


@pytest.mark.parametrize("part", [1, 100_000, 4_000_000])
def test_width_is_followed_in_a_real_recording(new_recording, tmp_path, monkeypatch, part):
    """The background gets 8 pixels wider, which is 24 at 1080p, at 3 s, 2 s after the zoom starts. The size of the parts makes no difference."""
    monkeypatch.setattr(edges, "PART_BYTES", part)
    path = tmp_path / "text.mkv"
    boxes = "drawbox=40:160:200:16:0x303030:fill,drawbox=240:160:8:16:0x303030:fill:enable='gte(t,3)'"
    subprocess.run([
        "ffmpeg", "-v", "error", "-f", "lavfi", "-i", f"color=0xA0A0A0:s=640x360:r=30:d=5,format=yuv444p,{boxes}", "-c:v", "libx264", "-qp", "0", str(path),
    ], check=True)
    recording = new_recording(path=str(path)).model_copy(update={"width": 640, "height": 360})
    found = fit_box(recording, 1, 5, [6.4, 44.1, 37.9, 49.2])
    assert [(pytest.approx(second, abs=0.04), pytest.approx(box)) for second, box in ((1, [6.25, 160 / 3.6, 37.5, 176 / 3.6]), (3, [6.25, 160 / 3.6, 38.75, 176 / 3.6]))] == list(found)


def test_long_highlight_does_not_fill_the_memory(new_recording, tmp_path):
    """Four times the length may not need four times the memory. An item of 30% x 30% takes 9 MB per frame at 1080p."""
    path = tmp_path / "long.mkv"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "color=gray:s=640x360:r=30:d=8", "-c:v", "libx264", "-preset", "ultrafast", str(path)], check=True)
    recording = new_recording(path=str(path)).model_copy(update={"width": 640, "height": 360})
    peaks = []
    for seconds in (2, 8):
        tracemalloc.start()
        fit_box(recording, 0, seconds, [30, 30, 60, 60])
        peaks.append(tracemalloc.get_traced_memory()[1])
        tracemalloc.stop()
    assert peaks[1] < 2 * peaks[0]


def carry_out(resolve, edit, recording, tmp_path, pieces, *wanted) -> list[Item]:
    """The clips on the zoom track, in order."""
    finish_timeline(resolve, "My Video", edit(pieces), list(wanted), [recording], tmp_path)
    return resolve.current.tracks["video"][2]


def first_size(item) -> float | None:
    """The size a zoom starts with, as a share of its final size. None when it does not move."""
    return at(tool(item, "Transform").moving["Size"], 0) if item.composition else None


CALM, BIG = View(1.5, (1.0, 1.0)), View(2.5, (1.0, 1.0))
LINE = Highlight(((1.0, [0, 40, 25, 45]), (2.0, [0, 40, 30, 45])))


@pytest.mark.parametrize(("pieces", "wanted", "sizes"), [
    pytest.param([(0, 600, 0)], [(1, 9, CALM), (3, 5, BIG)], [1 / 1.5, 1.5 / 2.5, 2.5 / 1.5], id="medium, large and medium"),
    pytest.param([(0, 120, 0), (120, 600, 200)], [(1, 9, CALM)], [1 / 1.5, None], id="goes on over a cut"),
    pytest.param([(0, 120, 0), (120, 600, 180)], [(1, 2, CALM), (3, 5, BIG)], [1 / 1.5, 1.5 / 2.5], id="another one right after a cut"),
    pytest.param([(0, 600, 0)], [(1, 2, CALM), (3, 5, BIG)], [1 / 1.5, 1 / 2.5], id="the whole picture between them"),
    pytest.param([(0, 600, 0)], [(1, 3, LINE), (3, 5, BIG)], [1, 1 / 2.5], id="after a highlight"),
    pytest.param([(0, 600, 0)], [(1, 3, BIG), (3, 5, LINE)], [1 / 2.5, 1], id="before a highlight"),
])
def test_zoom_starts_from_what_was_seen(resolve, edit, recording, tmp_path, pieces, wanted, sizes):  # noqa: F811
    items = carry_out(resolve, edit, recording, tmp_path, pieces, *((zoom(number, *times), view) for number, (*times, view) in enumerate(wanted, start=1)))
    assert [first_size(item) for item in items] == [size and pytest.approx(size) for size in sizes]


def left_edge(item, time: int) -> float:
    """Where the left edge of the picture is on the screen, as a share of its width."""
    move = tool(item, "Transform")
    pivot = move.inputs["Pivot"][0]
    return pivot + at(move.moving["Center"], time)[0] - 0.5 - at(move.moving["Size"], time) * pivot


def test_highlight_does_not_jump_at_a_cut(resolve, edit, recording, tmp_path):  # noqa: F811
    """The text gets wider before the cut. What was in one place stays there."""
    before, after = carry_out(resolve, edit, recording, tmp_path, [(0, 180, 0), (180, 600, 200)], (zoom(1, 1, 5), LINE))
    assert on_track(resolve.current, "Zooms") == [(60, 180, 60), (180, 280, 200)]
    assert [at(tool(after, kind).moving[name], 0) for kind, name in (("BrightnessContrast", "Gain"), ("Transform", "Size"))] == pytest.approx([0.5, 2.8])
    assert at(tool(after, "RectangleMask").moving["Width"], 0) == pytest.approx(0.3)
    assert left_edge(after, 0) == pytest.approx(left_edge(before, 119))


@pytest.mark.parametrize(("first", "widths"), [
    pytest.param(0, {0: 0.25, 59: 0.25, 60: 0.3}, id="untouched"),
    pytest.param(90, {0: 0.25, 29: 0.25, 30: 0.3}, id="change comes earlier"),
    pytest.param(150, {0: 0.3, 60: 0.3}, id="change was cut"),
])
def test_width_changes_with_the_footage(resolve, edit, recording, tmp_path, first, widths):  # noqa: F811
    item, = carry_out(resolve, edit, recording, tmp_path, [(0, 600, first)], (zoom(1, 1, 5), LINE))
    width = tool(item, "RectangleMask").moving["Width"]
    assert {time: at(width, time) for time in widths} == pytest.approx(widths)


@pytest.mark.parametrize(("rate", "frames"), [(60, 10), (59.94, 10), (30, 5), (24, 4)])
def test_ease_takes_as_long_at_every_rate(rate, frames):
    item = Item(0, 100)
    ease_view(item, FULL, BIG, rate)
    sizes = [at(tool(item, "Transform").moving["Size"], time) for time in range(frames + 2)]
    assert sizes[0] == pytest.approx(0.4) and sizes[frames - 1] < 0.9999 and sizes[frames:] == pytest.approx([1, 1])


def test_both_lines_start_with_the_voice():
    """A word without a length stays where it is."""
    lines = [SubtitleLine(text=str(number), words=words) for number, words in enumerate([[(1.0, 1.5), (1.5, 2.0)], [(2.0, 2.6)]])]
    subtitle = Subtitle(id="rec01_seg_0001", lines=lines, recording="rec01", start=1, end=2.6, at=1)
    assert [line.words[0] for line in start_with_voice(subtitle, [(0.2, 1.1), (1.9, 2.3)]).lines] == [(1.1, 1.5), (2.3, 2.6)]
    alone = subtitle.model_copy(update={"lines": [SubtitleLine(text="oh", words=[(1.0, 1.0)])]})
    assert start_with_voice(alone, [(0.2, 1.1)]).lines[0].words == [(1.0, 1.0)]
