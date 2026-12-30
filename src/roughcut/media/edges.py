"""Fit a box exactly around a line of text or an item, so a highlight shows nothing of what is around it."""

import subprocess
from collections.abc import Iterator
from pathlib import Path

import numpy as np

from roughcut.schemas.base import Box
from roughcut.schemas.recording import Recording

SEARCH = 0.015  # share of the height of the picture that an edge can be away from the given one
SIDEWAYS = 2  # times further that a left or right edge can be away, because numbers change the width
BESIDE = 0.3  # of the width of the box, where a longer or shorter line above or below shows the edge
CLEAR = 10  # difference in brightness between both sides of an edge
WHOLE = 0.85  # share of the height that a left or right edge has to be seen on. Letters are shorter
GONE = 0.5  # share of the height below which the usual edge is no longer there
PART_BYTES = 4_000_000  # of the picture that is held in memory at once. Comparing takes about ten times as much
STEADY_FRAMES = 3  # a new width counts when it stays this long

Boxes = tuple[tuple[float, Box], ...]


def fit_box(recording: Recording, start: float, end: float, box: Box) -> Boxes:
    """The box from each second on. Where no edge is found, the given one stays."""
    width, height = recording.width, recording.height
    left, top, right, bottom = (round(edge / 100 * size) for edge, size in zip(box, (width, height, width, height)))
    reach = max(round(SEARCH * height), 1)
    beside = SIDEWAYS * reach + round(BESIDE * (right - left))
    first_x, first_y = max(left - beside, 0), max(top - reach - 1, 0)
    last_x, last_y = min(right + beside, width), min(bottom + reach + 1, height)
    area = first_x, first_y, last_x, last_y
    left, right, top, bottom = left - first_x, right - first_x, top - first_y, bottom - first_y

    # By frame and row, how many pixels next to each other differ from the ones above them.
    runs = [_longest_run(row) for frames in _read(recording.path, start, end, area) for row in _edges(frames, axis=1)]
    if not runs:
        return ((start, box),)
    least = bottom - top
    top, bottom = (_best(np.mean(runs, axis=0), place, reach, least) for place in (top, bottom))
    if bottom <= top:
        return ((start, box),)
    # By frame and column, how much of the height differs from the column before.
    sides = np.concatenate([_edges(frames[:, top:bottom], axis=2).mean(axis=1, dtype=np.float32) for frames in _read(recording.path, start, end, area)])
    whole = sides.mean(axis=0)
    left, usual = (_best(whole, place, SIDEWAYS * reach, WHOLE) for place in (left, right))

    found, count = [], len(sides)
    # A box can end with the picture, where there is no edge to see.
    places = [usual if usual == len(side) or side[usual] >= GONE else _best(side, usual, SIDEWAYS * reach, WHOLE) for side in sides]
    for number, place in enumerate(places):
        is_new = not found or place != found[-1][1]
        if is_new and place > left and (number == 0 or places[number:number + STEADY_FRAMES] == [place] * STEADY_FRAMES):
            found.append((number, place))
    return tuple(
        (start + number * (end - start) / count, [
            100 * (left + first_x) / width, 100 * (top + first_y) / height, 100 * (place + first_x) / width, 100 * (bottom + first_y) / height,
        ])
        for number, place in found
    ) or ((start, box),)


def _read(path: Path, start: float, end: float, area: tuple[int, int, int, int]) -> Iterator[np.ndarray]:
    """This part of all frames, some frames at a time, by frame, row, column and color. Nothing when it cannot be read."""
    left, top, right, bottom = area
    command = [
        "ffmpeg", "-v", "error", "-ss", f"{start:.4f}", "-t", f"{end - start:.4f}", "-i", str(path), "-map", "0:v:0",
        "-vf", f"format=bgr24,crop={right - left}:{bottom - top}:{left}:{top}:exact=1", "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    size = (right - left) * (bottom - top) * 3
    with subprocess.Popen(command, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, stdin=subprocess.DEVNULL) as reader:
        while data := reader.stdout.read(size * max(PART_BYTES // size, 1)):
            count = len(data) // size
            if count:
                yield np.frombuffer(data, np.uint8, count * size).reshape(count, bottom - top, right - left, 3)


def _edges(frames: np.ndarray, axis: int) -> np.ndarray:
    """Whether each pixel differs clearly from the one before it. The first one never does."""
    values = frames.astype(np.int16)
    before = np.concatenate([values.take([0], axis), values.take(range(values.shape[axis] - 1), axis)], axis)
    return np.abs(values - before).max(axis=3) >= CLEAR


def _longest_run(rows: np.ndarray) -> np.ndarray:
    """The most pixels next to each other that are set, for every row."""
    longest = current = np.zeros(len(rows), dtype=np.int32)
    for column in rows.T:
        current = (current + 1) * column
        longest = np.maximum(longest, current)
    return longest


def _best(strength: np.ndarray, place: int, reach: int, least: float) -> int:
    """The clearest edge near this place, or the place itself when none is clear enough."""
    near = [number for number in range(max(place - reach, 0), min(place + reach, len(strength) - 1) + 1) if strength[number] >= least]
    return max(near, key=lambda number: (strength[number], -abs(number - place)), default=place)
