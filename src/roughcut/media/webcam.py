"""Find where the webcam sits in the recordings, for the user to check."""

from concurrent.futures import ThreadPoolExecutor
from math import inf
from pathlib import Path

import cv2
import numpy as np

from roughcut.media.frames import READERS, read_frame
from roughcut.schemas.recording import Recording

WIDTH, HEIGHT = 960, 540
SAMPLES = 60  # frames spread over all recordings
STEADY = (8.0, 10.0, 13.0, 16.0, 20.0, 25.0)  # usual brightness difference of an area that stays in place. It depends on the light and the game
HOLE = 25  # pixels. Moving hair leaves holes in the webcam
THIN = 41  # pixels. Status bars and texts of the game are thinner
SMALLEST, LARGEST = 0.015, 0.35  # share of the picture
NARROWEST, WIDEST = 0.5, 2.5  # width divided by height. An inventory bar is wider
FILL = 0.7  # share of its bounding box
SEARCH, STRIP = 14, 3  # pixels around a rough edge, and on each side of a possible one
CLEAR = 6.0  # difference between both sides of a real edge

Area = tuple[int, int, int, int]  # left, top, right and bottom


def find_webcam(recordings: list[Recording]) -> list[float] | None:
    """Left, top, right and bottom in percent. None when no area stays in place."""
    total = sum(recording.duration for recording in recordings)
    wanted = []
    for recording in recordings:
        count = max(round(SAMPLES * recording.duration / total), 1)
        wanted += [(recording.path, recording.duration * (number + 0.5) / count) for number in range(count)]
    with ThreadPoolExecutor(READERS) as pool:
        frames = [frame for frame in pool.map(lambda item: read_frame(*item, WIDTH, HEIGHT), wanted) if frame is not None]
    if len(frames) < SAMPLES / 4:
        return None
    stack = np.stack([cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY) for frame in frames])
    spread = np.median(np.abs(stack - np.median(stack, axis=0)), axis=0).astype(np.float32)
    found = [_fit(spread, area) for limit in STEADY for area in _steady_areas(spread, limit)]
    if not found:
        return None
    _, (left, top, right, bottom) = max(found)
    return [round(place * 100 / size, 1) for place, size in ((left, WIDTH), (top, HEIGHT), (right, WIDTH), (bottom, HEIGHT))]


def _steady_areas(spread: np.ndarray, limit: float) -> list[Area]:
    """Areas with the shape of a webcam that look the same most of the time."""
    # The border keeps a bar at the edge of the picture from growing into it.
    steady = np.pad((cv2.blur(spread, (5, 5)) < limit).astype(np.uint8), HOLE)
    steady = cv2.morphologyEx(steady, cv2.MORPH_OPEN, np.ones((5, 5), np.uint8))
    steady = cv2.morphologyEx(steady, cv2.MORPH_CLOSE, np.ones((HOLE, HOLE), np.uint8))[HOLE:-HOLE, HOLE:-HOLE]
    steady = cv2.morphologyEx(np.pad(steady, THIN), cv2.MORPH_OPEN, np.ones((THIN, THIN), np.uint8))[THIN:-THIN, THIN:-THIN]
    count, _, boxes, _ = cv2.connectedComponentsWithStats(steady, connectivity=4)
    return [
        (left, top, left + width, top + height) for left, top, width, height, area in boxes[1:count].tolist()
        if SMALLEST <= width * height / steady.size <= LARGEST and NARROWEST <= width / height <= WIDEST and area >= FILL * width * height
    ]


def _fit(spread: np.ndarray, area: Area) -> tuple[float, Area]:
    """Move the edges to where the still webcam meets the changing game, and say how clear the least clear one is."""
    left, top, right, bottom = area
    rows, columns = spread[top:bottom].mean(axis=0), spread[:, left:right].mean(axis=1)
    edges = [_edge(rows, left, 1), _edge(columns, top, 1), _edge(rows, right, -1), _edge(columns, bottom, -1)]
    return min(step for step, _ in edges), tuple(place for _, place in edges)


def _edge(profile: np.ndarray, rough: int, sign: int) -> tuple[float, int]:
    """How clear an edge is, and its place. The sign is 1 for the left and top edge and -1 for the others."""
    places = range(max(rough - SEARCH, STRIP), min(rough + SEARCH, len(profile) - STRIP) + 1)
    steps = [(float(sign * (profile[place - STRIP:place].mean() - profile[place:place + STRIP].mean())), place) for place in places]
    step, place = max(steps, default=(0.0, rough))
    if step < CLEAR and min(rough, len(profile) - rough) <= SEARCH:
        return inf, 0 if sign > 0 else len(profile)  # the webcam goes up to the edge of the picture
    return step, place


def draw_webcam(recordings: list[Recording], box: list[float], path: Path) -> bool:
    """Save a still with the box drawn on it. False when no picture can be read."""
    recording = max(recordings, key=lambda item: item.duration)
    frame = read_frame(recording.path, recording.duration / 2, WIDTH, HEIGHT)
    if frame is None:
        return False
    picture = frame.copy()
    left, top, right, bottom = (round(edge * size / 100) for edge, size in zip(box, (WIDTH, HEIGHT) * 2))
    cv2.rectangle(picture, (left, top), (right - 1, bottom - 1), (0, 255, 255), 2)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(cv2.imencode(".jpg", picture)[1].tobytes())
    return True
