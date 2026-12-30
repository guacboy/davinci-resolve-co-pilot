"""Access to the project the user has open."""

from datetime import datetime
from pathlib import Path

from roughcut.errors import BuildError


def open_project(resolve, project_name: str):
    """Switching projects could discard unsaved work, so the user opens the project."""
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project or project.GetName() != project_name:
        current = project.GetName() if project else "nothing"
        raise BuildError(f"open the project {project_name} in Resolve first (open now: {current})")
    return project


def open_timeline(resolve, project_name: str):
    timeline = open_project(resolve, project_name).GetCurrentTimeline()
    if not timeline:
        raise BuildError("open the timeline you have edited in Resolve first")
    return timeline


def timelines(project) -> list:
    return [project.GetTimelineByIndex(index) for index in range(1, project.GetTimelineCount() + 1)]


def back_up(manager, project_name: str, backup_dir: Path) -> None:
    backup_dir.mkdir(parents=True, exist_ok=True)
    path = backup_dir / f"{datetime.now():%Y-%m-%d %H-%M-%S}.drp"
    if not manager.ExportProject(project_name, str(path), False) or not path.is_file():
        raise BuildError(f"the project backup failed, so nothing was changed. A new project has to be saved in Resolve once: {path}")


def free_name(project, wanted: str) -> str:
    taken = {timeline.GetName() for timeline in timelines(project)}
    name, copy = wanted, 1
    while name in taken:
        copy += 1
        name = f"{wanted} ({copy})"
    return name
