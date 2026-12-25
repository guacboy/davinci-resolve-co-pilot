"""Cuts and zooms in generated videos with known edits. Needs the profiler packages."""

from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction

import numpy as np
import pytest

pytest.importorskip("scenedetect")

import cv2
from edited_video import REMOVED, SIZE, draw_scene, write_video

from roughcut.errors import ProfileError
from roughcut.profiler.picture import Change, Picture, measure_picture, read_picture

RATES = ["24000/1001", "25", "30", "60000/1001", "60", "120"]
# Every kind of change, the first and last cut within a second of the edges.
MIXED = [
    (0.6, 1, "cut", 1), (4, 2, "cut", 1), (1.6, 2, "zoom", 1.4), (3, 3, "cut", 1), (3, 4, "game", 1), (3, 5, "cut", 1),
    (4, 6, "game", 1), (0.8, 7, "cut", 1),
]
EXPECTED = [("cut", 0.6), ("zoom", 4.6), ("cut", 6.2), ("game", 9.2), ("cut", 12.2), ("game", 15.2), ("cut", 19.2)]
PLAIN = [(12, 1, "cut", 1)]
THREE_CUTS = [(3, 1, "cut", 1), (3, 2, "cut", 1), (3, 3, "cut", 1), (3, 4, "cut", 1)]


def fill(value: int, start: float, end: float):
    return lambda now, frame: np.full_like(frame, value) if start <= now < end else frame


def fade(now, frame):
    return (frame * min(1, abs(now - 6) / 0.5)).astype(np.uint8)


