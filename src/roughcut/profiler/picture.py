"""Find cuts and zooms in the picture of a finished video.

PySceneDetect proposes sudden changes. Each one is then compared with the frames around it, because
flashes, zooms and scene changes inside a game are sudden changes too.
"""

import subprocess
from collections import deque
from collections.abc import Iterator
from dataclasses import dataclass, field
from fractions import Fraction
from math import ceil
from pathlib import Path
from typing import Literal

import cv2
import numpy as np
from scenedetect import FrameTimecode
from scenedetect.detectors import AdaptiveDetector

from roughcut.errors import ProfileError

# Videos are read at 24 to 30 frames per second, so limits in frames mean about the same for all of them.
HIGHEST_RATE = 30
WIDTH, HEIGHT = 480, 270

# On larger frames, or with the usual threshold of 3, a moving game camera hides most cuts.
DETECTOR_SIZE = (32, 18)
DETECTOR_THRESHOLD = 1.7
DETECTOR_MIN_CHANGE = 2.0  # a cut in a dark game changes only a small part of the picture

# A 24 fps source in a 30 fps video repeats every fifth frame. The step after a repeat would look sudden.
REPEAT = 0.2  # share of the usual change between two frames
MAX_REPEATS = 2  # in a row. After that, the picture really stands still.
STRONG = 2.6  # times the usual change. Weaker ones can be a camera that moves on after a missing frame.
CAMERA_STEP = 0.5  # pixels
SMALLEST_CHANGE = 10.0  # average brightness difference where the picture is not black. Compression can cause less.
SMALLEST_JUMP = 4.0  # enough when it is also many times the usual change, as with a person in a still room
SUDDEN = 5.0  # times the usual change
STANDS_OUT = 1.5  # times the second largest change nearby. An animated title moves in many steps, a caption or cut is one.
CARRIES_ON = 1.4  # times the usual change of a typical tile. In an edit nearly every moving tile changes more.
MOVING = 1.0  # average change per frame of a tile that moves
MIN_MOVING = 6  # tiles. With fewer, all tiles are compared.

BEFORE, AFTER = 10, 14  # frames kept around a change
SETTLED = 6  # frames after a change until a fast zoom has ended
SHORTEST_SHOT = 3  # frames. Changes that are closer together count once.

FLASH = 7  # frames. A picture that returns this soon was a flash.
SAME_PICTURE = 0.4  # share of the difference at the change
SMALLEST_FLASH = 20.0  # average brightness difference

DARK = 32  # brightness from 0 to 255
LIT = 0.002  # share of the picture that is brighter. Less is black, a dark scene has more.
FADE = 15  # frames before and after black that belong to the fade

SMALLEST_ZOOM = 1.06
LARGEST_ZOOM = 5.0
MIN_MATCHES = 25
MIN_MATCH_SHARE = 0.25

SAMPLE_SECONDS = 2  # between the frames that show where the webcam is
MIN_SAMPLES = 8
TILE = 15  # pixels
STEADY = 12.0  # usual brightness difference of an area that stays the same over the video
SMALLEST_WEBCAM, LARGEST_WEBCAM = 0.015, 0.35  # share of the picture
EVIDENCE = 3  # pixels per value that is kept of each sudden change, a divisor of TILE
WEBCAM_FILL = 0.6  # share of its bounding box
WEBCAM_MOVES = 0.3  # average change per frame, a logo or status bar has less
JUMP = 2.5  # times the usual change
STILL = 0.25  # added to the usual change, because compression alone changes a webcam that hardly moves

Kind = Literal["cut", "zoom", "flash", "game", "popup"]


@dataclass(frozen=True)
class Change:
    seconds: float
    kind: Kind
    scale: float = 1.0  # above 1 when the picture gets larger


@dataclass(frozen=True)
class _Suspect:
    """A sudden change that is an edit unless the webcam plays on. Both are changes per frame in a smaller picture."""

    seconds: float
    partial: bool  # most of the picture carries on, as when an image pops up
    now: np.ndarray
    usual: np.ndarray


@dataclass
class Picture:
    duration: float
    webcam_found: bool = False
    changes: list[Change] = field(default_factory=list)

    def times(self, *kinds: Kind) -> list[float]:
        return [change.seconds for change in self.changes if change.kind in kinds]


