"""The user's own sound effects or music, listed by file name."""

from typing import Literal

from roughcut.schemas.base import Record, StoredRecord


class LibrarySound(Record):
    """The user can write a tag into the file. Every scan keeps it, and it counts more than the suggestion."""

    name: str  # path inside the library folder, with forward slashes
    duration: float
    tag: str | None = None
    file_size: int
    modified_ns: int
    suggestion: str | None = None  # tag from an audio model, None when it was not sure
    parts: list[tuple[float, float]] | None = None  # the separate sounds in the file, None when nobody looked for them
    suggested_by: str | None = None  # which model listened to the file, None before the first time

    @property
    def identity(self) -> tuple[str, int, int]:
        """Changes when the file does."""
        return self.name, self.file_size, self.modified_ns

    @property
    def playable(self) -> list[tuple[float, float]]:
        """What can be played on its own. A file without a measurement counts as one sound."""
        return self.parts or [(0.0, self.duration)]

    @property
    def description(self) -> str:
        """The tag, or the suggestion with a question mark. An empty tag hides a wrong suggestion."""
        if self.tag is not None:
            return self.tag
        return f"{self.suggestion}?" if self.suggestion else ""


class SoundLibrary(StoredRecord):
    schema_version: Literal[1] = 1
    sounds: list[LibrarySound]
