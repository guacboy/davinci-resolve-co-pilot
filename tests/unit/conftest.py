"""Fixtures shared by the unit tests."""

from fractions import Fraction
from pathlib import Path

import pytest

from roughcut.schemas.recording import Recording


@pytest.fixture
def new_recording():
    """Build a Recording without a file behind it."""
    def build(number: int = 1, frames: int = 600, rate: str = "60", path: str | None = None) -> Recording:
        return Recording(
            id=f"rec{number:02d}", path=Path(path or f"C:/Raw/clip {number}.mkv"), frame_rate=Fraction(rate),
            frame_count=frames, duration=float(frames / Fraction(rate)), width=1920, height=1080,
        )

    return build
