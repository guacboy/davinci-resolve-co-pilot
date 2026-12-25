"""The scratch project every live test works in.

It is deleted afterwards. The tests refuse to start when another project is open or a scratch project
is left over from an earlier run.
"""

import pytest
from scratch import PLACEHOLDER, SCRATCH

from roughcut.resolve.bridge import connect

EMPTY_PROJECT = "Untitled Project"


def is_empty(project) -> bool:
    root = project.GetMediaPool().GetRootFolder()
    contents = project.GetTimelineCount() or root.GetClipList() or root.GetSubFolderList()
    return project.GetName() == EMPTY_PROJECT and not contents


@pytest.fixture(scope="module")
def resolve():
    found = connect()
    manager = found.GetProjectManager()
    current = manager.GetCurrentProject()
    if current and not is_empty(current):
        pytest.exit(f"close the open project first: {current.GetName()}", returncode=1)
    leftovers = {SCRATCH, PLACEHOLDER} & set(manager.GetProjectListInCurrentFolder())
    if leftovers:
        pytest.exit(f"delete these projects first: {leftovers}", returncode=1)
    project = manager.CreateProject(SCRATCH)
    assert project, "Resolve did not create the scratch project"
    assert manager.SaveProject()  # Resolve cannot export a project that was never saved
    yield found
    placeholder = manager.CreateProject(PLACEHOLDER)
    manager.CloseProject(project)
    manager.DeleteProject(SCRATCH)
    manager.CloseProject(placeholder)
    # A placeholder that was never saved disappears on its own.
    if PLACEHOLDER in manager.GetProjectListInCurrentFolder():
        manager.DeleteProject(PLACEHOLDER)
    assert not {SCRATCH, PLACEHOLDER} & set(manager.GetProjectListInCurrentFolder())
