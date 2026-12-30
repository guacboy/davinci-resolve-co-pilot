"""What the user kept, moved and added in the finished edit, measured against the raw recordings."""

from typing import Literal

from roughcut.schemas.base import Record, StoredRecord
from roughcut.schemas.recording import Recording

ClipKind = Literal[
    "recording", "voiceover", "sfx", "music", "meme", "generated", "transition", "unreadable", "unknown",
    "png", "green_screen",  # only in files from before memes had one folder
]


class Range(Record):
    """Source seconds of one recording."""

    recording: str
    start: float
    end: float


class Clip(Record):
    """One item of the finished timeline. Start and end are seconds on that timeline."""

    kind: ClipKind
    media: Literal["video", "audio"]
    track: int
    name: str
    start: float
    end: float
    source: Range | None = None  # for recordings
    file: str | None = None  # for other files, the name inside their library folder
    source_start: float | None = None  # seconds into any other file
    audio: Literal["mix", "mic", "game"] | None = None
    speed: float = 100.0
    zoom: float | None = None
    fusion_comps: int = 0


class VoiceoverTake(Record):
    """A recorded voiceover as it is used in the finished edit, with the words that can be heard."""

    file: str
    start: float  # on the timeline
    end: float
    recording: str | None = None  # the footage it starts over, if any
    at: float | None = None
    text: str


class FinalCut(StoredRecord):
    schema_version: Literal[1] = 1
    video_id: str
    timeline: str
    style_guide_version: str | None = None
    recordings: list[Recording]
    kept: list[Range]  # footage on screen, in recording order and without overlaps
    shown: list[Range]  # the same footage in the order of the timeline, one entry per uncut stretch
    repeated: list[Range]  # footage shown at more than one moment
    mic_only: list[Range]  # mic audio that plays without its own picture
    clips: list[Clip]
    voiceovers: list[VoiceoverTake] = []
    # The scripting API cannot read keyframes made on the Edit page, so zoom is the value without them.
    edit_page_keyframes: Literal["cannot tell"] = "cannot tell"
