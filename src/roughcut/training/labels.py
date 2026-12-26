"""What the right answer to a part would have been, from the finished edit."""

from roughcut.diff.additions import used_sounds
from roughcut.diff.moments import footage_at
from roughcut.intervals import Interval, overlap
from roughcut.plan.blocks import Block
from roughcut.planners.task import LATEST_SOUND, MOST_SFX, MOST_VOICEOVERS, Answer, Part, SoundAnswer
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.final_cut import FinalCut
from roughcut.schemas.sound_library import LibrarySound

CUT_BELOW = 0.5  # a block that lost more than half of its length counts as cut
EDGE_SECONDS = 0.02  # a moment on the first frame of a block can be rounded to just before it


def right_answer(part: Part, draft: EditPlan, final: FinalCut, library: list[LibrarySound]) -> Answer:
    names = {sound.name.casefold(): sound.name for sound in library}
    recording, first, last = part.blocks[0].recording, part.blocks[0].start, part.blocks[-1].end
    drafted, kept = (
        [(item.start, item.end) for item in ranges if item.recording == recording and item.end > first and item.start < last]
        for ranges in (draft.keep, final.kept)
    )
    cut = [row for row, block in enumerate(part.blocks, start=1) if _share_kept(block, drafted, kept) < CUT_BELOW]
    # Looking up footage is slow in long edits, so only sounds near this part are looked up.
    shown = [
        (clip.start, clip.end) for clip in final.clips
        if clip.media == "video" and clip.source and clip.source.recording == recording and clip.source.end > first and clip.source.start < last
    ]
    sounds = []
    for clip in used_sounds(final.clips):
        if not any(start - EDGE_SECONDS <= clip.start <= end for start, end in shown):
            continue
        source, at = footage_at(final.clips, clip.start)
        row, name = _row_at(part, cut, source, at), names.get((clip.file or "").casefold())
        if not row or not name:
            continue
        seconds = round(round(max(at - part.block(row).anchor, 0.0), 3), 1)
        if seconds <= LATEST_SOUND:
            sounds.append(SoundAnswer(row=row, seconds=seconds, file=name))
    takes = [_row_at(part, cut, take.recording, take.at) for take in final.voiceovers]
    voiceovers = sorted({row for row in takes if row})
    return Answer(cut=cut, sfx=sounds[:MOST_SFX], voiceovers=voiceovers[:MOST_VOICEOVERS])


def _share_kept(block: Block, drafted: list[Interval], kept: list[Interval]) -> float:
    """Of what the draft kept. The silence it removed is no decision of the user."""
    seconds = overlap(drafted, *block.span)
    return overlap(kept, *block.span) / seconds if seconds else 1.0


def _row_at(part: Part, cut: list[int], recording: str | None, at: float | None) -> int | None:
    """The kept row at a moment."""
    for moment in () if at is None else (at + EDGE_SECONDS, at):
        for row, block in enumerate(part.blocks, start=1):
            if block.recording == recording and block.anchor <= moment < block.end and row not in cut:
                return row
    return None
