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
        frames = list(pool.map(_read, moments))
    if all(frame is None for frame in frames):
        raise RecordingError(f"no picture could be read from {moments[0].path.name}")
    tiles = [_with_label(frame, moment.label) for frame, moment in zip(frames, moments)]
    tiles += [np.zeros_like(tiles[0])] * (-len(tiles) % COLUMNS)
    picture = np.vstack([np.hstack(tiles[first:first + COLUMNS]) for first in range(0, len(tiles), COLUMNS)])
    for quality in QUALITIES:
        jpeg = cv2.imencode(".jpg", picture, [cv2.IMWRITE_JPEG_QUALITY, quality])[1].tobytes()
        if len(jpeg) <= LARGEST:
            break
    return Sheet(text, jpeg, picture.shape[0] * picture.shape[1] // PIXELS_PER_TOKEN)


def _read(moment: Moment) -> np.ndarray | None:
    command = [
        "ffmpeg", "-v", "error", "-ss", f"{moment.at:.3f}", "-i", str(moment.path), "-map", "0:v:0", "-frames:v", "1",
        "-vf", f"scale={WIDTH}:{HEIGHT}:force_original_aspect_ratio=decrease,pad={WIDTH}:{HEIGHT}:-1:-1", "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL)
    if len(result.stdout) != WIDTH * HEIGHT * 3:
        return None
    return np.frombuffer(result.stdout, np.uint8).reshape(HEIGHT, WIDTH, 3)


def _with_label(frame: np.ndarray | None, label: str) -> np.ndarray:
    tile = np.zeros((HEIGHT + LABEL_HEIGHT, WIDTH, 3), np.uint8)
    if frame is not None:
        tile[:HEIGHT] = frame
    text = label if frame is not None else f"{label} (no picture)"
    cv2.putText(tile, text, (4, HEIGHT + 16), cv2.FONT_HERSHEY_SIMPLEX, 0.5, (255, 255, 255), 1, cv2.LINE_AA)
    return tile
