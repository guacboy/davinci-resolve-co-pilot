"""One training example: a part of a video and what the user decided about it."""

from typing import Literal

from roughcut.schemas.base import Record, StoredRecord


class TrainingExample(Record):
    schema_version: Literal[1] = 1
    video_id: str
    recorded_ns: int  # the newest recording of the video, because the newest videos are never trained on
    chapter: str
    style_guide_version: str | None
    system: str
    question: str
    answer: str


class TrainedVideos(StoredRecord):
    """What one training run learned from. Saved with its result."""

    schema_version: Literal[1] = 1
    videos: list[str]
