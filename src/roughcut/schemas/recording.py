"""One source recording."""

from fractions import Fraction
from pathlib import Path
from typing import Annotated

from pydantic import AfterValidator, Field

from roughcut.schemas.base import Record
from roughcut.timebase import rate_name


def _positive(rate: Fraction) -> Fraction:
    if rate <= 0:
        raise ValueError("must be positive")
    return rate


class Recording(Record):
    id: str = Field(pattern=r"^rec\d{2,}$")
    path: Path
    frame_rate: Annotated[Fraction, AfterValidator(_positive)]
    frame_count: int = Field(gt=0)
    duration: float = Field(gt=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    variable_rate: bool = False
    # Size and time of change tell a replaced file from the one that was measured.
    file_size: int | None = None
    modified_ns: int | None = None

    @property
    def rate_name(self) -> str:
        return rate_name(self.frame_rate)
