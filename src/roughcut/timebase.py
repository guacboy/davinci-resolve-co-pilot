"""The only place where seconds become frames."""

from fractions import Fraction
from math import floor

STANDARD_RATES = tuple(
    Fraction(rate) for rate in ("24000/1001", "24", "25", "30000/1001", "30", "48", "50", "60000/1001", "60", "120")
)
SNAP_TOLERANCE = 0.01


def seconds_to_frame(seconds: float, rate: Fraction) -> int:
    """Round to the nearest frame. Halves round up."""
    return floor(Fraction(seconds) * rate + Fraction(1, 2))


def frame_to_seconds(frame: int, rate: Fraction) -> float:
    return float(frame / rate)


def snap_rate(rate: Fraction) -> Fraction:
    """Undo container rounding: .mkv files store 59.94 as 19001/317."""
    nearest = min(STANDARD_RATES, key=lambda standard: abs(standard - rate))
    return nearest if abs(nearest - rate) < SNAP_TOLERANCE else rate


def rate_name(rate: Fraction) -> str:
    """The way Resolve writes a rate: 60, 59.94, 23.976."""
    return f"{float(rate):.3f}".rstrip("0").rstrip(".")
