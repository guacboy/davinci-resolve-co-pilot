"""Zooms on the webcam or on a detail of the game: where they are in the footage and how the picture is moved."""

from collections.abc import Iterable
from dataclasses import dataclass, replace
from fractions import Fraction

from pydantic import Field

from roughcut.intervals import subtract
from roughcut.plan.layout import Layout
from roughcut.plan.patch import Footage, find_block, find_words, read_entries
from roughcut.schemas.base import Box, Record
from roughcut.schemas.edit_plan import Zoom

WEBCAM_WIDTHS = {"medium": 0.5, "large": 0.625}  # share of the screen, the sizes in the style guide
TALLEST_WEBCAM = 0.95  # share of the screen, so its top and bottom stay visible
DETAIL_SHARE = 0.6  # of the screen that a detail fills
SMALLEST_FACTOR, LARGEST_FACTOR = 1.1, 4.0  # less is hardly seen, more is only blur
SHORTEST_SECONDS = 0.5  # a shorter zoom is a flash
NEAR_SECONDS = 0.3  # a zoom that begins or ends this close to a cut or to another zoom goes up to it


class ZoomRequest(Record):
    id: str = Field(description="block ID, like rec01_seg_0012")
    to: str | None = Field(None, description="last block ID, to zoom from id to here. Without it, only the block id")
    size: str = Field(description="medium or large for the webcam, detail for a part of the game", pattern="^(medium|large|detail)$")
    box: Box | None = Field(None, description="detail only: left, top, right and bottom edge of the part to show, in percent of the picture. Check it with get_still first")
    text: str | None = Field(None, description="words of the sentence that are zoomed, copied exactly. Without it, all of the block")
    start: float = Field(0.0, ge=0, description="start this many seconds into the block, instead of text")
    seconds: float | None = Field(None, gt=0, description="length, instead of text. Without it, to the end of the block")
    note: str = Field("", max_length=200, description="why it is there, one line")


@dataclass(frozen=True)
class View:
    """How the picture is scaled. The center is the point that stays in place, as a share of width and height."""

    factor: float
    center: tuple[float, float]

    @property
    def shown(self) -> tuple[float, float, float, float]:
        """Left, top, width and height of the part that fills the screen."""
        size = 1 / self.factor
        return self.center[0] * (1 - size), self.center[1] * (1 - size), size, size


def read_zooms(entries: list, footage: Footage) -> tuple[list[Zoom], list[str]]:
    return read_entries(entries, "zooms", lambda entry: _zoom(ZoomRequest.model_validate(entry), footage))


def place_zoom(zoom: Zoom, layout: Layout) -> Zoom:
    """Put its marker on the first kept moment. The validator reports it when there is none."""
    at = layout.first_moment(zoom.recording, zoom.start, zoom.end)
    return zoom.model_copy(update={"at": zoom.start if at is None else round(at, 6)})


def _zoom(request: ZoomRequest, footage: Footage) -> Zoom:
    block = find_block(request.id, footage)
    start, end = block.anchor, block.span[1]
    has_seconds = bool(request.start) or request.seconds is not None
    if request.to:
        if request.text is not None or has_seconds:
            raise ValueError("to cannot be combined with text, start or seconds")
        last = find_block(request.to, footage)
        if last.recording != block.recording or last.anchor < block.anchor:
            raise ValueError(f"{last.id} does not come after it in the same recording")
        end = last.span[1]
    elif request.text is not None:
        if has_seconds:
            raise ValueError("use either text, or start and seconds")
        if block.is_gap:
            raise ValueError("a gap has no words, use start and seconds")
        first_word, last_word = find_words(request.text, [word.text for word in block.words])
        start, end = block.words[first_word].start, block.words[last_word].end
    elif has_seconds:
        start += request.start
        if start >= end:
            raise ValueError(f"start goes past the end of the block, which is {end - block.anchor:.1f} s long")
        # A popup or a reaction can go on in the pause after the sentence.
        end = end if request.seconds is None else min(start + request.seconds, block.end)
    if end - start < SHORTEST_SECONDS:
        raise ValueError(f"the zoom would last {end - start:.1f} s, but it needs at least {SHORTEST_SECONDS} s. Cover more words, or add to or seconds")
    if (request.box is None) == (request.size == "detail"):
        raise ValueError("size detail needs a box" if request.box is None else "box only works with size detail")
    if request.box and detail_view(request.box).factor < SMALLEST_FACTOR:
        raise ValueError(f"the box is so large that nothing is zoomed, make it smaller than {DETAIL_SHARE / SMALLEST_FACTOR:.0%} of the width and height")
    return Zoom(
        id=block.id, to=request.to, size=request.size, box=request.box, text=request.text, note=request.note,
        recording=block.recording, start=round(start, 6), end=round(end, 6), at=round(start, 6),
    )


