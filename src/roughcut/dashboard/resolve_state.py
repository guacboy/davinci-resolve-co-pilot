"""What is open in Resolve. Runs as its own process, because a dialog in Resolve can keep a call from ever coming back."""

import json
import subprocess
import sys
from dataclasses import asdict, dataclass, field

from roughcut.errors import BuildError, ResolveUnavailable
from roughcut.resolve.bridge import connect
from roughcut.resolve.project import timelines
from roughcut.resolve.subtitles import check_font

ANSWER_SECONDS = 20
STUDIO = "DaVinci Resolve Studio"


@dataclass(frozen=True)
class ResolveState:
    problem: str | None = None
    version: str = ""
    is_studio: bool = False
    font_problem: str | None = None
    open_project: str | None = None
    open_timeline: str | None = None
    timelines: list[str] = field(default_factory=list)  # of the open project
    projects: list[str] = field(default_factory=list)  # of the folder that is open in the project manager


def look() -> ResolveState:
    try:
        resolve = connect()
    except ResolveUnavailable as error:
        return ResolveState(problem=str(error))
    manager = resolve.GetProjectManager()
    project = manager.GetCurrentProject()
    timeline = project.GetCurrentTimeline() if project else None
    try:
        check_font(resolve)
        font_problem = None
    except BuildError as error:
        font_problem = str(error)
    return ResolveState(
        version=resolve.GetVersionString(),
        is_studio=resolve.GetProductName() == STUDIO,
        font_problem=font_problem,
        open_project=project.GetName() if project else None,
        open_timeline=timeline.GetName() if timeline else None,
        timelines=[item.GetName() for item in timelines(project)] if project else [],
        projects=sorted(manager.GetProjectListInCurrentFolder() or [], key=str.lower),
    )


def ask_resolve() -> ResolveState:
    try:
        result = subprocess.run(
            [sys.executable, "-m", __name__], capture_output=True, encoding="utf-8", timeout=ANSWER_SECONDS, stdin=subprocess.DEVNULL,
        )
        # Resolve can print lines of its own before the answer.
        return ResolveState(**json.loads(result.stdout.splitlines()[-1]))
    except subprocess.TimeoutExpired:
        return ResolveState(problem="Resolve does not answer. Close any dialog that is open in it")
    except (IndexError, ValueError, TypeError):
        return ResolveState(problem="Resolve could not be asked. Restart it and check again")


if __name__ == "__main__":
    print(json.dumps(asdict(look())))
