"""What ingest learned about the recordings of one video."""

from typing import Literal

from pydantic import Field

from roughcut.schemas.base import Record, StoredRecord
from roughcut.schemas.recording import Recording


class Word(Record):
    start: float
    end: float
    text: str


class Transcript(StoredRecord):
    """Cached speech of one recording. The other fields say when the cache is out of date."""

    schema_version: Literal[1] = 1
    file_size: int
    modified_ns: int
    model: str
    language: str
    words: list[Word]


class Segment(Record):
    """A sentence or phrase. Times are rounded to 0.1 s and filler words are left out."""

    id: str = Field(pattern=r"^rec\d{2,}_seg_\d{4,}$")
    start: float
    end: float
    text: str


class RecordingIndex(Record):
    recording: Recording
    mic_silences: list[tuple[float, float]]
    voice_peaks: list[tuple[float, float]]
    game_events: list[tuple[float, float]]
    segments: list[Segment]


class ChunkIndex(StoredRecord):
    schema_version: Literal[1] = 1
    video_id: str
    recordings: list[RecordingIndex]
