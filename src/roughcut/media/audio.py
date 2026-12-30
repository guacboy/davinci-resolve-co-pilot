"""Decode the mic and game tracks for analysis."""

import subprocess
from pathlib import Path

import numpy as np

from roughcut.errors import RecordingError
from roughcut.schemas.recording import Recording

SAMPLE_RATE = 16000  # what Whisper expects


def decode_sound(path: Path, rate: int = SAMPLE_RATE, channels: int = 1) -> np.ndarray:
    """A sound file as 16-bit samples. With more than one channel, their samples take turns."""
    command = ["ffmpeg", "-v", "error", "-nostdin", "-i", str(path), "-map", "0:a:0", "-ac", str(channels), "-ar", str(rate), "-f", "s16le", "-"]
    result = subprocess.run(command, capture_output=True)
    if result.returncode:
        raise RecordingError(f"{path.name}: audio cannot be decoded\n{result.stderr.decode(errors='replace').strip()}")
    return np.frombuffer(result.stdout, dtype=np.int16)


def decode_tracks(recording: Recording, folder: Path) -> tuple[np.ndarray, np.ndarray]:
    """Return the mic and game tracks as 16-bit mono samples. The folder holds the raw audio meanwhile.

    One ffmpeg run writes both, so a large recording is read from disk once. The filter fills gaps and
    a late start with silence, which keeps sample positions equal to recording time.
    """
    outputs = {"0:a:1": folder / "mic.pcm", "0:a:2": folder / "game.pcm"}
    command = ["ffmpeg", "-v", "error", "-y", "-i", str(recording.path)]
    for track, output in outputs.items():
        command += ["-map", track, "-af", "aresample=async=1:first_pts=0", "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le", str(output)]
    result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RecordingError(f"{recording.path.name}: audio cannot be decoded\n{result.stderr.strip()}")
    for track, output in outputs.items():
        if not output.stat().st_size:
            raise RecordingError(f"{recording.path.name}: audio track {int(track[-1]) + 1} is empty")
    mic, game = (np.fromfile(output, dtype=np.int16) for output in outputs.values())
    return mic, game