def read_picture(path: Path, video_rate: Fraction) -> Picture:
    # Every frame, or every second or third and so on, because uneven steps look like sudden changes.
    step = ceil(video_rate / HIGHEST_RATE)
    rate = video_rate / step
    detector = AdaptiveDetector(DETECTOR_THRESHOLD, min_scene_len=1, min_content_val=DETECTOR_MIN_CHANGE)
    frames: deque[tuple[int, np.ndarray]] = deque(maxlen=BEFORE + AFTER + 1)
    waiting: list[int] = []
    changes: list[Change | _Suspect] = []
    samples: list[np.ndarray] = []
    dark: list[int] = []
    steps: dict[int, float] = {}  # change since the frame before, without repeated frames
    last_small, repeats, count = None, 0, 0

    def judge(until: int) -> None:
        while waiting and waiting[0] <= until:
            position = waiting.pop(0)
            around = {number: frame for number, frame in frames if abs(number - position) <= AFTER}
            found = _judge(around, position, rate, steps)
            if found:
                changes.append(found)

    for count, frame in enumerate(_frames(path, rate, step), start=1):
        number = count - 1
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
        frames.append((number, gray))
        if number % (SAMPLE_SECONDS * round(rate)) == 0:
            samples.append(gray)
        if np.count_nonzero(gray > DARK) < LIT * gray.size:
            dark.append(number)
        small = cv2.resize(frame, DETECTOR_SIZE, interpolation=cv2.INTER_AREA)
        change = _difference(last_small, small) if last_small is not None else 0.0
        usual = np.median([steps[near] for near in range(number - BEFORE, number) if near in steps] or [0.0])
        repeats = repeats + 1 if number and change <= REPEAT * usual else 0
        if 0 < repeats <= MAX_REPEATS:
            judge(number - AFTER)
            continue
        last_small, steps[number] = small, change
        waiting += [found.frame_num for found in detector.process_frame(FrameTimecode(number, float(rate)), small)]
        judge(number - AFTER)
    if not count:
        raise ProfileError(f"{path.name}: has no readable picture")
    judge(count)
    webcam = _find_webcam(samples, [change for change in changes if isinstance(change, _Suspect)])
    judged = [_judge_webcam(change, webcam) if isinstance(change, _Suspect) else change for change in changes]
    return Picture(float(count / rate), webcam is not None, _clean_up(judged, _runs(dark), count, float(rate)))


def _frames(path: Path, rate: Fraction, step: int) -> Iterator[np.ndarray]:
    # Moves frames away from the middle between two steps, where stored times that were rounded decide.
    shift = float(1 / (2 * step * rate)) if step % 2 == 0 else 0
    command = [
        "ffmpeg", "-v", "error", "-i", str(path), "-map", "0:v:0",
        "-vf", f"setpts=PTS-{shift:.6f}/TB,fps={rate}:start_time=0,scale={WIDTH}:{HEIGHT}:flags=area", "-pix_fmt", "bgr24", "-f", "rawvideo", "-",
    ]
    size = WIDTH * HEIGHT * 3
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, bufsize=size * 8) as process:
        try:
            while len(data := process.stdout.read(size)) == size:
                yield np.frombuffer(data, dtype=np.uint8).reshape(HEIGHT, WIDTH, 3)
        finally:
            process.kill()


def _judge(frames: dict[int, np.ndarray], position: int, rate: Fraction, steps: dict[int, float]) -> Change | _Suspect | None:
    """Steps hold the change of every frame that is no repeat. None when hardly anything changed or only the camera moved."""
    seconds = float(position / rate)
    if position - 1 not in frames or position not in frames:
        return Change(seconds, "cut")
    lit = cv2.max(frames[position - 1], frames[position]) > DARK
    near = [number for number in frames if number - 1 in frames and number in steps and 2 <= abs(number - position) <= 8]
    usual_step = np.median([steps[number] for number in near] or [0.0])
    second_step = sorted([0.0, 0.0, *(steps[number] for number in near)])[-2]
    sudden = steps[position] > max(SUDDEN * usual_step, STANDS_OUT * second_step)
    size = cv2.absdiff(frames[position - 1], frames[position])[lit].mean() if lit.any() else 0.0
    if size < (SMALLEST_JUMP if sudden else SMALLEST_CHANGE):
        return None
    if size > SMALLEST_FLASH and _is_flash(frames, position):
        return Change(seconds, "flash")
    same = False
    for later in (position, position + SETTLED):
        scale, moved = _same_scene(frames[position - 1], frames[later]) if later in frames else (0.0, 0.0)
        if scale and SMALLEST_ZOOM <= max(scale, 1 / scale) <= LARGEST_ZOOM:
            return Change(seconds, "zoom", round(scale, 2))
        same = same or bool(later == position and scale)
        if later == position and scale and steps[position] < STRONG * usual_step and moved >= CAMERA_STEP:
            return None
    if not near:
        return Change(seconds, "cut")
    usual = np.mean([_evidence(frames, number) for number in near], axis=0).astype(np.float16)
    now = _evidence(frames, position)
    return _Suspect(seconds, same and _is_partial(now, usual, lit), now, usual)


