"""The measured side of the style: where the user is, and what the next video should aim for."""

from typing import Literal

from roughcut.schemas.base import StoredRecord
from roughcut.schemas.style_profile import Metrics


class StylePolicy(StoredRecord):
    schema_version: Literal[1] = 1
    current: Metrics | None  # average of the user's newest finished videos, None before the first one
    current_videos: int
    target: Metrics
    aim: Metrics  # one step from current towards target
