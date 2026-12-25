"""Finished videos with known edits: a camera moves over detailed scenes, with a webcam in the lower left corner."""

import subprocess
from collections.abc import Callable, Iterator
from fractions import Fraction
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np

SIZE = 320, 180
WEBCAM = slice(-54, None), slice(None, 96)
Shot = tuple[float, int, str, float]  # seconds, scene, how it starts (cut, game or zoom) and zoom
REMOVED = 3.7  # seconds of footage that every cut leaves out


@lru_cache
def draw_scene(seed: int, width: int = 900, height: int = 600) -> np.ndarray:
    """Soft areas with sharp shapes. Real footage has as much detail, which is what zooms are found with."""
    chance = np.random.default_rng(seed)
    soft = cv2.resize(chance.random((16, 25, 3)).astype(np.float32) * 130, (width, height), interpolation=cv2.INTER_CUBIC)
    picture = np.clip(soft + chance.random(3) * 90, 0, 255).astype(np.uint8)
    for _ in range(width * height // 220):
        left, top, size = (int(chance.integers(0, limit)) for limit in (width, height, 30))
        color = tuple(int(value) for value in chance.integers(0, 255, 3))
        cv2.rectangle(picture, (left, top), (left + 4 + size, top + 4 + size // 2), color, -1)
    return picture


def _window(picture: np.ndarray, left: float, top: float, size: tuple[int, int], scale: float = 1.0) -> np.ndarray:
    matrix = np.float32([[1 / scale, 0, left], [0, 1 / scale, top]])
    return cv2.warpAffine(picture, matrix, size, flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP)


def _frames(shots: list[Shot], rate: Fraction, webcam: bool, effect: Callable | None) -> Iterator[np.ndarray]:
    number, end, skipped = 0, 0.0, 0.0
    width, height = SIZE
    for seconds, scene, start, zoom in shots:
        end += seconds
        skipped += REMOVED if start == "cut" else 0
        while number < round(end * rate):
            now = float(number / rate)
            moment = now + skipped
            frame = _window(draw_scene(scene), 280 + 200 * np.sin(moment / 5), 200 + 150 * np.sin(moment / 7), SIZE)
            if webcam:
                left, top = 32 + 14 * np.sin(moment * 2.1) + 5 * np.sin(moment * 5.3), 12 + 4 * np.sin(moment * 3.1)
                frame[WEBCAM] = draw_scene(999, 96, 54)
                cv2.ellipse(frame[WEBCAM], (round(left + 16), round(top + 20)), (13, 18), 0, 0, 360, (120, 160, 220), -1)
            frame = _window(frame, width * (1 - 1 / zoom) / 2, height * (1 - 1 / zoom) / 2, SIZE, zoom)
            yield effect(now, frame) if effect else frame
            number += 1


def write_video(
    path: Path, shots: list[Shot], *, rate: str = "30", webcam: bool = False, effect: Callable | None = None, output: tuple[str, ...] = (),
) -> Path:
    command = [
        "ffmpeg", "-v", "error", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", "{}x{}".format(*SIZE), "-r", rate, "-i", "-",
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "18", "-pix_fmt", "yuv420p", *output, str(path),
    ]
    with subprocess.Popen(command, stdin=subprocess.PIPE) as process:
        for frame in _frames(shots, Fraction(rate), webcam, effect):
            process.stdin.write(frame.tobytes())
    assert process.returncode == 0
    return path