def _is_partial(now: np.ndarray, usual: np.ndarray, lit: np.ndarray) -> bool:
    """A popup leaves the moving parts of the picture alone. A jump cut changes them, even in front of a still room.

    Tiles that stay black say nothing, so they are left out.
    """
    now, usual, lit = (
        cv2.resize(values.astype(np.float32), (WIDTH // TILE, HEIGHT // TILE), interpolation=cv2.INTER_AREA) for values in (now, usual, lit)
    )
    seen = lit > 0.2
    if (seen & (usual > MOVING)).sum() >= MIN_MOVING:
        seen &= usual > MOVING
    # Half a brightness level keeps still tiles from having a ratio of any size.
    return bool(seen.any() and np.median((now[seen] + 0.5) / (usual[seen] + 0.5)) < CARRIES_ON)


def _evidence(frames: dict[int, np.ndarray], number: int) -> np.ndarray:
    change = cv2.absdiff(frames[number - 1], frames[number]).astype(np.float32)
    return cv2.resize(change, (WIDTH // EVIDENCE, HEIGHT // EVIDENCE), interpolation=cv2.INTER_AREA).astype(np.float16)


def _difference(first: np.ndarray, second: np.ndarray) -> float:
    return float(cv2.absdiff(first, second).mean())


def _is_flash(frames: dict[int, np.ndarray], position: int) -> bool:
    """True at the start of a flash, where the old picture comes back, and at its end."""
    old, new = frames[position - 1], frames[position]
    limit = SAME_PICTURE * _difference(old, new)
    return any(
        (position + step in frames and _difference(old, frames[position + step]) < limit)
        or (position - 1 - step in frames and _difference(new, frames[position - 1 - step]) < limit)
        for step in range(1, FLASH + 1)
    )


def _same_scene(old: np.ndarray, new: np.ndarray) -> tuple[float, float]:
    """How much larger the same picture is after the change, and by how many pixels it moved.

    Both are 0 when it shows something else.
    """
    finder = cv2.SIFT_create(800)
    old_points, old_marks = finder.detectAndCompute(old, None)
    new_points, new_marks = finder.detectAndCompute(new, None)
    if old_marks is None or new_marks is None or min(len(old_marks), len(new_marks)) < MIN_MATCHES:
        return 0.0, 0.0
    pairs = cv2.BFMatcher(cv2.NORM_L2).knnMatch(new_marks, old_marks, k=2)
    good = [pair[0] for pair in pairs if len(pair) == 2 and pair[0].distance < 0.75 * pair[1].distance]
    if len(good) < MIN_MATCHES:
        return 0.0, 0.0
    source = np.float32([old_points[match.trainIdx].pt for match in good])
    target = np.float32([new_points[match.queryIdx].pt for match in good])
    matrix, fits = cv2.estimateAffinePartial2D(source, target, method=cv2.RANSAC, ransacReprojThreshold=3)
    if matrix is None or fits.sum() < MIN_MATCHES or fits.mean() < MIN_MATCH_SHARE:
        return 0.0, 0.0
    scale, turn = float(np.hypot(matrix[0, 0], matrix[1, 0])), abs(float(np.arctan2(matrix[1, 0], matrix[0, 0])))
    moved = float(np.median(np.linalg.norm(target - source, axis=1)[fits.ravel() == 1]))
    return (scale, moved) if turn < 0.05 else (0.0, 0.0)


def _find_webcam(samples: list[np.ndarray], suspects: list[_Suspect]) -> tuple[slice, slice] | None:
    """The largest area that stays in place for the whole video and still moves a little."""
    if len(samples) < MIN_SAMPLES or not suspects:
        return None
    stack = np.stack(samples[:: ceil(len(samples) / 200)])
    typical = np.median(stack, axis=0)
    spread = np.median(np.abs(stack - typical), axis=0).astype(np.float32)
    tiles = cv2.resize(spread, (WIDTH // TILE, HEIGHT // TILE), interpolation=cv2.INTER_AREA)
    # Closing fills the hole that a moving head leaves, opening cuts off status bars that touch the webcam.
    # The border of zeros keeps a thin bar at the edge of the video from growing into it.
    block = np.ones((3, 3), np.uint8)
    steady = cv2.morphologyEx(np.pad((tiles < STEADY).astype(np.uint8), 1), cv2.MORPH_CLOSE, block, borderType=cv2.BORDER_CONSTANT, borderValue=0)
    steady = cv2.morphologyEx(steady[1:-1, 1:-1], cv2.MORPH_OPEN, block)
    count, _, boxes, _ = cv2.connectedComponentsWithStats(steady, connectivity=4)
    usual = np.median([suspect.usual for suspect in suspects], axis=0)
    found = []
    for left, top, width, height, area in boxes[1:count]:
        place = _inside(top, height, tiles.shape[0]), _inside(left, width, tiles.shape[1])
        share = width * height / tiles.size
        if SMALLEST_WEBCAM <= share <= LARGEST_WEBCAM and area >= WEBCAM_FILL * width * height and usual[place].mean() > WEBCAM_MOVES:
            found.append((area, place))
    return max(found, key=lambda entry: entry[0])[1] if found else None


def _inside(first: int, size: int, end: int) -> slice:
    """Without the tiles at the edge, which can contain a strip of the game, unless it is the edge of the video."""
    cells = TILE // EVIDENCE
    return slice((first + (first > 0)) * cells, (first + size - (first + size < end)) * cells)


def _judge_webcam(suspect: _Suspect, webcam: tuple[slice, slice] | None) -> Change:
    """An edit makes the webcam jump together with the game. A new scene inside the game does not."""
    if not webcam:
        return Change(suspect.seconds, "popup" if suspect.partial else "cut")
    plays_on = suspect.now[webcam].mean() < JUMP * (suspect.usual[webcam].mean() + STILL)
    return Change(suspect.seconds, "game" if plays_on else "cut")


def _clean_up(changes: list[Change], black: list[tuple[int, int]], count: int, rate: float) -> list[Change]:
    """Count a passage through black once, and changes that are only a few frames apart once."""
    kept = list(changes)
    for start, end in black:
        low, high = (start - FADE) / rate, (end + FADE) / rate
        inside = [change for change in kept if low <= change.seconds <= high]
        if end - start <= FLASH and inside and all(change.kind == "flash" for change in inside):
            continue
        kept = [change for change in kept if change not in inside]
        if start > 0 and end < count:
            kept.append(Change(start / rate, "cut"))
    result: list[Change] = []
    for change in sorted(kept, key=lambda change: change.seconds):
        previous = result[-1] if result else None
        if previous and change.kind == previous.kind and round((change.seconds - previous.seconds) * rate) < SHORTEST_SHOT:
            continue
        result.append(change)
    return result


def _runs(numbers: list[int]) -> list[tuple[int, int]]:
    """Consecutive numbers as (first, one after the last)."""
    runs: list[list[int]] = []
    for number in numbers:
        if runs and runs[-1][1] == number:
            runs[-1][1] += 1
        else:
            runs.append([number, number + 1])
    return [(start, end) for start, end in runs]


def measure_picture(picture: Picture) -> dict:
    cuts, duration = picture.times("cut"), picture.duration
    edges = [0.0, *cuts, duration]
    shots = np.diff(edges)
    zooms = [change for change in picture.changes if change.kind == "zoom" and change.scale > 1]
    lengths = [_zoom_length(zoom, picture) for zoom in zooms]
    part = duration / 10
    return {
        "cuts_per_minute": round(len(cuts) / duration * 60, 2),
        "first_minute_cuts_per_minute": float(sum(cut < 60 for cut in cuts)) if duration >= 120 else None,
        "pacing": [round(sum(part * number <= cut < part * (number + 1) for cut in cuts) / part * 60, 2) for number in range(10)],
        "shot_seconds_short": round(float(np.percentile(shots, 10)), 2),
        "shot_seconds_median": round(float(np.median(shots)), 2),
        "shot_seconds_long": round(float(np.percentile(shots, 90)), 2),
        "zooms_per_minute": round(len(zooms) / duration * 60, 2),
        "zoom_scale": round(float(np.median([zoom.scale for zoom in zooms])), 2) if zooms else None,
        "zoom_seconds": round(float(np.median(lengths)), 2) if lengths else None,
    }


def _zoom_length(zoom: Change, picture: Picture) -> float:
    """Until the picture gets smaller again or the next cut."""
    ends = (
        change.seconds for change in picture.changes
        if change.seconds > zoom.seconds and (change.kind == "cut" or (change.kind == "zoom" and change.scale < 1))
    )
    return next(ends, picture.duration) - zoom.seconds
