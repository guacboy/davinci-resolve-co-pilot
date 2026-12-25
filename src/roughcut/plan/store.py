"""Numbered plan files. A saved version is never changed."""

import re
from pathlib import Path

from roughcut.errors import PlanError
from roughcut.schemas.edit_plan import EditPlan

VERSION = re.compile(r"edit_plan_v(\d{3,})\.json")
NAME = re.compile(r"edit_plan_v\d{3,}")


def _versions(folder: Path) -> dict[int, Path]:
    matches = ((VERSION.fullmatch(path.name), path) for path in folder.glob("edit_plan_v*.json"))
    return {int(match[1]): path for match, path in matches if match}


def save_new_version(plan: EditPlan, folder: Path) -> Path:
    path = folder / f"edit_plan_v{max(_versions(folder), default=0) + 1:03d}.json"
    plan.save(path)
    return path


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
    versions = _versions(folder)
    if not versions:
        raise PlanError(f"no edit plan in {folder}, run the plan command first")
    return versions[max(versions)]
