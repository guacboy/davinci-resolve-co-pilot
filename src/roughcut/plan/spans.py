"""Turn kept seconds into the frame spans the builder places."""

from collections.abc import Sequence
from dataclasses import dataclass
from itertools import count
from math import ceil

from roughcut.schemas.edit_plan import EditPlan, Keep, Marker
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


def marker_span(marker: Marker, spans: list[Span]) -> tuple[int, int] | None:
    """Position of the span that shows the marker, and how many source frames into it. None when that part is cut."""
    for number, span in enumerate(spans):
        if span.recording.id == marker.recording:
            frame = seconds_to_frame(marker.at, span.recording.frame_rate)
            if span.start_frame <= frame < span.end_frame:
                return number, frame - span.start_frame
    return None


def marker_frames(markers: Sequence[Marker], spans: list[Span]) -> list[int]:
    """Timeline frames of the markers, counted from the start. Resolve allows one marker per frame, so others move on."""
    rate = spans[0].recording.frame_rate
    lengths = [(span.end_frame - span.start_frame) * rate / span.recording.frame_rate for span in spans]
    frames: list[int] = []
    for marker in markers:
        number, offset = marker_span(marker, spans)
        frame = round(sum(lengths[:number]) + offset * rate / spans[number].recording.frame_rate)
        # A marker past the last frame would be hidden, so at the end the search goes back instead.
        after = next((free for free in range(frame, ceil(sum(lengths))) if free not in frames), None)
        frames.append(after if after is not None else next(free for free in count(frame, -1) if free not in frames))
    return frames