def webcam_view(box: Box, size: str) -> View | None:
    """The webcam grows without leaving the picture, from any corner or edge. None when it is already that large."""
    left, top, right, bottom = (edge / 100 for edge in box)
    width, height = right - left, bottom - top
    factor = min(WEBCAM_WIDTHS[size] / width, TALLEST_WEBCAM / height)
    if factor < SMALLEST_FACTOR:
        return None
    # This point divides the space beside the webcam and the webcam itself in the same proportion.
    return View(factor, (left / (1 - width), top / (1 - height)))


def detail_view(box: Box) -> View:
    """The detail moves to the middle of the screen, as far as the edge of the picture allows."""
    left, top, right, bottom = (edge / 100 for edge in box)
    factor = min(DETAIL_SHARE / max(right - left, bottom - top), LARGEST_FACTOR)
    if factor <= 1:
        return View(1.0, (0.5, 0.5))
    centers = (((low + high) / 2 * factor - 0.5) / (factor - 1) for low, high in ((left, right), (top, bottom)))
    x, y = (min(max(center, 0.0), 1.0) for center in centers)
    return View(factor, (x, y))


@dataclass(frozen=True)
class Shown:
    """Footage of a recording on the timeline, at normal speed. Times are timeline frames, the source starts at a source frame."""

    recording: str
    start: Fraction
    end: Fraction
    source_start: Fraction
    step: Fraction  # source frames per timeline frame
    source_rate: Fraction
    number: int  # its place in the list it came from

    def frame(self, seconds: float) -> Fraction:
        return self.start + (Fraction(seconds) * self.source_rate - self.source_start) / self.step


@dataclass(frozen=True)
class ZoomedPart:
    """Whole timeline frames of one piece of footage."""

    zoom: Zoom
    footage: Shown
    start: int
    end: int

    @property
    def source_start(self) -> int:
        return round(self.footage.source_start + (self.start - self.footage.start) * self.footage.step)

    @property
    def source_end(self) -> int:
        return self.source_start + max(round((self.end - self.start) * self.footage.step), 1)


def zoomed_parts(zooms: Iterable[Zoom], footage: list[Shown], rate: Fraction) -> list[ZoomedPart]:
    """Where the footage of each zoom is on the timeline, in timeline order.

    Footage that is there twice is only zoomed the first time. A zoom that starts during another one takes over until it ends.
    """
    near = NEAR_SECONDS * rate
    found: list[ZoomedPart] = []
    for zoom in sorted(zooms, key=lambda zoom: (zoom.recording, zoom.start)):
        parts = []
        waiting = [(zoom.start, zoom.end)]
        for piece in footage:
            if piece.recording != zoom.recording:
                continue
            first = float(piece.source_start / piece.source_rate)
            last = float((piece.source_start + (piece.end - piece.start) * piece.step) / piece.source_rate)
            for start, end in waiting:
                left, right = max(piece.frame(start), piece.start), min(piece.frame(end), piece.end)
                if right - left < 1:
                    continue
                left = piece.start if left - piece.start < near else left
                right = piece.end if piece.end - right < near else right
                parts.append(ZoomedPart(zoom, piece, round(left), round(right)))
            waiting = subtract(waiting, [(first, last)])
        if any(part.end - part.start >= near for part in parts):
            # A zoom that reaches a little past a cut would flash up in the clip behind it.
            parts = [part for part in parts if part.end - part.start >= near or _fills(part)]
        parts = [_up_to_edges(part, found, near) for part in parts]
        found = [
            replace(old, start=start, end=end) for old in found
            for start, end in subtract([(old.start, old.end)], [(part.start, part.end) for part in parts])
        ] + parts
    found.sort(key=lambda part: part.start)
    for number, (part, after) in enumerate(zip(found, found[1:])):
        if part.footage == after.footage and 0 < after.start - part.end < near:
            found[number] = replace(part, end=after.start)
    return found


def _fills(part: ZoomedPart) -> bool:
    return (part.start, part.end) == (round(part.footage.start), round(part.footage.end))


def _up_to_edges(part: ZoomedPart, others: list[ZoomedPart], near: Fraction) -> ZoomedPart:
    """Begin and end with the zoom around it, when only a moment of that one would be left."""
    for other in others:
        if other.footage == part.footage and other.start < part.end and other.end > part.start:
            start = other.start if 0 < part.start - other.start < near else part.start
            end = other.end if 0 < other.end - part.end < near else part.end
            part = replace(part, start=start, end=end)
    return part
