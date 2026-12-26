"""How the finished edit differs from the plan it started from. For metrics and the director, never for labels."""

from typing import Literal

from roughcut.schemas.base import Record, StoredRecord


class Change(Record):
    """A range in source seconds with the words spoken in it."""

    recording: str
    start: float
    end: float
    text: str


class SoundChange(Record):
    """What happened to a sound effect. Moments are source seconds."""

    change: Literal["kept", "moved", "replaced", "removed", "added"]
    file: str
    planned_file: str | None = None  # only when it was replaced
    recording: str | None = None
    at: float | None = None
    planned_at: float | None = None
    moved_by: float | None = None  # seconds on the timeline


class ScriptResult(Record):
    id: str  # block of the voiceover, or intro
    recorded: bool
    rewritten: float | None = None  # share of the words that differ from the script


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
    sound_counts: dict[str, int] = {}  # by change
    sounds: list[SoundChange] = []  # without the kept ones
    scripts: list[ScriptResult] = []
    unscripted_voiceovers: int = 0
    suggestions: list[str] = []  # for the style guide, the user decides
