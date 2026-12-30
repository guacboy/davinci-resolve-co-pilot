"""Loudness of the mic, kept next to the index. Decoding hours of audio again would make the director wait."""

import os
import tempfile
from pathlib import Path

import numpy as np

from roughcut.ingest.loudness import measure_levels
from roughcut.media.audio import decode_tracks
from roughcut.schemas.recording import Recording


def mic_levels(recording: Recording, workspace: Path) -> np.ndarray:
    """Loudness of every 10 ms. Videos from before this file existed are decoded once more."""
    path = _path(recording, workspace)
    try:
        with np.load(path) as saved:
            if saved["stamp"].tolist() == _stamp(recording):
                return saved["levels"].astype(np.float32)
    except Exception:  # missing, or damaged in one of many ways that numpy, zipfile and zlib report differently
        pass
    workspace.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=workspace) as folder:
        mic, _ = decode_tracks(recording, Path(folder))
    levels = measure_levels(mic, recording.duration)
    save_levels(levels, recording, workspace)
    return levels


def save_levels(levels: np.ndarray, recording: Recording, workspace: Path) -> None:
    path = _path(recording, workspace)
    path.parent.mkdir(parents=True, exist_ok=True)
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    with partial.open("wb") as file:
        np.savez_compressed(file, levels=levels.astype(np.float16), stamp=np.array(_stamp(recording), dtype=np.int64))
    os.replace(partial, path)


def _path(recording: Recording, workspace: Path) -> Path:
    return workspace / "levels" / f"{recording.path.name}.npz"


def _stamp(recording: Recording) -> list[int]:
    return [recording.file_size or 0, recording.modified_ns or 0]
