"""Turn the director's decisions about blocks into kept source ranges."""

from collections.abc import Callable, Collection, Sequence
from dataclasses import dataclass, field
from difflib import get_close_matches
from typing import Protocol, TypeVar

from pydantic import Field, ValidationError

from roughcut.intervals import Interval, merge, subtract
from roughcut.plan.blocks import Block, in_chapter
from roughcut.plan.layout import TOUCHING, Layout
from roughcut.planners.silence_baseline import MIN_CUT_SECONDS
from roughcut.schemas.base import Record
from roughcut.schemas.chunk_index import Chapter
from roughcut.schemas.edit_plan import REASON, Edit, Keep, Marker, Music, Subtitle, Zoom

LONGEST_NAME = 40  # characters of an ID that are repeated in a problem
LONGEST_FILE_NAME = 80  # the same for the name of a file
Found = TypeVar("Found")
Ranged = TypeVar("Ranged", Zoom, Music, Subtitle)


class EditRequest(Record):
    """One entry of a patch, as the director writes it."""

    id: str = Field(description="block ID with its recording, like rec01_seg_0012, or a chapter ID like ch03 for all of it")
    to: str | None = Field(None, description="last block ID, to cover everything from id to here")
    action: str = Field(description="cut, keep, trim, or draft to undo an earlier edit", pattern="^(cut|keep|trim|draft)$")
    reason: str = Field("", description="short code such as dead_air, off_topic, repeated, joke, story", pattern=f"{REASON}|^$")
    text: str | None = Field(None, description="trim only: the words of the sentence that stay, copied exactly")
    start: float = Field(0.0, ge=0, description="trim only: seconds to remove at the start")
    end: float = Field(0.0, ge=0, description="trim only: seconds to remove at the end")
    silence: bool = Field(False, description="trim only: true removes the silences over 0.3 s in the block, alone or together with text, start or end")


class MarkerRequest(Record):
    id: str = Field(description="block ID, like rec01_seg_0012")
    kind: str = Field(description="meme, question, zoom (only an idea that zooms cannot do), music (a piece the user does not own yet), sfx (a sound the user does not own yet) or other", pattern="^(meme|question|zoom|music|sfx|other)$")
    note: str = Field(description="one line", min_length=1, max_length=200)


@dataclass(frozen=True)
class Footage:
    """All blocks of a video in order, and what a kept sentence never brings back."""

    blocks: dict[str, Block]
    chapters: dict[str, Chapter]
    dead_air: dict[str, list[Interval]]  # by recording
    padding: float
    silences: dict[str, list[Interval]] = field(default_factory=dict)  # by recording, as the mic sounds. Only for directors.


def read_edits(entries: list[dict], footage: Footage, earlier: Sequence[Edit] = ()) -> tuple[dict[str, Edit | None], list[str]]:
    """Add the entries to the earlier edits. Returns the edits by block ID and one problem per entry that cannot be used.

    None means back to the draft. A new edit of a block replaces the earlier one, but removing silences adds to a trim,
    and inside one patch the order of the two makes no difference.
    """
    expanded, problems = read_entries(entries, "edits", lambda entry: _expand(EditRequest.model_validate(entry), footage))
    edits: dict[str, Edit | None] = {edit.id: edit for edit in earlier}
    silences: dict[str, list[Interval]] = {}  # removed by this patch
    for name, edit in (item for group in expanded for item in group.items()):
        before = edits.get(name)
        if not edit or edit.action != "trim":
            silences.pop(name, None)
        elif edit.silences:
            silences[name] = edit.silences
            if edit.text is None and not edit.start and not edit.end and before and before.action == "trim":
                edit = before.model_copy(update={"silences": edit.silences})
        elif name in silences:
            edit = edit.model_copy(update={"silences": silences[name]})
        edits[name] = edit
    return edits, problems


def read_markers(entries: list[dict], footage: Footage) -> tuple[list[MarkerRequest], list[str]]:
    def read(entry: object) -> MarkerRequest:
        request = MarkerRequest.model_validate(entry)
        find_block(request.id, footage)
        return request

    return read_entries(entries, "markers", read)


def read_entries(entries: list, group: str, read: Callable[[object], Found]) -> tuple[list[Found], list[str]]:
    """Read every entry of a patch, with one problem per entry that cannot be used."""
    found, problems = [], []
    for number, entry in enumerate(entries):
        try:
            found.append(read(entry))
        except ValueError as error:
            name = str(entry["id"])[:LONGEST_NAME] if isinstance(entry, dict) and entry.get("id") else f"{group}[{number}]"
            problems.append(f"{name}: {_explain(error)}")
    return found, problems


