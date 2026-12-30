"""Show moments of the recordings as one picture with many small frames."""

import subprocess
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

from roughcut.errors import RecordingError

COLUMNS, ROWS = 4, 5
WIDTH, HEIGHT = 390, 220  # of one frame. Four next to each other are about as wide as Claude reads a picture
LABEL_HEIGHT = 22
READERS = 6  # frames read at the same time
QUALITIES = (75, 50, 25)  # of the JPEG. The next one is used when the picture is too large
LARGEST = 700_000  # bytes. Claude Desktop refuses answers of more than about 1 MB, and sending adds a third
STILL_WIDTH, STILL_HEIGHT = 1280, 720
RULER = 30  # pixels around a still, with a mark for every 10 percent
PIXELS_PER_TOKEN = 750  # Anthropic's estimate for pictures


@dataclass(frozen=True)
class Moment:
    path: Path
    at: float  # seconds
    label: str


@dataclass(frozen=True)
class Sheet:
    text: str
    jpeg: bytes
    tokens: int


def make_sheet(moments: list[Moment], text: str) -> Sheet:
    """The frames from left to right and top to bottom, each with its label below."""
    with ThreadPoolExecutor(READERS) as pool:
        frames = list(pool.map(lambda moment: read_frame(moment.path, moment.at, WIDTH, HEIGHT), moments))
    if all(frame is None for frame in frames):
        raise RecordingError(f"no picture could be read from {moments[0].path.name}")
    tiles = [_with_label(frame, moment.label) for frame, moment in zip(frames, moments)]
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % COLUMNS)
    return _sheet(np.vstack([np.hstack(tiles[first:first + COLUMNS]) for first in range(0, len(tiles), COLUMNS)]), text)


def make_still(path: Path, at: float, text: str, shown: tuple[float, float, float, float] | None = None) -> Sheet:
    """One large frame. All of it with rulers in percent, or only the part that a zoom shows: left, top, width and height as shares."""
    frame = read_frame(path, at, STILL_WIDTH, STILL_HEIGHT, shown)
    if frame is None:
        raise RecordingError(f"no picture could be read from {path.name}")
    return _sheet(frame if shown else _with_rulers(frame), text)


def _sheet(picture: np.ndarray, text: str) -> Sheet:
    for quality in QUALITIES:
        jpeg = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()
        if len(jpeg) <= LARGEST:
            break
    return Sheet(text, jpeg, picture.shape[0] * picture.shape[1] // PIXELS_PER_TOKEN)


def read_frame(path: Path, at: float, width: int, height: int, shown: tuple[float, float, float, float] | None = None) -> np.ndarray | None:
    """One frame in this size, with black borders when its shape is another one. None when there is no picture."""
    crop = "crop=iw*{2:.5f}:ih*{3:.5f}:iw*{0:.5f}:ih*{1:.5f},".format(*shown) if shown else ""
    command = [
        "ffmpeg", "-v", "error", "-ss", f"{at:.3f}", "-i", str(path), "-map", "0:v:0", "-frames:v", "1",
        "-vf", f"{crop}scale={width}:{height}:force_original_aspect_ratio=decrease,pad={width}:{height}:-1:-1", "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)
    if len(result.stdout) != width * height * 3:
        return None
    return np.frombuffer(result.stdout, np.uint8).reshape(height, width, 3)


def _with_rulers(frame: np.ndarray) -> np.ndarray:
    height, width = frame.shape[:2]
    picture = cv2.copyMakeBorder(frame, RULER, RULER, RULER, RULER, cv2.BORDER_CONSTANT)
    white = (255, 255, 255)
    for percent in range(0, 101, 5):
        x, y = RULER + width * percent // 100, RULER + height * percent // 100
        size = 10 if percent % 10 == 0 else 5
        for start, end in (
            ((x, RULER - size), (x, RULER)), ((x, RULER + height), (x, RULER + height + size)),
            ((RULER - size, y), (RULER, y)), ((RULER + width, y), (RULER + width + size, y)),
        ):
            cv2.line(picture, start, end, white, 2)
        if percent % 10 == 0:
            for place in ((x - 8, 14), (x - 8, height + 2 * RULER - 4), (0, y + 4), (width + RULER + 11, y + 4)):
                cv2.putText(picture, str(percent), place, cv2.FONT_HERSHEY_SIMPLEX, 0.4, white, 1, cv2.LINE_AA)
    return picture


def _with_label(frame: np.ndarray | None, label: str) -> np.ndarray:
    tile = np.zeros((HEIGHT + LABEL_HEIGHT, WIDTH, 3), np.uint8)
    if frame is not None:
        tile[:HEIGHT] = frame
    text = label if frame is not None else f"{label} (no picture)"
    cv2.putText(tile, text, (4, HEIGHT + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    return tile
