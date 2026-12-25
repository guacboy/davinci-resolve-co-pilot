"""Divide the recordings into chapters of a few minutes."""

from itertools import pairwise

from roughcut.plan.blocks import Block, in_chapter
from roughcut.schemas.chunk_index import Chapter, RecordingIndex

SHORTEST_CHAPTER_SECONDS = 240.0
MOST_CHAPTERS = 40  # longer videos get longer chapters, because the director reads a line about each one
WINDOW = 0.4  # share of the chapter length that a chapter can be shorter or longer
SCENE_CHANGE_NEAR = 4.0  # seconds
SCENE_CHANGE_BONUS = 5.0  # worth as much as a pause that is this many seconds longer


def make_chapters(indexed: list[RecordingIndex], blocks: dict[str, list[Block]]) -> list[Chapter]:
    """Chapters end between two blocks, at the longest pause or scene change around the wanted length."""
    wanted = max(SHORTEST_CHAPTER_SECONDS, sum(item.recording.duration for item in indexed) / MOST_CHAPTERS)
    chapters: list[Chapter] = []
    for item in indexed:
        starts = [0.0]
        places = _places(blocks[item.recording.id], item.scene_changes)
        # What is left at the end is at most one and a half chapters, so the last one is never tiny.
        while item.recording.duration - starts[-1] > 1.5 * wanted:
            first, last = starts[-1] + (1 - WINDOW) * wanted, starts[-1] + (1 + WINDOW) * wanted
            near = [place for place in places if first <= place[0] <= last]
            starts.append(max(near, key=lambda place: place[1])[0] if near else starts[-1] + wanted)
        for start, end in pairwise([*starts, item.recording.duration]):
            chapters.append(Chapter(id=f"ch{len(chapters) + 1:02d}", recording=item.recording.id, start=start, end=end))
    return chapters


def chapter_text(chapter: Chapter, blocks: list[Block]) -> str:
    return " ".join(block.text for block in blocks if block.words and in_chapter(block, chapter))


def _places(blocks: list[Block], scene_changes: list[float]) -> list[tuple[float, float]]:
    """Starts of blocks, each with how well a chapter could start there."""
    places = []
    for before, after in pairwise(blocks):
        pause = after.anchor - (before.words[-1].end if before.words else before.start)
        is_new_scene = any(abs(change - after.anchor) <= SCENE_CHANGE_NEAR for change in scene_changes)
        places.append((after.start, pause + SCENE_CHANGE_BONUS * is_new_scene))
    return places
