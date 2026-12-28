"""Finding the webcam in made-up pictures: a noisy game with a still picture on top."""

import cv2
import numpy as np
import pytest
from test_director import LINES, Desk

from roughcut.errors import PlanError
from roughcut.media import webcam
from roughcut.media.frames import make_still
from roughcut.media.webcam import HEIGHT, WIDTH, draw_webcam, find_webcam


@pytest.fixture
def film(monkeypatch):
    """Pictures of a game that changes everywhere, with still areas given in percent. Every still one looks like a face: smooth and moving a little."""
    def make(*areas: list[float], readable=lambda number: True):
        noise = np.random.default_rng(3)
        calls = []

        def read(_path, _at, width, height, shown=None):
            calls.append(1)
            if not readable(len(calls)):
                return None
            small = noise.integers(0, 256, (height // 20, width // 20, 3), np.uint8)
            picture = cv2.resize(small, (width, height), interpolation=cv2.INTER_NEAREST)
            for left, top, right, bottom in areas:
                part = picture[round(top * height / 100):round(bottom * height / 100), round(left * width / 100):round(right * width / 100)]
                part[:] = np.clip(110 + noise.normal(0, 3, part.shape), 0, 255)
            return picture

        monkeypatch.setattr(webcam, "read_frame", read)
        return calls

    return make


@pytest.mark.parametrize("box", [
    pytest.param([75, 75, 100, 100], id="bottom right"),
    pytest.param([0, 0, 25, 25], id="top left"),
    pytest.param([0, 70, 22, 100], id="bottom left"),
    pytest.param([40, 78, 62, 100], id="bottom edge"),
    pytest.param([0, 35, 25, 62], id="left edge"),
    pytest.param([35, 35, 60, 60], id="middle"),
    pytest.param([5, 5, 30, 30], id="with a margin"),
    pytest.param([80, 20, 98, 75], id="tall"),
    pytest.param([50, 45, 100, 100], id="large"),
])
def test_webcam_is_found_anywhere(film, new_recording, box):
    film(box)
    assert find_webcam([new_recording(1)]) == pytest.approx(box, abs=1)


@pytest.mark.parametrize("areas", [
    pytest.param([], id="only the game"),
    pytest.param([[20, 94, 80, 100]], id="inventory bar"),
    pytest.param([[0, 0, 5, 5]], id="small icon"),
    pytest.param([[0, 0, 100, 100]], id="nothing moves"),
])
def test_no_webcam(film, new_recording, areas):
    film(*areas)
    assert find_webcam([new_recording(1)]) is None


def test_webcam_next_to_an_inventory_bar(film, new_recording):
    film([75, 70, 100, 100], [25, 94, 70, 100])
    assert find_webcam([new_recording(1)]) == pytest.approx([75, 70, 100, 100], abs=1)


def test_stills_are_spread_over_all_recordings(film, new_recording):
    calls = film([75, 75, 100, 100])
    recordings = [new_recording(1, frames=36000), new_recording(2, frames=60), new_recording(3, frames=30)]
    assert find_webcam(recordings) == pytest.approx([75, 75, 100, 100], abs=1)
    assert 60 <= len(calls) <= 63


def test_too_few_readable_pictures(film, new_recording):
    film([75, 75, 100, 100], readable=lambda number: number <= 10)
    assert find_webcam([new_recording(1)]) is None


def test_check_picture_shows_the_box(film, new_recording, tmp_path):
    film([75, 75, 100, 100])
    path = tmp_path / "new folder" / "webcam.jpg"
    assert draw_webcam([new_recording(1)], [75, 75, 100, 100], path)
    picture = cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_COLOR)
    assert picture.shape == (HEIGHT, WIDTH, 3)
    blue, green, red = picture[HEIGHT * 7 // 8, WIDTH * 3 // 4].astype(int)
    assert blue < 90 and green > 180 and red > 180
    film(readable=lambda number: False)
    assert not draw_webcam([new_recording(1)], [75, 75, 100, 100], path)


def test_still_shows_what_a_box_shows(make_obs_file, tmp_path):
    """Left half black and right half white, so the crop can be seen."""
    path = make_obs_file(tmp_path / "half.mkv", seconds=1, size="640x360", video_filter="drawbox=x=0:w=320:c=black:t=fill,drawbox=x=320:w=320:c=white:t=fill")
    for shown, wanted in (((0.0, 0.0, 0.5, 0.5), 16), ((0.5, 0.5, 0.5, 0.5), 235)):
        picture = cv2.imdecode(np.frombuffer(make_still(path, 0.5, "", shown).jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
        assert picture.shape == (720, 1280)
        assert abs(picture.mean() - wanted) < 25
    whole = cv2.imdecode(np.frombuffer(make_still(path, 0.5, "").jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    assert whole.shape == (780, 1340)


@pytest.mark.parametrize(("arguments", "message"), [
    ({"id": "rec01_seg_0002", "seconds": -1}, "past the end"),
    ({"id": "rec01_seg_0002", "seconds": 60}, "past the end"),
    ({"id": "rec01_seg_0002", "box": [10, 10, 5, 20]}, "left before right"),
    ({"id": "rec01_seg_0002", "box": []}, "box"),
    ({"id": "rec09_seg_0002"}, "rec09"),
])
def test_still_of_something_impossible(tmp_path, new_recording, arguments, message):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((LINES, 100))
    desk.ask("get_chunk_index")
    with pytest.raises(PlanError, match=message):
        desk.ask("get_still", **arguments)
