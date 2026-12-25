"""Find large changes of the picture, such as a menu or a new map. They are good places to start a chapter."""

import subprocess

import numpy as np

from roughcut.schemas.recording import Recording

STEP_SECONDS = 2  # OBS writes a full picture every few seconds, and reading only those is fast
WIDTH, HEIGHT = 32, 18
MIN_STEPS_APART = 5


def find_scene_changes(recording: Recording) -> list[float]:
    """Seconds of each change, accurate to a few seconds. A picture that cannot be read only costs the hints."""
    # Slow to load, and only this command needs it.
    from scenedetect import FrameTimecode
    from scenedetect.detectors import AdaptiveDetector

    command = [
        "ffmpeg", "-v", "error", "-skip_frame", "nokey", "-i", str(recording.path), "-map", "0:v:0",
        "-vf", f"fps=1/{STEP_SECONDS}:start_time=0,scale={WIDTH}:{HEIGHT}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-",
    ]
    result = subprocess.run(command, capture_output=True)
    size = WIDTH * HEIGHT * 3
    count = len(result.stdout) // size
    if not count:
        print(f"  warning: no picture could be read from {recording.path.name}, so chapters ignore scene changes", flush=True)
        return []
    frames = np.frombuffer(result.stdout[:count * size], np.uint8).reshape(count, HEIGHT, WIDTH, 3)
    detector = AdaptiveDetector(min_scene_len=MIN_STEPS_APART)
    rate = 1 / STEP_SECONDS
    changes = []
    for number, frame in enumerate(frames):
        changes += [found.frame_num for found in detector.process_frame(FrameTimecode(number, rate), frame)]
    return [float(number * STEP_SECONDS) for number in changes if number * STEP_SECONDS < recording.duration]
