"""Which videos are held out. Training and evaluation have to agree on it."""

from math import ceil
from pathlib import Path

from roughcut.schemas.training import TrainedVideos

HELD_OUT = 0.2  # share of the videos
TRAINED_VIDEOS = "trained_videos.json"


def held_out(recorded: dict[str, int]) -> set[str]:
    """The newest videos, at least one. Whole videos, because parts of one video resemble each other."""
    newest = sorted(recorded, key=lambda video: (recorded[video], video), reverse=True)
    return set(newest[:ceil(len(newest) * HELD_OUT)])


def trained_videos(folder: Path) -> set[str]:
    """Videos that any run in the training folder learned from."""
    return {video for path in folder.glob(f"runs/*/{TRAINED_VIDEOS}") for video in TrainedVideos.load(path).videos}
