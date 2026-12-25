"""Group words into short segments with stable IDs."""

from roughcut.schemas.chunk_index import Segment, Word

PAUSE_SECONDS = 0.6
LONGEST_SEGMENT_SECONDS = 15.0
SENTENCE_ENDS = (".", "?", "!")
FILLERS = {"um", "umm", "uh", "uhh", "uhm", "erm", "hmm", "mhm"}


def make_segments(words: list[Word], recording_id: str) -> list[Segment]:
    segments = []
    for group in sentences(words):
        segments.append(Segment(
            id=f"{recording_id}_seg_{len(segments) + 1:04d}",
            start=round(group[0].start, 1),
            end=round(group[-1].end, 1),
            text=" ".join(word.text for word in group),
        ))
    return segments


def _is_filler(word: Word) -> bool:
    return word.text.lower().strip(".,?!-") in FILLERS


def sentences(words: list[Word]) -> list[list[Word]]:
    """The words of each segment, without fillers. Group n belongs to the segment with number n + 1."""
    groups: list[list[Word]] = []
    for word in words:
        if _is_filler(word):
            continue
        group = groups[-1] if groups else None
        if (
            group is None
            or group[-1].text.endswith(SENTENCE_ENDS)
            or word.start - group[-1].end > PAUSE_SECONDS
            or word.end - group[0].start > LONGEST_SEGMENT_SECONDS
        ):
            groups.append([word])
        else:
            group.append(word)
    return groups
