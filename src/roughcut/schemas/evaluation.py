"""How well plans match the finished edits."""

from typing import Literal, Self

from roughcut.schemas.base import Record, StoredRecord


class Agreement(Record):
    """None when there was nothing to find or nothing was planned."""

    precision: float | None
    recall: float | None
    f1: float | None

    @classmethod
    def from_amounts(cls, both: float, planned: float, real: float) -> Self:
        def share(part: float, whole: float) -> float | None:
            return round(min(max(part / whole, 0.0), 1.0), 4) if whole > 0 else None

        return cls(precision=share(both, planned), recall=share(both, real), f1=share(2 * both, planned + real))


class VideoResult(Record):
    video_id: str
    plan: str | None  # None when none of them was valid, and then only the failure rate is known
    planner: str
    model: str | None
    is_held_out: bool
    keep: Agreement  # by seconds of footage
    cut: Agreement
    sfx: Agreement  # by number
    voiceovers: Agreement
    scripts_rewritten: float | None
    manual_edits: int | None  # parts cut or brought back, and sounds and voiceovers changed
    failure_rate: float  # share of this planner's plans that were invalid
    minutes_saved: float | None  # an estimate from a fixed time per edit


class PlannerResult(Record):
    """Averages over the held out videos."""

    planner: str
    model: str | None
    videos: list[str]
    keep_f1: float | None
    cut_f1: float | None
    sfx_f1: float | None
    voiceover_f1: float | None
    scripts_rewritten: float | None
    manual_edits: float | None
    failure_rate: float | None
    minutes_saved: float | None


class Evaluation(StoredRecord):
    schema_version: Literal[1] = 1
    videos: list[VideoResult]
    summary: list[PlannerResult]
