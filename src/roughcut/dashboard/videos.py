"""The settings of the videos: list them, check their recordings, and save what the user enters."""

import re
import unicodedata
from concurrent.futures import ThreadPoolExecutor
from contextlib import suppress
from itertools import count
from pathlib import Path, PureWindowsPath
from threading import Lock

import cv2
from pydantic import BaseModel, Field

from roughcut.config import Project, check_folders, folder_name, load_config, load_project
from roughcut.dashboard.recycle_bin import recycle
from roughcut.dashboard.settings_file import change_settings, read_settings, save_settings
from roughcut.errors import ConfigError, RecordingError
from roughcut.media.frames import READERS, STILL_HEIGHT, STILL_WIDTH, read_frame
from roughcut.media.probe import layout_warnings, probe_recording
from roughcut.media.recordings import find_recordings, list_recordings, recorded_at
from roughcut.media.webcam import find_webcam
from roughcut.schemas.base import Box
from roughcut.schemas.recording import Recording
from roughcut.video import clock

EXAMPLE = "example"
# Settings from before memes had one folder. The normal loader refuses them.
OLD_FOLDERS = re.compile(r"^[ \t]+(png_dir|green_screen_dir)[ \t]*:.*(\r?\n|$)", re.MULTILINE)
# Folders of the workspace that do not belong to one video.
SHARED_FOLDERS = ("evaluation", "library", "references", "style_guide", "training")

LONGEST_ID = 60  # it is part of many file paths


class VideoForm(BaseModel):
    """What the user enters. The settings file decides whether it is valid."""

    video_id: str
    resolve_project_name: str
    raw_footage_dir: str
    video_dir: str = ""
    voiceover_dir: str = ""
    final_video_dir: str = ""
    recording_order: list[str] = []


class LibraryForm(BaseModel):
    sfx_dir: str
    music_dir: str
    memes_dir: str
    youtube_dir: str = ""


class FileReport(BaseModel):
    name: str
    is_used: bool
    length: str = ""
    rate: str = ""
    size: str = ""
    problem: str | None = None


class FolderReport(BaseModel):
    files: list[FileReport] = Field(description="the used ones in playback order, then the others")
    problems: list[str]
    warnings: list[str]


class Videos:
    """The settings files next to config.yaml."""

    def __init__(self, config_path: Path):
        self.config_path = config_path.absolute()
        self.folder = self.config_path.parent / "projects"
        self.saving = Lock()  # two windows can save the same file

    def names(self) -> list[str]:
        """Newest first."""
        files = [path for path in self.folder.glob("*.yaml") if path.stem.lower() != EXAMPLE]
        return [path.stem for path in sorted(files, key=lambda path: path.stat().st_birthtime, reverse=True)]

    def load(self, name: str) -> Project:
        return load_project(self.settings_path(name))

    def create(self, form: VideoForm) -> str:
        """Without an ID, the video is named after its folder."""
        with self.saving:  # two windows can choose the same name
            if not form.video_id and _slashes(form.video_dir):
                form = form.model_copy(update={"video_id": self._free_id(form.video_dir)})
            if form.video_id.lower() == EXAMPLE:
                raise ConfigError("example is the name of the template, choose another one")
            if form.video_id.lower() in SHARED_FOLDERS:
                raise ConfigError(f"{form.video_id} is a folder of the program itself, choose another name")
            try:
                path = self.folder / f"{folder_name(form.video_id)}.yaml"
            except ValueError as error:
                raise ConfigError(f"the name {error}") from error
            # A file that was renamed by hand still uses the workspace folder of its ID.
            other = next((name for name in self.names() if self._id_of(name) == form.video_id.lower()), None)
            if other and other.lower() != path.stem.lower():
                raise ConfigError(f"the settings file {other}.yaml already uses the name {form.video_id}")
            save_settings(path, change_settings("", _values(form)), self._check_project, is_new=True)
            return path.stem

    def change(self, name: str, form: VideoForm) -> None:
        path = self.settings_path(name)
        with self.saving:
            before = _values(form_of(self.load(name)))
            # The ID names the folder with the transcripts and plans, so it stays.
            changed = {key: value for key, value in _values(form).items() if value != before[key] and key != "video_id"}
            save_settings(path, change_settings(read_settings(path), changed), self._check_project)

    def set_webcam(self, name: str, box: Box) -> None:
        path = self.settings_path(name)
        with self.saving:
            save_settings(path, change_settings(read_settings(path), {"webcam": box}), load_project)

    def library(self) -> LibraryForm | None:
        """None while there is no config.yaml."""
        if not self.config_path.exists():
            return None
        config = load_config(self.config_path)
        folders = {name: folder.as_posix() for name, folder in config.library}
        return LibraryForm(**folders, youtube_dir=config.youtube_dir.as_posix() if config.youtube_dir else "")

    def start_folder(self) -> str:
        """Where a folder window opens when the field is empty."""
        try:
            library = self.library()
        except ConfigError:
            library = None
        return library.youtube_dir if library else ""

    def set_library(self, form: LibraryForm) -> None:
        with self.saving:
            is_new = not self.config_path.exists()
            source = self.config_path.with_name("config.example.yaml") if is_new else self.config_path
            try:
                before = self.library()
            except ConfigError:
                before = None  # this save can be the repair
            values = {name: _slashes(folder) for name, folder in form}
            changed = {
                name if name == "youtube_dir" else f"library.{name}": folder
                for name, folder in values.items() if not before or folder != getattr(before, name)
            }
            save_settings(self.config_path, change_settings(OLD_FOLDERS.sub("", read_settings(source)), changed), load_config, is_new)

    def workspace(self, project: Project) -> Path:
        return load_config(self.config_path).workspace_dir / project.video_id

    def delete(self, name: str) -> None:
        """Move the settings and everything the program made for the video to the Recycle Bin. Nothing of the user is touched."""
        path = self.settings_path(name)
        with self.saving:
            paths = [path]
            try:
                project = self.load(name)
            except ConfigError:
                project = None  # without its ID, the folder in the workspace is not known
            if project and self.config_path.exists():
                workspace = self.workspace(project)
                own = [folder for folder in self._user_folders() if folder.is_relative_to(workspace)]
                if own:
                    raise ConfigError(f"{own[0]} is inside the folder that would be deleted. Move it somewhere else first")
                is_shared = project.video_id.lower() in SHARED_FOLDERS or any(
                    self._id_of(other) == project.video_id.lower() for other in self.names() if other != name
                )
                if workspace.is_dir() and not is_shared:
                    paths.insert(0, workspace)
            recycle(paths)

    def _free_id(self, folder: str) -> str:
        plain = unicodedata.normalize("NFKD", Path(_slashes(folder)).name).encode("ascii", "ignore").decode().lower()
        base = re.sub(r"[^a-z0-9]+", "-", plain).strip("-")[:LONGEST_ID].strip("-") or "video"
        taken = {EXAMPLE, *SHARED_FOLDERS, *(name.lower() for name in self.names()), *(self._id_of(name) for name in self.names())}
        workspace = load_config(self.config_path).workspace_dir if self.config_path.exists() else None
        for number in count(1):
            video_id = base if number == 1 else f"{base}-{number}"
            # A folder without settings can hold the plans of an earlier video.
            if video_id not in taken and not PureWindowsPath(video_id).is_reserved() and not (workspace and (workspace / video_id).exists()):
                return video_id

    def _user_folders(self) -> list[Path]:
        """Every folder in the settings, of all videos, except the workspace."""
        config = load_config(self.config_path)
        folders = [config.youtube_dir, *(folder for _, folder in config.library), *(reference.folder for reference in config.references)]
        for name in self.names():
            with suppress(ConfigError):
                folders += [folder for key, folder in self.load(name) if key.endswith("_dir")]
        return [folder for folder in folders if folder]

    def _id_of(self, name: str) -> str | None:
        try:
            return self.load(name).video_id.lower()
        except ConfigError:
            return None  # the list shows what is wrong with it

    def settings_path(self, name: str) -> Path:
        if name not in self.names():
            raise ConfigError(f"there is no video {name}")
        return self.folder / f"{name}.yaml"

    def _check_project(self, path: Path) -> None:
        project = load_project(path)
        if self.config_path.exists():
            check_folders(load_config(self.config_path), project)


