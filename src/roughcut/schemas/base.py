"""Shared behavior of every file the stages exchange."""

import os
from pathlib import Path
from typing import Self

from pydantic import BaseModel, ConfigDict, ValidationError

from roughcut.errors import PlanError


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
