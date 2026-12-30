"""Subtitles for single lines: what they say, how they are divided, and where they are on the timeline."""

import unicodedata
from collections.abc import Sequence
from dataclasses import dataclass, replace
from fractions import Fraction

from pydantic import Field

from roughcut.intervals import Interval, merge, overlap
from roughcut.plan.patch import Footage, find_block, find_words, read_entries
from roughcut.plan.zooms import Shown
from roughcut.schemas.base import Record
from roughcut.schemas.edit_plan import Keep, Subtitle, SubtitleLine

WIDEST_LINE = 94  # percent of the width of the picture. The outline and the pop-in need the rest
# Percent of the width that a character of Open Sans Extrabold takes at size 0.08, measured in Resolve
WIDTHS = {
    character: width for characters, width in {
        "a": 2.93, "bdpq": 3.02, "c": 2.53, "e": 2.90, "f": 1.94, "g": 2.85, "hnu": 3.15, "ijl": 1.53, "k": 3.10, "m": 4.70,
        "o": 3.00, "r": 2.21, "s": 2.51, "t": 2.16, "v": 2.88, "w": 4.27, "x": 2.96, "y": 2.87, "z": 2.38, "0123456789$": 2.76,
        " ": 1.22, ".!:;'\u2019": 1.39, ",-": 1.50, "?": 2.38, '"': 2.46, "()": 1.69, "/": 2.08, "&": 3.75, "%": 4.45, "\u2026": 4.08,
    }.items() for character in characters
}
OTHER_WIDTH = 5.0  # emoji and other alphabets
SHORTEST_SECONDS = 0.7  # a quick word stays this long, so it can be read
FLASH_SECONDS = 0.3  # less than this cannot be read at all
NEAR_SECONDS = 0.3  # one that ends this close to the next one stays until it starts
APART_SECONDS = 2.0  # the user can put this much between two words of a line
HEARD_SECONDS = 0.05  # a word of which less is left counts as cut
LEFTOVER_SECONDS = 0.1  # sound of the word before that can be at the start of a word
SAME_MOMENT = 2  # frames that two tracks can differ because of rounding


class SubtitleRequest(Record):
    id: str = Field(description="block ID of a sentence, like rec01_seg_0012")
    text: str | None = Field(None, description="the words that get the subtitle, copied exactly. Without it, the whole sentence")
    show: str | None = Field(None, description="what is written instead, only when the transcript has a word wrong", min_length=1, max_length=80)
    note: str = Field("", max_length=200, description="why it is there, one line")


@dataclass(frozen=True)
class PlacedSubtitle:
    """One line on the timeline, in frames."""

    subtitle: Subtitle
    text: str
    start: int
    end: int


Reasons = list[tuple[Subtitle, str]]
Part = tuple[Fraction, Fraction, Shown]  # timeline frames of a piece of footage


def line_width(text: str) -> float:
    """In percent of the width of the picture. An accent takes no width of its own."""
    letters = (character for character in unicodedata.normalize("NFD", text) if not unicodedata.combining(character))
    return sum(WIDTHS.get(letter, OTHER_WIDTH) for letter in letters)


def read_subtitles(entries: list, footage: Footage) -> tuple[list[Subtitle], list[str]]:
    return read_entries(entries, "subtitles", lambda entry: _subtitle(SubtitleRequest.model_validate(entry), footage))


def _subtitle(request: SubtitleRequest, footage: Footage) -> Subtitle:
    block = find_block(request.id, footage)
    if block.is_gap:
        raise ValueError("a gap has no words, so it cannot have a subtitle")
    words = block.words
    if request.text is not None:
        first, last = find_words(request.text, [word.text for word in words])
        words = words[first:last + 1]
    shown = (request.show or " ".join(word.text for word in words)).lower().split()
    if not shown:
        raise ValueError("show is empty")
    said = [(word.start, word.end) for word in words]
    lines = [SubtitleLine(text=_tidy(shown), words=said)]
    if line_width(lines[0].text) > WIDEST_LINE:
        half = _best_half(shown)
        # The words of show can differ from what was recognized, so the time is divided in proportion.
        spoken = round(half / len(shown) * len(said))
        if not 0 < spoken < len(said):
            raise ValueError("show is much longer than what is said there")
        lines = [SubtitleLine(text=_tidy(shown[:half]), words=said[:spoken]), SubtitleLine(text=_tidy(shown[half:]), words=said[spoken:])]
    start, end = said[0][0], max(word_end for _, word_end in said)
    return Subtitle(id=block.id, text=request.text, show=request.show, note=request.note, lines=lines, recording=block.recording, start=start, end=end, at=start)


def start_with_voice(subtitle: Subtitle, silences: Sequence[Interval]) -> Subtitle:
    """Recognized words often begin in the pause before them, which would show a line too early."""
    lines = [line.model_copy(update={"words": [(_first_sound(*line.words[0], silences), line.words[0][1]), *line.words[1:]]}) for line in subtitle.lines]
    return subtitle.model_copy(update={"lines": lines})


def _first_sound(start: float, end: float, silences: Sequence[Interval]) -> float:
    """After the last sound of the word before it, which can reach into this one."""
    pause = next((quiet for quiet in silences if quiet[1] > start), None)
    if pause and pause[0] <= start + LEFTOVER_SECONDS and pause[1] <= end - HEARD_SECONDS:
        return pause[1]
    return start


