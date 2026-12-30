"""The edit plan every planner writes and the builder executes."""

from typing import Literal

from pydantic import Field

from roughcut.schemas.base import Box, Record, StoredRecord
from roughcut.schemas.recording import Recording

BLOCK_ID = r"^rec\d{2,}_(seg_\d{4,}|gap_\d{4,}(_\d+)?)$"
REASON = r"^[a-z_]{1,24}$"
QUIETEST_MUSIC, USUAL_MUSIC, LOUDEST_MUSIC = -30.0, -25.0, -20.0  # dB, from the style guide
SCRIPT_TO_WRITE = "(write a script here)"  # a voiceover whose planner only knew the place


class Planner(Record):
    name: str
    model: str | None = None  # the language model, when one made the plan


class Keep(Record):
    """A source range in seconds. The validator checks it against the recording."""

    recording: str
    start: float
    end: float
    reason: str = Field(pattern=REASON)


class Edit(Record):
    """What the director decided about one block. Blocks without an edit stay as they are in the draft."""

    id: str = Field(pattern=BLOCK_ID)
    action: Literal["keep", "cut", "trim"]
    reason: str = Field(pattern=REASON)
    text: str | None = None  # trim: the words that stay
    start: float = Field(0.0, ge=0)  # trim: seconds removed at the start
    end: float = Field(0.0, ge=0)  # trim: seconds removed at the end
    silences: list[tuple[float, float]] = []  # trim: silent source ranges removed inside the block


class Marker(Record):
    """An idea or question for the user. It sits on the first kept moment of its block."""

    id: str = Field(pattern=BLOCK_ID)
    kind: Literal["meme", "question", "zoom", "music", "sfx", "other"]
    note: str = Field(min_length=1, max_length=200)
    file: str | None = None  # music: name in the music library, only in plans from before music was placed
    recording: str
    at: float  # source seconds


class Zoom(Record):
    """A larger picture for a part of the footage. It is carried out after the user has adjusted the cut."""

    id: str = Field(pattern=BLOCK_ID)
    to: str | None = Field(None, pattern=BLOCK_ID)
    size: Literal["medium", "large", "detail", "highlight"]  # of the webcam, or a part of the game
    box: Box | None = None  # detail and highlight: the part to show
    text: str | None = None  # the words it covers, when it is not the whole block
    note: str = Field("", max_length=200)
    recording: str
    start: float  # source seconds
    end: float
    at: float  # the first kept moment

    @property
    def key(self) -> str:
        """Names its marker on the timeline."""
        return f"{self.id}@{self.start:.3f}"


class Music(Record):
    """A piece from the music library under a part of the footage. It is carried out after the user has adjusted the cut."""

    id: str = Field(pattern=BLOCK_ID)
    to: str = Field(pattern=BLOCK_ID)
    file: str  # name in the music library
    after: str | None = None  # words of the first sentence it follows
    seconds: float = Field(0.0, ge=0)
    until: str | None = None  # words of the last sentence after which it stops
    file_start: float | None = Field(None, ge=0)  # None: from the beginning, or where the same file stopped before
    level: float = Field(USUAL_MUSIC, ge=QUIETEST_MUSIC, le=LOUDEST_MUSIC)
    stop: Literal["fade", "cut"] = "fade"
    note: str = Field("", max_length=200)
    recording: str
    start: float  # source seconds
    end: float
    at: float  # the first kept moment

    @property
    def key(self) -> str:
        """Names its marker on the timeline."""
        return f"music:{self.id}@{self.start:.3f}"


class SubtitleLine(Record):
    """One line that is shown at a time."""

    text: str = Field(min_length=1)
    words: list[tuple[float, float]] = Field(min_length=1)  # source seconds of the words that are said meanwhile


class Subtitle(Record):
    """Words of a sentence as text in the picture. It is carried out after the user has adjusted the cut."""

    id: str = Field(pattern=BLOCK_ID)
    text: str | None = None  # the words it covers, when it is not the whole sentence
    show: str | None = None  # what is written instead of the recognized words
    note: str = Field("", max_length=200)
    lines: list[SubtitleLine] = Field(min_length=1, max_length=2)
    recording: str
    start: float  # source seconds
    end: float
    at: float  # the first kept moment

    @property
    def key(self) -> str:
        """Names its marker on the timeline."""
        return f"subtitle:{self.id}@{self.start:.3f}"


class Sfx(Record):
    """A sound effect that starts at a moment of a block. The words and seconds say how the moment was found."""

    id: str = Field(pattern=BLOCK_ID)
    file: str  # name in the sound effects library
    part: int = Field(1, ge=1)  # which sound of a file that holds several
    reason: str = Field(pattern=REASON)
    after: str | None = None  # words of the sentence it follows
    seconds: float = Field(0.0, ge=0)
    recording: str
    at: float  # source seconds


class Intro(Record):
    """A script for the user to record. The blocks are ideas for a teaser before or under it."""

    text: str = Field(min_length=1, max_length=800)
    cold_open: list[str] = []
    seconds: float  # estimated length


class Voiceover(Record):
    """A script for the user to record, over a block (up to the block in to) or after it."""

    id: str = Field(pattern=BLOCK_ID)
    to: str | None = Field(None, pattern=BLOCK_ID)
    place: Literal["over", "after"]
    purpose: Literal["skip_bridge", "context", "pacing", "other"]
    text: str = Field(min_length=1, max_length=500)
    recording: str
    at: float  # source seconds
    seconds: float  # estimated length
    room: float  # seconds on the timeline until other words or the next voiceover


class EditPlan(StoredRecord):
    schema_version: Literal[1] = 1
    video_id: str
    planner: Planner
    style_guide_version: str | None = None
    recordings: list[Recording] = []  # the files the plan was made for, without them it cannot be built
    keep: list[Keep]
    padding: float | None = None  # seconds kept around words. The block IDs depend on it, so later versions keep it.
    # Only in plans of a director. The kept ranges above always follow from the draft and the edits.
    draft: str | None = None  # file name of the plan the edits start from
    parent: str | None = None  # file name of the version before this one
    segments_version: str | None = None  # fingerprint of the sentences the IDs refer to
    edits: list[Edit] = []
    markers: list[Marker] = []
    sfx: list[Sfx] = []
    zooms: list[Zoom] = []
    music: list[Music] = []
    subtitles: list[Subtitle] = []
    intro: Intro | None = None
    voiceovers: list[Voiceover] = []
    notes: list[str] = []
