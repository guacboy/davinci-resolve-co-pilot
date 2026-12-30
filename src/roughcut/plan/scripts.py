"""Intro and voiceover scripts, which the user records."""

from collections.abc import Iterable
from itertools import pairwise
from math import inf

from pydantic import Field

from roughcut.plan.layout import Layout
from roughcut.plan.patch import Footage, find_block, first_moment, read_entries
from roughcut.plan.spans import Span, numbered_voiceovers, timeline_frames
from roughcut.schemas.base import Record
from roughcut.schemas.edit_plan import SCRIPT_TO_WRITE, EditPlan, Intro, Voiceover

USUAL_WORDS_PER_SECOND = 2.5
FEWEST_WORDS = 50  # fewer say nothing about how fast somebody speaks
SLOWEST, FASTEST = 1.5, 5.0  # words per second that a person can speak
MOST_COLD_OPEN = 10
TIMELINE_START_HOURS = 1


class IntroRequest(Record):
    text: str = Field(description="short hook in the user's voice", max_length=800)
    cold_open: list[str] = Field([], description="block IDs that could play under or before it", max_length=MOST_COLD_OPEN)


class VoiceoverRequest(Record):
    id: str = Field(description="block ID, like rec01_gap_0012")
    to: str | None = Field(None, description="last block ID, to speak over everything from id to here")
    place: str = Field(description="over the block, or after it", pattern="^(over|after)$")
    purpose: str = Field(description="skip_bridge, context, pacing or other", pattern="^(skip_bridge|context|pacing|other)$")
    text: str = Field(description="one to three sentences", max_length=500)


def words_per_second(footage: Footage) -> float:
    """How fast the user speaks inside sentences, from the transcripts."""
    spoken = [block for block in footage.blocks.values() if block.words]
    count = sum(len(block.words) for block in spoken)
    seconds = sum(max(word.end for word in block.words) - block.words[0].start for block in spoken)
    if count < FEWEST_WORDS or seconds <= 0:
        return USUAL_WORDS_PER_SECOND
    return min(max(count / seconds, SLOWEST), FASTEST)


def make_intro(entry: object, footage: Footage) -> tuple[Intro | None, list[str]]:
    def read(value: object) -> Intro:
        request = IntroRequest.model_validate(value)
        _check_text(request.text)
        for name in request.cold_open:
            find_block(name, footage)
        return Intro(**request.model_dump(), seconds=_length(request.text, footage))

    found, problems = read_entries([entry], "intro", read)
    return next(iter(found), None), [problem.replace("intro[0]", "intro", 1) for problem in problems]


def read_voiceovers(entries: list, footage: Footage) -> tuple[list[VoiceoverRequest], list[str]]:
    def read(entry: object) -> VoiceoverRequest:
        request = VoiceoverRequest.model_validate(entry)
        _check_text(request.text)
        first = find_block(request.id, footage)
        if request.to:
            last = find_block(request.to, footage)
            if request.place == "after":
                raise ValueError("to only works with over")
            if last.recording != first.recording or last.start < first.start:
                raise ValueError("to does not come after id in the same recording")
        return request

    return read_entries(entries, "voiceovers", read)


def place_voiceovers(wanted: Iterable[VoiceoverRequest | Voiceover], layout: Layout, footage: Footage) -> list[Voiceover]:
    """Find the moment and the room of each voiceover in the current cut, in timeline order."""
    names = list(footage.blocks)
    placed = []
    for request in wanted:
        first, last = footage.blocks[request.id], footage.blocks[request.to or request.id]
        if request.place == "over":
            kept = layout.first_moment(first.recording, first.anchor, last.end)
            at = first_moment(first, layout) if kept is None else kept
        else:
            end = max(word.end for word in last.words) if last.words else last.end
            kept = layout.last_moment(last.recording, last.anchor, end)
            at = last.anchor if kept is None else kept
        position = layout.position(first.recording, at)
        speech = layout.first_word([footage.blocks[name] for name in names[names.index(last.id) + 1:]])
        # One that is cut goes last and has no room. The validator reports it.
        room = 0.0 if position is None else (layout.seconds if speech is None else speech) - position
        placed.append((inf if position is None else position, Voiceover(
            **request.model_dump(include=set(VoiceoverRequest.model_fields)), recording=first.recording,
            at=round(at, 6), seconds=_length(request.text, footage), room=round(max(room, 0.0), 3),
        )))
    placed.sort(key=lambda entry: entry[0])
    ends = [min(item.room, later - position) for (position, item), (later, _) in pairwise(placed)]
    return [
        item.model_copy(update={"room": round(room, 3)})
        for (_, item), room in zip(placed, [*ends, *(item.room for _, item in placed[-1:])])
    ]


def script_paragraphs(plan: EditPlan, plan_name: str, spans: list[Span]) -> list[tuple[str, str]]:
    """Everything to record as styled paragraphs. The numbers are the ones in the markers."""
    paragraphs = [
        ("Title", f"Script for {plan.video_id}"),
        ("Quiet", f"From {plan_name}. The red markers in the timeline say where each part belongs. Lengths are estimates from your speaking speed."),
    ]
    if plan.intro:
        paragraphs += [("Heading1", f"1. Intro (about {plan.intro.seconds:.0f} s)"), ("Script", plan.intro.text)]
        if plan.intro.cold_open:
            paragraphs.append(("Quiet", f"Footage that could play under or before it: {', '.join(plan.intro.cold_open)}"))
    rate = round(spans[0].recording.frame_rate)
    for (number, item), frame in zip(numbered_voiceovers(plan), timeline_frames(plan.voiceovers, spans)):
        minutes, seconds = divmod(frame // rate, 60)
        timecode = f"{TIMELINE_START_HOURS + minutes // 60:02d}:{minutes % 60:02d}:{seconds:02d}:{frame % rate:02d}"
        paragraphs += [
            ("Heading1", f"{number}. Voiceover at {timecode} (about {item.seconds:.0f} s)"), ("Script", item.text),
            ("Quiet", f"{item.purpose.replace('_', ' ').capitalize()}. Plays {item.place} {item.id}{f' to {item.to}' if item.to else ''}, with {item.room:.1f} s of room."),
        ]
    return paragraphs


def _length(text: str, footage: Footage) -> float:
    if text == SCRIPT_TO_WRITE:
        return 0.0  # known when the user has written it
    return round(len(text.split()) / words_per_second(footage), 1)


def _check_text(text: str) -> None:
    if not any(map(str.isalnum, text)):
        raise ValueError("text is empty")
