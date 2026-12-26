"""The user's own sound effects or music, listed by file name."""

from typing import Literal

from roughcut.schemas.base import Record, StoredRecord


class LibrarySound(Record):
    """The user can write a tag into the file. Every scan keeps it."""

    name: str  # path inside the library folder, with forward slashes
    duration: float
    tag: str | None = None
    file_size: int
    modified_ns: int


class SoundLibrary(StoredRecord):
    schema_version: Literal[1] = 1
    sounds: list[LibrarySound]
