"""Access to the project the user has open."""

from roughcut.errors import BuildError


def open_project(resolve, project_name: str):
    """Switching projects could discard unsaved work, so the user opens the project."""
    project = resolve.GetProjectManager().GetCurrentProject()
    if not project or project.GetName() != project_name:
        current = project.GetName() if project else "nothing"
        raise BuildError(f"open the project {project_name} in Resolve first (open now: {current})")
    return project


def timelines(project) -> list:
    return [project.GetTimelineByIndex(index) for index in range(1, project.GetTimelineCount() + 1)]