def apply_edits(draft: list[Keep], edits: list[Edit], footage: Footage) -> list[Keep]:
    """The draft plus everything kept, minus everything cut. The order of the edits makes no difference."""
    added: dict[str, list[tuple[Interval, str]]] = {}
    removed: dict[str, list[Interval]] = {}
    for edit in edits:
        block = footage.blocks[edit.id]
        whole = (block.start, block.end)
        if edit.action != "cut":
            # Keeping a sentence does not bring back the silence around it. Keeping a gap brings back all of it.
            parts = [whole] if block.is_gap else subtract([whole], footage.dead_air[block.recording])
            added.setdefault(block.recording, []).extend((part, edit.reason) for part in parts)
        cuts = [whole] if edit.action == "cut" else _trimmed(block, edit, footage.padding) if edit.action == "trim" else []
        removed.setdefault(block.recording, []).extend(cuts)

    keep = []
    for recording in footage.dead_air:
        words = [word for block in footage.blocks.values() if block.recording == recording for word in block.words]
        silence_edges = {edge for edit in edits if footage.blocks[edit.id].recording == recording for silence in edit.silences for edge in silence}
        drafted = [((item.start, item.end), item.reason) for item in draft if item.recording == recording]
        sources = drafted + added.get(recording, [])
        joined = merge((span for span, _ in sources), gap=TOUCHING)
        for start, end in subtract(joined, removed.get(recording, [])):
            is_wanted = (start, end) in joined or any(start <= (word.start + word.end) / 2 <= end for word in words)
            if not is_wanted and (start in silence_edges or end in silence_edges):
                # What is left next to a silence is sound. The middle of a word that was recognized too long can be silent.
                is_wanted = any(max(word.start, start + footage.padding) < min(word.end, end - footage.padding) for word in words)
            if end - start < MIN_CUT_SECONDS and not is_wanted:
                continue  # a flash of footage without a word between two cuts
            reason = next(reason for (left, right), reason in sources if left < end and right > start)
            keep.append(Keep(recording=recording, start=round(start, 6), end=round(end, 6), reason=reason))
    return keep


def place_marker(name: str, kind: str, note: str, keep: list[Keep], footage: Footage, file: str | None = None) -> Marker:
    """Put the marker on the first kept moment of its block. The validator reports it when there is none."""
    block = footage.blocks[name]
    return Marker(id=name, kind=kind, note=note, file=file, recording=block.recording, at=first_moment(block, Layout(keep)))


def place_range(item: Ranged, layout: Layout) -> Ranged:
    """Put the marker of a zoom, a piece of music or a subtitle on its first kept moment. The validator reports it when there is none."""
    at = layout.first_moment(item.recording, item.start, item.end)
    return item.model_copy(update={"at": item.start if at is None else round(at, 6)})


def first_moment(block: Block, layout: Layout) -> float:
    """Where the block begins to be visible, or where it would when it is cut."""
    kept = layout.first_moment(block.recording, block.anchor, block.end)
    return round(block.anchor if kept is None else kept, 6)


def _expand(request: EditRequest, footage: Footage) -> dict[str, Edit | None]:
    if request.id in footage.chapters:
        if request.to:
            raise ValueError("a chapter cannot be combined with to")
        chosen = [block for block in footage.blocks.values() if in_chapter(block, footage.chapters[request.id])]
    elif request.to:
        first, last = find_block(request.id, footage), find_block(request.to, footage)
        names = list(footage.blocks)
        start, stop = names.index(first.id), names.index(last.id)
        if first.recording != last.recording or stop < start:
            raise ValueError(f"{request.to[:LONGEST_NAME]} does not come after it in the same recording")
        chosen = [footage.blocks[name] for name in names[start:stop + 1]]
    else:
        chosen = [find_block(request.id, footage)]

    if request.action != "trim" and (request.text is not None or request.start or request.end or request.silence):
        raise ValueError("text, start, end and silence only work with trim")
    if request.action == "draft":
        return {block.id: None for block in chosen}
    if not request.reason:
        raise ValueError("reason is missing")
    is_range = bool(request.to) or request.id in footage.chapters
    if request.action == "trim":
        if is_range:
            raise ValueError("trim works on one block at a time")
        silences = _silences(chosen[0], footage) if request.silence else []
        edit = Edit(**request.model_dump(exclude={"to", "silence"}), silences=silences)
        _trimmed(chosen[0], edit, footage.padding)  # refuses what cannot be trimmed
        return {edit.id: edit}
    # Keeping a whole part is about what is said in it. Its gaps go back to the draft, which kept the loud ones.
    return {
        block.id: None if is_range and block.is_gap and request.action == "keep"
        else Edit(id=block.id, action=request.action, reason=request.reason)
        for block in chosen
    }


