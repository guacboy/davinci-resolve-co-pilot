"""Compare the finished edit with the plan it started from."""

from collections import Counter

from roughcut.diff.additions import compare_scripts, compare_sounds
from roughcut.diff.suggestions import suggest
from roughcut.intervals import Interval, merge, subtract
from roughcut.plan.spans import plan_spans
from roughcut.schemas.chunk_index import ChunkIndex, Segment
from roughcut.schemas.diff_report import Change, DiffReport
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.final_cut import FinalCut, Range
from roughcut.timebase import frame_to_seconds, seconds_to_frame

# The director reads this report, so it has a fixed upper size.
MAX_CHANGES = 20
MAX_TEXT = 120
NOT_ADDED = ("recording", "unreadable")


def compare(plan: EditPlan, plan_name: str, final: FinalCut, index: ChunkIndex) -> DiffReport:
    """Counted in source frames, so rounded seconds in the plan do not show up as edits."""
    rates = {recording.id: recording.frame_rate for recording in final.recordings}
    segments = {item.recording.id: item.segments for item in index.recordings}
    planned = {key: [] for key in rates}
    spans = plan_spans(plan, final.recordings)
    for span in spans:
        planned[span.recording.id].append((span.start_frame, span.end_frame))
    kept = {key: [_to_frames(item, rates[key]) for item in final.kept if item.recording == key] for key in rates}
    for key, rate in rates.items():
        # The builder gives the timeline the rate of the first cut. Cuts of other rates can end between two frames.
        if (spans[0].recording.frame_rate / rate).denominator > 1:
            kept[key] = _ignore_rounded_ends(planned[key], kept[key])

    def changes(ours: dict, theirs: dict) -> list[Change]:
        found = []
        for key, rate in rates.items():
            for frames in subtract(ours[key], theirs[key]):
                start, end = (frame_to_seconds(frame, rate) for frame in frames)
                found.append(Change(recording=key, start=start, end=end, text=_words(segments[key], start, end)))
        return found

    removed, restored = changes(planned, kept), changes(kept, planned)
    planned_seconds, kept_seconds = (
        sum(frame_to_seconds(end - start, rates[key]) for key, spans in side.items() for start, end in merge(spans))
        for side in (planned, kept)
    )
    both = planned_seconds - sum(change.end - change.start for change in removed)
    # The picture and the linked sound of one clip start together and count once.
    added = {(clip.kind, clip.name, clip.start) for clip in final.clips if clip.kind not in NOT_ADDED}
    sounds = compare_sounds(plan.sfx, final.clips)
    scripts, unscripted = compare_scripts(plan, final.voiceovers, final.clips)
    positions = list(rates)
    order = [(positions.index(item.recording), item.start) for item in final.shown]
    return DiffReport(
        video_id=final.video_id,
        plan=plan_name,
        planner=plan.planner.name,
        planner_model=plan.planner.model,
        planned_seconds=round(planned_seconds, 3),
        kept_seconds=round(kept_seconds, 3),
        precision=round(both / planned_seconds, 4),
        recall=round(both / kept_seconds, 4),
        f1=round(2 * both / (planned_seconds + kept_seconds), 4),
        removed_count=len(removed),
        restored_count=len(restored),
        removed=_longest(removed),
        restored=_longest(restored),
        reordered=order != sorted(order),
        repeated_count=len(final.repeated),
        added=dict(Counter(kind for kind, _, _ in added)),
        sound_counts=dict(Counter(sound.change for sound in sounds)),
        sounds=[sound for sound in sounds if sound.change != "kept"][:MAX_CHANGES],
        scripts=scripts,
        unscripted_voiceovers=unscripted,
        suggestions=suggest(plan, removed, restored, segments, sounds, scripts),
    )


def _ignore_rounded_ends(planned: list[Interval], kept: list[Interval]) -> list[Interval]:
    """Undo the single frame that a cut gains or loses at its end when it is built."""
    ends = {end for _, end in planned}
    lost = [frames for frames in subtract(planned, kept) if frames[1] - frames[0] == 1 and frames[1] in ends]
    gained = [frames for frames in subtract(kept, planned) if frames[1] - frames[0] == 1 and frames[0] in ends]
    return subtract([*kept, *lost], gained)


def _to_frames(item: Range, rate) -> Interval:
    return seconds_to_frame(item.start, rate), seconds_to_frame(item.end, rate)


def _words(segments: list[Segment], start: float, end: float) -> str:
    """Sentences that touch the range. They can reach past its edges."""
    text = " ".join(segment.text for segment in segments if segment.start < end and segment.end > start)
    return text if len(text) <= MAX_TEXT else text[: MAX_TEXT - 3] + "..."


def _longest(changes: list[Change]) -> list[Change]:
    longest = sorted(changes, key=lambda change: change.start - change.end)[:MAX_CHANGES]
    return [change for change in changes if change in longest]