def form_of(project: Project) -> VideoForm:
    return VideoForm(**{
        name: value.as_posix() if isinstance(value, Path) else value or "" if name.endswith("_dir") else value
        for name, value in project if name != "webcam"
    })


def _values(form: VideoForm) -> dict[str, object]:
    return {name: _slashes(value) if name.endswith("_dir") else value for name, value in form}


def _slashes(folder: str) -> str:
    """Also without the quotes that Windows adds with Copy as path."""
    return folder.strip().strip('"').replace("\\", "/")


def review_folder(folder: str, order: list[str]) -> FolderReport:
    """What the user should know about the recordings before they are used."""
    path = Path(_slashes(folder))
    if not path.is_absolute():
        raise RecordingError("choose a folder with its full path, like D:/YouTube/Raw Footage/My Video")
    found = list_recordings(path)
    problems = []
    try:
        chosen = find_recordings(path, order)
    except RecordingError as error:
        problems.append(str(error))
        by_name = {file.name.lower(): file for file in found}
        wanted = dict.fromkeys(name.lower() for name in order)
        chosen = [by_name[name] for name in wanted if name in by_name] if order else sorted(found, key=recorded_at)
    others = sorted((file for file in found if file not in chosen), key=recorded_at)
    with ThreadPoolExecutor(READERS) as pool:
        probed = list(pool.map(_probe, [*chosen, *others]))
    usable = [item for item in probed[:len(chosen)] if isinstance(item, Recording)]
    files = [_report(file, item, number < len(chosen)) for number, (file, item) in enumerate(zip([*chosen, *others], probed))]
    return FolderReport(files=files, problems=problems, warnings=layout_warnings(usable) if usable else [])


def _probe(path: Path) -> Recording | str:
    try:
        return probe_recording(path, "rec01")
    except RecordingError as error:
        return str(error)


def _report(path: Path, probed: Recording | str, is_used: bool) -> FileReport:
    if isinstance(probed, str):
        return FileReport(name=path.name, is_used=is_used, problem=probed)
    return FileReport(name=path.name, is_used=is_used, length=clock(probed.duration), rate=f"{probed.rate_name} fps", size=f"{probed.width}x{probed.height}")


def recordings_of(project: Project) -> list[Recording]:
    paths = find_recordings(project.raw_footage_dir, project.recording_order)
    return [probe_recording(path, f"rec{number:02d}") for number, path in enumerate(paths, start=1)]


def webcam_box(project: Project) -> list[float] | None:
    return find_webcam(recordings_of(project))


def still(project: Project, share: float) -> bytes:
    """A frame of the longest recording as .jpg. The share is how far into it."""
    recording = max(recordings_of(project), key=lambda item: item.duration)
    frame = read_frame(recording.path, recording.duration * share, STILL_WIDTH, STILL_HEIGHT)
    if frame is None:
        raise RecordingError(f"no picture could be read from {recording.path.name}")
    return cv2.imencode(".jpg", frame)[1].tobytes()
