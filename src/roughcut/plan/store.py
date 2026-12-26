"""Numbered plan files. A saved version is never changed."""

import re
from pathlib import Path

from roughcut.errors import PlanError
from roughcut.schemas.edit_plan import EditPlan

VERSION = re.compile(r"edit_plan_v(\d{3,})\.json")
NAME = re.compile(r"edit_plan_v\d{3,}")


def _by_number(folder: Path) -> dict[int, Path]:
    matches = ((VERSION.fullmatch(path.name), path) for path in folder.glob("edit_plan_v*.json"))
    return {int(match[1]): path for match, path in matches if match}


def all_versions(folder: Path) -> list[Path]:
    """Oldest first."""
    return [path for _, path in sorted(_by_number(folder).items())]


def save_new_version(plan: EditPlan, folder: Path, version: int | None = None) -> Path:
    """Save under the next free number, or refuse when the given number was taken by another program meanwhile."""
    while True:
        number = version or max(_by_number(folder), default=0) + 1
        path = folder / f"edit_plan_v{number:03d}.json"
        try:
            plan.save(path, replace=False)
            return path
        except FileExistsError as error:
            if version:
                raise PlanError(f"version {version} was saved by another program meanwhile, look at what changed before you patch it") from error


def plan_in_name(timeline_name: str, folder: Path) -> Path | None:
    """The builder puts the plan into the timeline name. None when the user renamed the timeline."""
    found = NAME.search(timeline_name)
    if not found:
        return None
    path = folder / f"{found[0]}.json"
    if not path.exists():
        raise PlanError(f"the timeline {timeline_name} was built from {path}, which is gone. Choose a plan to compare with: --plan <file>")
    return path


def latest_version(folder: Path) -> Path:
    versions = _by_number(folder)
    if not versions:
        raise PlanError(f"no edit plan in {folder}, run the plan command first")
    return versions[max(versions)]