def torch_light(_now, frame):
    """A horror game: a small bright area in a black picture."""
    mask = cv2.circle(np.zeros(SIZE[::-1], np.uint8), (SIZE[0] // 2, SIZE[1] // 2), 38, 1, -1)
    return frame * mask[..., None]


def popup(now, frame):
    """A picture of a third of the width appears for one second in every shot, each time somewhere else."""
    number = int(now / 3)
    if 1 <= now % 3 < 2:
        left, top = 100 + 35 * (number % 4), 8 + 20 * (number % 3)
        colors = np.random.default_rng(number).integers(0, 255, (4, 5, 3), np.uint8)
        frame = frame.copy()
        frame[top:top + 80, left:left + 105] = colors.repeat(20, 0).repeat(21, 1)
    return frame


def face_only(now, _frame, movement=1.0):
    """No game: a person in front of a still room. Every 3 s, a cut leaves out some seconds."""
    moment = now + REMOVED * int(now / 3 + 0.001)
    left, top = movement * (16 * np.sin(moment * 2.1) + 6 * np.sin(moment * 5.3)), movement * 5 * np.sin(moment * 3.1)
    move = np.float32([[1, 0, left], [0, 1, top]])
    outline = cv2.ellipse(np.zeros(SIZE[::-1], np.uint8), (160, 80), (35, 48), 0, 0, 360, 255, -1)
    outline = cv2.ellipse(outline, (160, 220), (77, 99), 0, 0, 360, 255, -1)
    person = cv2.GaussianBlur(draw_scene(998, *SIZE), (0, 0), 3)
    person, outline = (cv2.warpAffine(picture, move, SIZE, borderMode=cv2.BORDER_REPLICATE) for picture in (person, outline))
    return np.where(outline[..., None] > 127, person, draw_scene(999, *SIZE))


def calm_face_with_captions(now, frame):
    """The person moves less, and a caption appears for a second, 4 frames after every cut."""
    frame = face_only(now, frame, movement=0.6)
    if now >= 3 and 4 <= round(now * 30) % 90 < 34:
        cv2.putText(frame, "NO WAY", (70, 160), cv2.FONT_HERSHEY_DUPLEX, 1.1, (255, 255, 255), 4)
    return frame


def title_card(now, frame):
    """Between two cuts, a title and a bar move on a still background in steps of 6 frames."""
    if not 3 <= now < 6:
        return frame
    step = int((now - 3) * 30 + 0.001) // 6 * 6
    card = cv2.GaussianBlur(draw_scene(500, *SIZE), (0, 0), 12)
    cv2.putText(card, "THE END", (20 + step, 70), cv2.FONT_HERSHEY_DUPLEX, 1.6, (255, 255, 255), 7)
    cv2.rectangle(card, (150 - step, 110), (290 - step, 150), (40, 40, 230), -1)
    return card


def gap(frames: int, start: float = 6) -> list:
    return [(start, 1, "cut", 1), (frames / 30, 2, "cut", 1), (12 - start, 3, "cut", 1)]


# Frame times that are up to 24 ms late, and a 24 fps source in a 30 fps video, where every fifth frame is a repeat.
UNEVEN = ("-vf", "settb=1/1000,setpts='PTS+12*mod(N,3)'", "-fps_mode", "vfr")
REPEATS = ("-vf", "fps=24,fps=30")
VIDEOS = {f"mixed {rate}": (MIXED, {"rate": rate, "webcam": True}) for rate in RATES} | {
    "no cuts": (PLAIN, {}),
    "flash": (PLAIN, {"effect": fill(255, 5, 5.1)}),
    "black blink": (PLAIN, {"effect": fill(0, 5, 5.1)}),
    "fade": ([(6, 1, "cut", 1), (6, 2, "cut", 1)], {"effect": fade}),
    "black at both ends": (THREE_CUTS, {"effect": lambda now, frame: frame * (1 <= now < 11)}),
    "uneven times": (THREE_CUTS, {"output": UNEVEN}),
    "repeated frames": (THREE_CUTS, {"output": REPEATS}),
    "jump cuts": ([(3, 1, "cut", 1)] * 6, {"webcam": True}),
    "popup": (THREE_CUTS, {"effect": popup}),
    "popup with webcam": ([(5, scene, "cut", 1) for scene in (1, 2, 3, 4)], {"effect": popup, "webcam": True}),
    "compressed": ([(5, scene, "cut", 1) for scene in (1, 2, 3, 4)], {"output": ("-crf", "35")}),
    "face only": (THREE_CUTS, {"effect": face_only}),
    "face with captions": (THREE_CUTS, {"effect": calm_face_with_captions}),
    "title card": (THREE_CUTS, {"effect": title_card}),
    "small zoom": ([(5, 1, "cut", 1), (3, 1, "zoom", 1.1), (4, 1, "zoom", 1)], {}),
    "dark": (THREE_CUTS, {"effect": torch_light}),
    **{f"{frames} apart": (gap(frames), {}) for frames in (2, 3, 4)},
}


@pytest.fixture(scope="module")
def pictures(tmp_path_factory):
    """Written and measured side by side, which takes a quarter of the time."""
    folder = tmp_path_factory.mktemp("edited")

    def measure(number: int, shots: list, options: dict) -> Picture:
        path = write_video(folder / f"{number}.mkv", shots, **options)
        return read_picture(path, Fraction(options.get("rate", "30")))

    with ThreadPoolExecutor(4) as pool:
        jobs = {name: pool.submit(measure, number, *video) for number, (name, video) in enumerate(VIDEOS.items())}
        return {name: job.result() for name, job in jobs.items()}


@pytest.mark.parametrize("rate", RATES)
def test_every_change_is_found_at_every_rate(pictures, rate):
    picture = pictures[f"mixed {rate}"]
    assert picture.webcam_found
    assert [change.kind for change in picture.changes] == [kind for kind, _ in EXPECTED]
    assert [change.seconds for change in picture.changes] == pytest.approx([seconds for _, seconds in EXPECTED], abs=1 / 23)
    assert picture.changes[1].scale == pytest.approx(1.4, abs=0.03)
    assert picture.duration == pytest.approx(20, abs=0.05)


@pytest.mark.parametrize(("name", "cuts"), [
    ("no cuts", []), ("flash", []), ("black blink", []), ("fade", [6]), ("black at both ends", [3, 6, 9]), ("uneven times", [3, 6, 9]),
    ("repeated frames", [3, 6, 9]), ("popup", [3, 6, 9]), ("compressed", [5, 10, 15]), ("face only", [3, 6, 9]),
    ("title card", [3, 6, 9]),
])
def test_only_real_cuts_count(pictures, name, cuts):
    # A fade counts at the start of the black part.
    assert pictures[name].times("cut", "zoom", "game") == pytest.approx(cuts, abs=0.1)


@pytest.mark.parametrize(("name", "cuts"), [("jump cuts", [3, 6, 9, 12, 15]), ("popup with webcam", [5, 10, 15])])
def test_webcam_tells_cuts_apart(pictures, name, cuts):
    """Jump cuts stay in one scene and leave out a few seconds. A picture on top of the game is no cut."""
    assert pictures[name].webcam_found
    assert pictures[name].times("cut") == pytest.approx(cuts, abs=0.04)


def test_caption_right_after_a_cut_does_not_hide_it(pictures):
    """The caption itself may count as a change, but every cut has to be there."""
    cuts = pictures["face with captions"].times("cut")
    assert [cut for cut in cuts if min(abs(cut - real) for real in (3, 6, 9)) < 0.04] == pytest.approx([3, 6, 9], abs=0.04)


def test_zoom_to_110_percent_is_a_zoom(pictures):
    """Creators use zooms this small, and counting them as cuts would make the cuts per minute too high."""
    changes = pictures["small zoom"].changes
    assert [change.kind for change in changes] == ["zoom", "zoom"]
    assert [change.seconds for change in changes] == pytest.approx([5, 8], abs=0.04)
    assert [change.scale for change in changes] == pytest.approx([1.1, 0.91], abs=0.02)


def test_cuts_in_a_dark_game_are_found(pictures):
    """Dark is not black: the picture has a bright area and changes three times."""
    assert pictures["dark"].times("cut") == pytest.approx([3, 6, 9], abs=0.04)


@pytest.mark.parametrize(("frames", "count"), [(2, 1), (3, 2), (4, 2)])
def test_cuts_less_than_three_frames_apart_count_once(pictures, frames, count):
    assert len(pictures[f"{frames} apart"].times("cut")) == count


def test_file_without_a_readable_picture(tmp_path):
    path = tmp_path / "broken.mp4"
    path.write_bytes(b"no video")
    with pytest.raises(ProfileError, match="broken.mp4: has no readable picture"):
        read_picture(path, Fraction(30))


def test_metrics_of_a_video_without_cuts():
    metrics = measure_picture(Picture(30.0))
    assert (metrics["cuts_per_minute"], metrics["pacing"], metrics["zoom_scale"], metrics["zoom_seconds"]) == (0, [0] * 10, None, None)
    assert {metrics[f"shot_seconds_{name}"] for name in ("short", "median", "long")} == {30}


@pytest.mark.parametrize(("duration", "first_minute"), [(119.99, None), (120.0, 2)])
def test_first_minute_and_pacing_at_their_limits(duration, first_minute):
    """A cut at exactly 60 s belongs to the second minute."""
    metrics = measure_picture(Picture(duration, changes=[Change(seconds, "cut") for seconds in (0.5, 59.99, 60.0, 119.9)]))
    assert metrics["first_minute_cuts_per_minute"] == first_minute
    assert sum(metrics["pacing"]) * duration / 600 == pytest.approx(4, abs=0.01)
    assert [value > 0 for value in metrics["pacing"]] == [number in (0, 4, 5, 9) for number in range(10)]


def test_zoom_lasts_until_it_is_undone_or_cut():
    changes = [Change(10, "zoom", 1.5), Change(12, "zoom", 0.67), Change(20, "zoom", 1.2), Change(21, "game"), Change(26, "cut"), Change(50, "zoom", 1.3)]
    metrics = measure_picture(Picture(60.0, changes=changes))
    assert (metrics["zooms_per_minute"], metrics["zoom_scale"], metrics["zoom_seconds"]) == (3, 1.3, 6)
