"""What ingest learned about the recordings of one video."""

from pathlib import Path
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
    words: list[Word]  # as recognized
    exact_words: list[Word] | None = None  # without the pauses inside words, which depend on the settings

    @property
    def best_words(self) -> list[Word]:
        return self.words if self.exact_words is None else self.exact_words

    @staticmethod
    def path(workspace: Path, recording: Recording) -> Path:
        return workspace / "transcripts" / f"{recording.path.name}.json"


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
    scene_changes: list[float] = []  # large changes of the picture, only used to place chapters


class Chapter(Record):
    """A few minutes of one recording, so the director can read one part at a time."""

    id: str = Field(pattern=r"^ch\d{2,}$")
    recording: str
    start: float
    end: float
    summary: str | None = None
    summary_source: str | None = None  # fingerprint of the text and model behind the summary


class ChunkIndex(StoredRecord):
    schema_version: Literal[1] = 1
    video_id: str
    recordings: list[RecordingIndex]
    chapters: list[Chapter] = []
