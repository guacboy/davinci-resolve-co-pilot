"""The edit plan every planner writes and the builder executes."""

from typing import Literal

from pydantic import Field

from roughcut.schemas.base import Record, StoredRecord
from roughcut.schemas.recording import Recording


class Planner(Record):
    name: str
    model: str | None = None  # the language model, when one made the plan


class Keep(Record):
    """A source range in seconds. The validator checks it against the recording."""

    recording: str
    start: float
    end: float
    reason: str = Field(pattern=r"^[a-z_]{1,24}$")


class EditPlan(StoredRecord):
    schema_version: Literal[1] = 1
    video_id: str
    planner: Planner
    style_guide_version: str | None = None
    recordings: list[Recording] = []  # the files the plan was made for, without them it cannot be built
    keep: list[Keep]
