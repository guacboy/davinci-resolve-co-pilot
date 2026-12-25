"""How the finished edit differs from the plan it started from. For metrics and the director, never for labels."""

from typing import Literal

from roughcut.schemas.base import Record, StoredRecord


class Change(Record):
    """A range in source seconds with the words spoken in it."""

    recording: str
    start: float
    end: float
    text: str


class DiffReport(StoredRecord):
    schema_version: Literal[1] = 1
    video_id: str
    plan: str
    planner: str
    planner_model: str | None = None
    planned_seconds: float
    kept_seconds: float
    precision: float  # share of the planned footage that stayed
    recall: float  # share of the final footage that was planned
    f1: float
    removed_count: int
    restored_count: int
    removed: list[Change]  # planned, then cut by the user. Only the longest ones, in recording order
    restored: list[Change]  # cut by the planner, then brought back
    reordered: bool
    repeated_count: int
    added: dict[str, int]  # clips the user added, by kind