def find_block(name: str, footage: Footage) -> Block:
    if name in footage.blocks:
        return footage.blocks[name]
    if name.startswith(("seg_", "gap_")):
        raise ValueError(f"add the recording to {name[:LONGEST_NAME]}, like rec01_{name[:LONGEST_NAME]}")
    raise ValueError(f"{name[:LONGEST_NAME]} does not exist")


class After(Protocol):
    """A moment that is described by the words before it, or by seconds."""

    after: str | None
    seconds: float


def wanted_moment(block: Block, wanted: After) -> float:
    if wanted.after is None:
        return block.anchor + wanted.seconds
    if block.is_gap:
        raise ValueError(f"{block.id[:LONGEST_NAME]} has no words, use seconds instead of after")
    _, last = find_words(wanted.after, [word.text for word in block.words])
    # A recognized word can end a little after its recording does.
    return min(block.words[last].end, block.end) + wanted.seconds


def missing_file(name: str, library: Collection[str], kind: str = "sfx") -> str:
    similar = get_close_matches(name, library, n=3, cutoff=0.5)
    hint = f", similar names: {', '.join(similar)}" if similar else ""
    return f"{kind} file not found: {name[:LONGEST_FILE_NAME]}{hint}"


def _trimmed(block: Block, edit: Edit, padding: float) -> list[Interval]:
    """The parts of a block that a trim removes. Cuts inside a sentence fall between two words."""
    has_seconds = bool(edit.start or edit.end)
    if edit.text is not None and has_seconds:
        raise ValueError("trim needs either text, or start and end")
    if edit.text is None and not has_seconds:
        if not edit.silences:
            raise ValueError("trim needs text, start and end, or silence")
        return list(edit.silences)
    if block.is_gap:
        if edit.text is not None:
            raise ValueError("a gap has no words, use start and end")
        if edit.start + edit.end >= block.end - block.start:
            raise ValueError(f"the gap is only {block.end - block.start:.1f} s long")
        return [(block.start, block.start + edit.start), (block.end - edit.end, block.end), *edit.silences]

    words = block.words
    if edit.text is not None:
        first, last = find_words(edit.text, [word.text for word in words])
    else:
        # A word stays when its middle does.
        begin, finish = words[0].start + edit.start, words[-1].end - edit.end
        staying = [number for number, word in enumerate(words) if begin <= (word.start + word.end) / 2 <= finish]
        if not staying:
            raise ValueError(f"the sentence is only {words[-1].end - words[0].start:.1f} s long, so nothing would stay")
        first, last = staying[0], staying[-1]
    if (first, last) == (0, len(words) - 1) and not edit.silences:
        raise ValueError("this trim removes no words")
    parts = list(edit.silences)
    if first:
        before, word = words[first - 1], words[first]
        parts.append((block.start, word.start - min(padding, max(word.start - before.end, 0.0) / 2)))
    if last < len(words) - 1:
        word, after = words[last], words[last + 1]
        parts.append((word.end + min(padding, max(after.start - word.end, 0.0) / 2), block.end))
    return parts


def _silences(block: Block, footage: Footage) -> list[Interval]:
    """What can go of the silences in a block. The padding next to the voice stays."""
    if block.recording not in footage.silences:
        raise ValueError("the sound of this recording cannot be read, so its silences are unknown")
    inside = [
        (round(max(start + footage.padding, block.start), 6), round(min(end - footage.padding, block.end), 6))
        for start, end in footage.silences.get(block.recording, [])
    ]
    found = [(start, end) for start, end in inside if end - start >= MIN_CUT_SECONDS]
    if not found:
        raise ValueError("there is no silence to remove in this block")
    return found


def find_words(text: str, words: list[str]) -> tuple[int, int]:
    # Punctuation can be a word of its own, so positions refer to the words with letters or digits.
    wanted = [plain for plain in map(_plain, text.split()) if plain]
    numbers = [number for number, word in enumerate(words) if _plain(word)]
    spoken = [_plain(words[number]) for number in numbers]
    if not wanted:
        raise ValueError("text is empty")
    places = [start for start in range(len(spoken) - len(wanted) + 1) if spoken[start:start + len(wanted)] == wanted]
    if len(places) != 1:
        raise ValueError(f"text is {'not in the sentence' if not places else 'in the sentence more than once'}")
    return numbers[places[0]], numbers[places[0] + len(wanted) - 1]


def _plain(word: str) -> str:
    """Only letters and digits, because directors write other quotes and dashes than the transcript."""
    return "".join(filter(str.isalnum, word.lower()))


def _explain(error: ValueError) -> str:
    if not isinstance(error, ValidationError):
        return str(error)
    return "; ".join(f"{'.'.join(map(str, item['loc'])) or 'entry'}: {item['msg']}" for item in error.errors())
