"""Run the commands of a video one at a time, and tell what is done."""

import os
import subprocess
import sys
from collections import deque
from datetime import datetime
from pathlib import Path
from threading import Lock, Thread
from typing import Literal

from pydantic import BaseModel, ValidationError

from roughcut.errors import RoughcutError
from roughcut.mcp_server.director import PLANNER
from roughcut.media.recordings import find_recordings
from roughcut.plan.store import latest_version
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.final_cut import FinalCut
from roughcut.video import Video

Step = Literal["read", "build", "finish", "diff"]
MOST_LINES = 400
LAST_JOB = "last_step.json"


class Job(BaseModel):
    video: str  # the name of the settings file
    step: Step
    state: Literal["running", "done", "failed", "stopped"] = "running"
    lines: list[str] = []


class Progress(BaseModel):
    """Read from the files each time, so commands typed in a terminal count as well."""

    footage: Literal["missing", "changed", "ready"] = "missing"
    plan: str | None = None
    is_directed: bool = False
    script: str | None = None
    saved_edit: str | None = None  # the timeline that training learns from
    problems: list[str] = []


class Runner:
    """At most one step runs, because they share the graphics card and Resolve."""

    def __init__(self, config_path: Path):
        self.config_path = config_path
        self.lock = Lock()
        self.job: Job | None = None
        self.process: subprocess.Popen | None = None
        self.lines: deque[str] = deque(maxlen=MOST_LINES)

    @property
    def is_busy(self) -> bool:
        return self.job is not None and self.job.state == "running"

    def now(self) -> Job | None:
        """The running step, or the last one since the dashboard was started."""
        with self.lock:
            return self.job.model_copy(update={"lines": list(self.lines)}) if self.job else None

    def forget(self, name: str) -> None:
        """A new video with the same name must not show the log of a deleted one."""
        with self.lock:
            if self.job and self.job.video == name and not self.is_busy:
                self.job = None

    def start(self, name: str, step: Step, settings: Path, workspace: Path) -> None:
        with self.lock:
            if self.is_busy:
                raise RoughcutError(f"{self.job.video} is still busy with another step. Wait for it or stop it")
            try:
                workspace.mkdir(parents=True, exist_ok=True)
            except OSError as error:
                raise RoughcutError(f"{workspace} cannot be created ({error.strerror})") from error
            command = [sys.executable, "-m", "roughcut.cli", step, str(settings), "--config", str(self.config_path)]
            self.process = subprocess.Popen(
                command, stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, encoding="utf-8", errors="replace",
                env=os.environ | {"PYTHONUTF8": "1", "PYTHONUNBUFFERED": "1"}, cwd=self.config_path.parent,
            )
            self.job = Job(video=name, step=step)
            self.lines.clear()
        Thread(target=self._follow, args=(self.process, workspace), daemon=True).start()

    def stop(self) -> None:
        with self.lock:
            if not self.is_busy:
                return
            self.job.state = "stopped"
            # ffmpeg and the local model run as children of the step, and have to end with it.
            subprocess.run(["taskkill", "/T", "/F", "/PID", str(self.process.pid)], capture_output=True, stdin=subprocess.DEVNULL)

    def _follow(self, process: subprocess.Popen, workspace: Path) -> None:
        for line in process.stdout:
            with self.lock:
                if self.process is process:
                    self.lines.append(line.rstrip())
        failed = process.wait()
        with self.lock:
            if self.process is not process:
                return  # it was stopped, and the next step has started
            if not self.job:
                return  # the video was deleted
            if self.job.state == "running":
                self.job.state = "failed" if failed else "done"
            text = self.job.model_copy(update={"lines": list(self.lines)}).model_dump_json()
        try:  # for a page that is opened after the dashboard has ended
            (workspace / LAST_JOB).write_text(text, encoding="utf-8")
        except OSError:
            pass  # the open page has it already, or the video was deleted


def last_job(workspace: Path) -> Job | None:
    try:
        return Job.model_validate_json((workspace / LAST_JOB).read_bytes())
    except (OSError, ValidationError):
        return None


def progress_of(video: Video) -> Progress:
    found, problems = Progress(), []
    try:
        if video.index_path.exists():
            found.footage = "ready" if _is_same_footage(video) else "changed"
    except RoughcutError as error:
        found.footage = "changed"
        problems.append(str(error))
    if found.footage != "missing":
        try:
            path = latest_version(video.plans)
            plan = EditPlan.load(path)
            found.plan, found.is_directed = path.stem.removeprefix("edit_plan_"), plan.planner.name == PLANNER
            scripts = [video.find_script(folder, path) for folder in (video.script_dir, video.workspace)]
            found.script = next((str(script) for script, is_there in scripts if is_there), None)
        except RoughcutError as error:
            problems.append(str(error))
    edit = video.workspace / "final_cut.json"
    if edit.exists():
        try:
            found.saved_edit = f"{FinalCut.load(edit).timeline}, saved on {datetime.fromtimestamp(edit.stat().st_mtime):%Y-%m-%d}"
        except RoughcutError:
            found.saved_edit = "a file that cannot be read"
    found.problems = problems
    return found


def _is_same_footage(video: Video) -> bool:
    known = [(item.recording.path, item.recording.file_size, item.recording.modified_ns) for item in video.load_index().recordings]
    files = [(path, path.stat()) for path in find_recordings(video.project.raw_footage_dir, video.project.recording_order)]
    return known == [(path, stat.st_size, stat.st_mtime_ns) for path, stat in files]
