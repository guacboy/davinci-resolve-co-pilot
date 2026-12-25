"""How a finished video is edited, in numbers. Holds no frames, sounds or quotes of the video."""

from typing import Literal

from pydantic import Field

from roughcut.schemas.base import Record, StoredRecord


class Metrics(Record):
    """One finished video, or the average of several. None means it could not be measured."""

    cuts_per_minute: float
    first_minute_cuts_per_minute: float | None  # None for videos shorter than two minutes
    pacing: list[float] = Field(min_length=10, max_length=10)  # cuts per minute in each tenth of the video
    shot_seconds_short: float  # 10% of the shots are shorter
    shot_seconds_median: float
    shot_seconds_long: float  # 10% of the shots are longer
    zooms_per_minute: float
    zoom_scale: float | None
    zoom_seconds: float | None
    # From here on None when the video has no sound, or no speech where speech is needed.
    speech_share: float | None = None
    words_per_minute: float | None = None  # while speaking
    first_word_seconds: float | None = None
    pause_seconds_median: float | None = None
    pause_seconds_long: float | None = None  # 10% of the pauses are longer
    sound_events_per_minute: float | None = None  # sound effects and loud game sounds
    sound_events_at_cuts: float | None = None  # share of them
    hook_seconds: float | None = None  # from config.yaml, it cannot be measured


class VideoProfile(StoredRecord):
    """Cached measurement of one video. The other fields say when it is out of date."""

    schema_version: Literal[1] = 1
    method: int
    speech_model: str
    language: str
    file_name: str
    file_size: int
    modified_ns: int
    fingerprint: str  # equal for copies of one file under different names
    duration: float
    missing_seconds: float  # how much shorter the picture is than the file says, after an interrupted download
    webcam_found: bool  # without a webcam, scene changes inside the game count as cuts
    ignored_game_changes: int
    metrics: Metrics


class WeightedVideo(Record):
    file_name: str
    weight: float


class CreatorProfile(StoredRecord):
    schema_version: Literal[1] = 1
    creator: str
    videos: list[WeightedVideo]
    metrics: Metrics


class WeightedCreator(Record):
    creator: str
    weight: float


class TargetProfile(StoredRecord):
    schema_version: Literal[1] = 1
    creators: list[WeightedCreator]
    metrics: Metrics


class MetricDistance(Record):
    name: str
    own: float
    target: float
    distance: float


class StyleComparison(StoredRecord):
    """0 is the same style, 1 is as far apart as possible."""

    schema_version: Literal[1] = 1
    video_id: str
    distance: float
    metrics: list[MetricDistance]
