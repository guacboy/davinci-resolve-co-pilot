"""Turn kept seconds into the frame spans the builder places."""

from dataclasses import dataclass

from roughcut.schemas.edit_plan import EditPlan, Keep
from roughcut.schemas.recording import Recording
from roughcut.timebase import seconds_to_frame


@dataclass(frozen=True)
class Span:
    """Source frames of one recording. The end frame is exclusive."""

    recording: Recording
    start_frame: int
    end_frame: int


def keep_span(keep: Keep, recording: Recording) -> Span:
    return Span(recording, seconds_to_frame(keep.start, recording.frame_rate), seconds_to_frame(keep.end, recording.frame_rate))


def plan_spans(plan: EditPlan, recordings: list[Recording]) -> list[Span]:
    """Spans of a plan that passed validation, in timeline order."""
    by_id = {recording.id: recording for recording in recordings}
    return [keep_span(keep, by_id[keep.recording]) for keep in plan.keep]