def _tidy(words: list[str]) -> str:
    """Without a full stop or comma at the end, but an ellipsis stays."""
    line = " ".join(words)
    return line if line.endswith("..") else line.rstrip(",.;:") or line


def _best_half(words: list[str]) -> int:
    """How many words go on the first of two lines. About half, or the end of a clause near it."""
    def difference(number: int) -> int:
        bonus = 10 if words[number - 1][-1] in ",.;:?!" else 0
        return abs(len(" ".join(words[:number])) - len(" ".join(words[number:]))) - bonus

    fitting = [number for number in range(1, len(words)) if max(line_width(_tidy(words[:number])), line_width(_tidy(words[number:]))) <= WIDEST_LINE]
    if not fitting:
        raise ValueError(f"{len(' '.join(words))} characters do not fit on two lines of about 32. Choose the words that matter with text")
    return min(fitting, key=difference)


def subtitle_problems(subtitles: Sequence[Subtitle], keep: Sequence[Keep]) -> list[str]:
    """Subtitles whose words the viewer does not hear, or that are there twice. The plan still counts."""
    kept: dict[str, list[Interval]] = {}
    for item in keep:
        kept.setdefault(item.recording, []).append((item.start, item.end))
    problems = [
        f"{item.id}: a part of the words of its subtitle is cut. Choose the others with text, or remove it"
        for item in subtitles if not all(_is_heard(_spoken(line), kept.get(item.recording, [])) for line in item.lines)
    ]
    longest: dict[str, Subtitle] = {}  # by recording, the one that ends last so far
    for item in sorted(subtitles, key=lambda item: (item.recording, item.start)):
        before = longest.get(item.recording)
        if before and item.start < before.end - HEARD_SECONDS:
            problems.append(f"{item.id}: its subtitle starts before the one on {before.id} ends. Remove one, or choose other words")
        if not before or item.end > before.end:
            longest[item.recording] = item
    return problems


def _spoken(line: SubtitleLine) -> list[Interval]:
    """The words with the time they take. Some are recognized without a length."""
    return [(start, max(end, start + HEARD_SECONDS)) for start, end in line.words]


def _is_heard(words: Sequence[Interval], ranges: Sequence[Interval]) -> bool:
    """Whether something of every word is there. Silence inside a word can be cut."""
    return all(overlap(ranges, start, end) >= min(HEARD_SECONDS, (end - start) / 2) for start, end in words)


def place_subtitles(subtitles: Sequence[Subtitle], footage: Sequence[Shown], rate: Fraction, length: int) -> tuple[list[PlacedSubtitle], Reasons, Reasons]:
    """Where every line is on the timeline, then what is skipped and what is only partly carried out, with the reason.

    Footage that is there twice gets its subtitle the first time all words are heard. Only when
    they are nowhere together, each line is looked for on its own. The length is that of the timeline.
    """
    found: list[PlacedSubtitle] = []
    reasons: dict[str, str] = {}
    for item in subtitles:
        parts = sorted(((piece.start, piece.end, piece) for piece in footage if piece.recording == item.recording), key=lambda part: part[0])
        parts = _showing([word for line in item.lines for word in _spoken(line)], parts, rate) or parts
        for line in item.lines:
            showing = _showing(_spoken(line), parts, rate)
            if showing:
                found.append(PlacedSubtitle(item, line.text, round(showing[0][0]), round(max(end for _, end, _ in showing))))
            else:
                reasons[item.key] = "some of its words are cut or were moved apart"
    placed: list[PlacedSubtitle] = []
    for line in sorted(found, key=lambda line: (line.start, line.subtitle.start), reverse=True):
        limit = placed[0].start if placed else length
        end = max(line.end, line.start + round(SHORTEST_SECONDS * rate))
        line = replace(line, end=limit if limit - end < NEAR_SECONDS * rate and (placed or end > limit) else end)
        if line.end - line.start < FLASH_SECONDS * rate:
            reasons.setdefault(line.subtitle.key, "there is no time to read it before the next one, or before the end")
        else:
            placed.insert(0, line)
    done = {line.subtitle.key for line in placed}
    listed = [(item, reasons[item.key]) for item in subtitles if item.key in reasons]
    return placed, [entry for entry in listed if entry[0].key not in done], [entry for entry in listed if entry[0].key in done]


def _showing(words: Sequence[Interval], parts: Sequence[Part], rate: Fraction) -> list[Part]:
    """The first stretch in which all these words are heard close together and in their order. The parts are in timeline order."""
    first, last = words[0][0], max(end for _, end in words)
    runs: list[list[Part]] = []
    for start, end, piece in parts:
        start, end = max(piece.frame(first), start), min(piece.frame(last), end)
        if start >= end:
            continue
        if not runs or start - max(right for _, right, _ in runs[-1]) > APART_SECONDS * rate or not _goes_on(runs[-1], piece):
            runs.append([])
        runs[-1].append((start, end, piece))
    return next((run for run in runs if _is_heard(words, merge(piece.source for _, _, piece in run))), [])


def _goes_on(run: Sequence[Part], piece: Shown) -> bool:
    """Whether the recording runs on in this piece. A replay goes back, but another track can hold the same moment."""
    latest = max((part for _, _, part in run), key=lambda part: part.source[1])
    start = piece.source[0]
    return start >= latest.source[1] - HEARD_SECONDS or abs(latest.frame(start) - piece.start) <= SAME_MOMENT
