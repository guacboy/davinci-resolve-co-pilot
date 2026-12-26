"""Which videos are held out. Training and evaluation have to agree on it."""

from math import ceil

HELD_OUT = 0.2  # share of the videos


def held_out(recorded: dict[str, int]) -> set[str]:
    """The newest videos, at least one. Whole videos, because parts of one video resemble each other."""
    newest = sorted(recorded, key=lambda video: (recorded[video], video), reverse=True)
    return set(newest[:ceil(len(newest) * HELD_OUT)])
