"""Shared behavior of every file the stages exchange."""

import os
from pathlib import Path
from typing import Annotated, Self

from pydantic import AfterValidator, BaseModel, ConfigDict, Field, ValidationError

from roughcut.errors import PlanError


def _is_inside(box: list[float]) -> list[float]:
    left, top, right, bottom = box
    if not (0 <= left < right <= 100 and 0 <= top < bottom <= 100):
        raise ValueError("needs left, top, right and bottom from 0 to 100, with left before right and top before bottom")
    return box


# A part of the picture in percent: left, top, right and bottom edge.
Box = Annotated[list[float], Field(min_length=4, max_length=4), AfterValidator(_is_inside)]


class Record(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, allow_inf_nan=False, strict=True)


class StoredRecord(Record):
    """A record with its own file."""

    @classmethod
    def load(cls, path: Path) -> Self:
        try:
            record = cls.model_validate_json(path.read_bytes())
        except OSError as error:
            raise PlanError(f"{path}: cannot be read ({error.strerror})") from error
        except ValidationError as error:
            raise PlanError(f"{path}: {error}") from error
        if "schema_version" not in record.model_fields_set:
            raise PlanError(f"{path}: schema_version is missing")
        return record

    def save(self, path: Path, replace: bool = True) -> None:
        """Write the file in one step, so an interrupted run never leaves half a file.

        Without replace, an existing file stays and FileExistsError is raised. That is how rename works on Windows.
        """
        path.parent.mkdir(parents=True, exist_ok=True)
        partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
        partial.write_text(self.model_dump_json(indent=1), encoding="utf-8")
        try:
            (os.replace if replace else os.rename)(partial, path)
        except OSError:
            partial.unlink(missing_ok=True)
            raise
