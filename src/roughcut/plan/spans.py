"""Turn kept seconds into the frame spans the builder places."""

from collections.abc import Sequence
from dataclasses import dataclass
from fractions import Fraction
from itertools import accumulate, count
from math import ceil
from typing import Protocol

from roughcut.schemas.edit_plan import EditPlan, Keep, Voiceover
from roughcut.schemas.recording import Recording
from roughcut.timebase import seconds_to_frame

FIRST_WORDS = 6  # of a script, to recognize it in a marker


@dataclass(frozen=True)
class Span:
    """Source frames of one recording. The end frame is exclusive."""

    recording: Recording
    start_frame: int
    end_frame: int


class Placed(Protocol):
    """Anything in a plan that sits at one moment of a recording."""

    recording: str
    at: float  # source seconds


@dataclass(frozen=True)
class Pin:
    """What becomes a marker on the timeline."""

    id: str
    kind: str
    note: str
    recording: str
    at: float


def plan_pins(plan: EditPlan) -> list[Pin]:
    """The scripts and ideas of a plan. The intro comes first, so it gets the first frame."""
    pins = []
    if plan.intro:
        teaser = f"\nCold open ideas: {', '.join(plan.intro.cold_open)}" if plan.intro.cold_open else ""
        pins.append(Pin("intro", "intro", script_note(1, plan.intro.text, plan.intro.seconds) + teaser, plan.keep[0].recording, plan.keep[0].start))
    pins += [Pin(item.id, item.kind, f"{item.file}: {item.note}" if item.file else item.note, item.recording, item.at) for item in plan.markers]
    pins += [
        Pin(item.key, "zoom", f"{item.size} zoom, {item.end - item.start:.1f} s{f': {item.note}' if item.note else ''}", item.recording, item.at)
        for item in plan.zooms
    ]
    pins += [
        Pin(item.key, "music", f"{item.file} at {item.level:g} dB, up to {item.to}{f': {item.note}' if item.note else ''}", item.recording, item.at)
        for item in plan.music
    ]
    pins += [
        Pin(item.key, "subtitle", f"{' / '.join(line.text for line in item.lines)}{f' ({item.note})' if item.note else ''}", item.recording, item.at)
        for item in plan.subtitles
    ]
    pins += [
        Pin(item.id, "voiceover", script_note(number, item.text, item.seconds), item.recording, item.at)
        for number, item in numbered_voiceovers(plan)
    ]
    return pins


def numbered_voiceovers(plan: EditPlan) -> list[tuple[int, Voiceover]]:
    """The parts of the script are counted in timeline order. The intro is the first one."""
    return list(enumerate(plan.voiceovers, start=2 if plan.intro else 1))


def script_note(number: int, text: str, seconds: float) -> str:
    """Only says which part of the script belongs here. The text itself is in the Word file."""
    words = text.split()
    start = " ".join(words[:FIRST_WORDS]) + ("..." if len(words) > FIRST_WORDS else "")
    return f"Say part {number} of the script, about {seconds:.0f} s: {start}"


def keep_span(keep: Keep, recording: Recording) -> Span:
    return Span(recording, seconds_to_frame(keep.start, recording.frame_rate), seconds_to_frame(keep.end, recording.frame_rate))


def plan_spans(plan: EditPlan, recordings: list[Recording]) -> list[Span]:
    """Spans of a plan that passed validation, in timeline order."""
    by_id = {recording.id: recording for recording in recordings}
    return [keep_span(keep, by_id[keep.recording]) for keep in plan.keep]


def marker_span(marker: Placed, spans: list[Span]) -> tuple[int, int] | None:
    """Position of the span that shows the marker, and how many source frames into it. None when that part is cut."""
    for number, span in enumerate(spans):
        if span.recording.id == marker.recording:
            frame = seconds_to_frame(marker.at, span.recording.frame_rate)
            if span.start_frame <= frame < span.end_frame:
                return number, frame - span.start_frame
    return None


def _span_edges(spans: list[Span]) -> list[Fraction]:
    """Where each span starts on the timeline, and where the last one ends."""
    rate = spans[0].recording.frame_rate
    lengths = ((span.end_frame - span.start_frame) * rate / span.recording.frame_rate for span in spans)
    return list(accumulate(lengths, initial=Fraction(0)))


def timeline_length(spans: list[Span]) -> int:
    return ceil(_span_edges(spans)[-1])


def timeline_frames(items: Sequence[Placed], spans: list[Span]) -> list[int]:
    """Frames counted from the start of the timeline. Every item has to be on a kept moment."""
    rate, edges = spans[0].recording.frame_rate, _span_edges(spans)
    found = (marker_span(item, spans) for item in items)
    return [round(edges[number] + offset * rate / spans[number].recording.frame_rate) for number, offset in found]


def marker_frames(markers: Sequence[Placed], spans: list[Span]) -> list[int]:
    """Timeline frames of the markers. Resolve allows one marker per frame, so others move on."""
    length = timeline_length(spans)
    frames: list[int] = []
    for frame in timeline_frames(markers, spans):
        # A marker past the last frame would be hidden, so at the end the search goes back instead.
        after = next((free for free in range(frame, length) if free not in frames), None)
        frames.append(after if after is not None else next(free for free in count(frame, -1) if free not in frames))
    return frames
