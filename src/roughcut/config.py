"""Load config.yaml (shared settings) and projects/<video_id>.yaml (settings for one video)."""

import os
import unicodedata
from pathlib import Path, PureWindowsPath
from typing import Annotated, TypeVar

import yaml
from pydantic import AfterValidator, BaseModel, BeforeValidator, ConfigDict, Field, ValidationError, ValidationInfo, field_validator

from roughcut.errors import ConfigError
from roughcut.schemas.base import Box

FORBIDDEN_IN_NAMES = '<>:"/\\|?*'
NO_BREAK_SPACE = "\xa0"


class _Loader(yaml.SafeLoader):
    """YAML keeps the last of two equal keys without a word, so repeated keys are refused here."""

    def construct_mapping(self, node: yaml.MappingNode, deep: bool = False) -> dict:
        seen = set()
        for key, _ in node.value:
            if not isinstance(key, yaml.ScalarNode):
                continue
            if key.value in seen:
                raise yaml.MarkedYAMLError(problem=f"{key.value} is set more than once", problem_mark=key.start_mark)
            seen.add(key.value)
        return super().construct_mapping(node, deep)


def _is_invisible(character: str) -> bool:
    """In double quotes, YAML turns \\n, \\P, \\N, \\L and \\_ into characters like these."""
    return character == NO_BREAK_SPACE or unicodedata.category(character) in ("Cc", "Zl", "Zp")


def _readable_path(value: object, info: ValidationInfo) -> Path:
    if not isinstance(value, str) or not value.strip():
        raise ValueError("needs a folder path in quotes")
    drive = PureWindowsPath(value.strip())
    if any(map(_is_invisible, value)) or (drive.drive and not drive.root):
        raise ValueError("is damaged by its backslashes, use forward slashes")
    # Relative paths count from the settings file, so the working directory does not matter.
    return Path(os.path.abspath(info.context["base_dir"] / value.strip()))


def folder_name(value: str) -> str:
    if not value.strip() or value != value.strip() or value.endswith("."):
        raise ValueError("cannot be empty, start or end with a space, or end with a dot")
    if any(character in FORBIDDEN_IN_NAMES or ord(character) < 32 for character in value):
        raise ValueError(f"is used as a folder name and cannot contain any of {FORBIDDEN_IN_NAMES}")
    if PureWindowsPath(value).is_reserved():
        raise ValueError("is a device name in Windows and cannot be a folder")
    return value


def _none_if_empty(value: object) -> object:
    return None if value == "" else value


Folder = Annotated[Path, BeforeValidator(_readable_path)]
OptionalFolder = Annotated[Folder | None, BeforeValidator(_none_if_empty)]


class Settings(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True, allow_inf_nan=False)


class Library(Settings):
    sfx_dir: Folder
    music_dir: Folder
    memes_dir: Folder  # images, green screen effects and clips


class DeadAir(Settings):
    mic_silence_db: float = Field(-42.0, ge=-90, le=0)
    min_silence_seconds: float = Field(0.4, ge=0.2, le=30)
    game_event_db: float = Field(9.0, gt=0, le=60)
    padding_ms: int = Field(40, ge=20, le=200)


class Transcription(Settings):
    model: str = "large-v3-turbo"
    language: str = "en"


class ModelFiles(Settings):
    server: Folder  # llama-server from llama.cpp
    model: Folder  # a .gguf file


class Summarizer(ModelFiles):
    """A small local model that writes a sentence or two about each chapter."""


class LocalPlanner(ModelFiles):
    """The model that makes plans on this computer."""

    adapter: OptionalFolder = None  # what training on the user's edits added, also a .gguf file


class Trainer(Settings):
    """What training needs. The planner has to use the same model as a .gguf file."""

    model: Folder  # a folder with the original model from Hugging Face
    converter: Folder  # convert_lora_to_gguf.py from the source code of llama.cpp


class ReferenceVideo(Settings):
    weight: float = Field(1.0, gt=0)
    hook_seconds: float | None = Field(None, ge=0)


class Reference(Settings):
    """A creator to learn from. Every video in the folder is measured."""

    creator: Annotated[str, AfterValidator(folder_name)]
    folder: Folder
    weight: float = Field(1.0, gt=0)
    videos: dict[str, ReferenceVideo] = {}  # by file name, only for videos that need other values


class Config(Settings):
    library: Library
    workspace_dir: Folder
    youtube_dir: OptionalFolder = None  # where the dashboard starts when the user chooses a folder
    dead_air: DeadAir = DeadAir()
    transcription: Transcription = Transcription()
    summarizer: Summarizer | None = None  # without it, chapters show their first words
    local_planner: LocalPlanner | None = None
    trainer: Trainer | None = None
    references: list[Reference] = []

    @field_validator("references")
    @classmethod
    def _creators_are_unique(cls, references: list[Reference]) -> list[Reference]:
        names = [reference.creator.lower() for reference in references]
        if len(set(names)) != len(names):
            raise ValueError("lists a creator more than once")
        return references


class Project(Settings):
    video_id: Annotated[str, AfterValidator(folder_name)]
    resolve_project_name: str = Field(min_length=1)
    raw_footage_dir: Folder
    video_dir: OptionalFolder = None  # gets the script. Can hold the other folders
    voiceover_dir: OptionalFolder = None
    final_video_dir: OptionalFolder = None
    recording_order: list[str] = []
    webcam: Box | None = None  # where the webcam is in the recordings, in percent


SettingsType = TypeVar("SettingsType", bound=Settings)


def load_config(path: Path | str) -> Config:
    config = _load(Path(path), Config)
    _reject_shared_folders(_config_folders(config))
    return config


def load_project(path: Path | str) -> Project:
    project = _load(Path(path), Project)
    _reject_shared_folders(_project_folders(project))
    return project


def check_folders(config: Config, project: Project) -> None:
    """Reject one folder with two roles across both files. Nested folders are fine."""
    _reject_shared_folders(_config_folders(config) | _project_folders(project))


def _config_folders(config: Config) -> dict[str, Path]:
    folders = {f"library.{name}": folder for name, folder in config.library}
    folders |= {f"references.{reference.creator}": reference.folder for reference in config.references}
    return folders | {"workspace_dir": config.workspace_dir}


def _project_folders(project: Project) -> dict[str, Path | None]:
    return {name: getattr(project, name) for name in ("raw_footage_dir", "voiceover_dir", "final_video_dir")}


def _reject_shared_folders(folders: dict[str, Path | None]) -> None:
    seen: dict[str, str] = {}
    for key, folder in folders.items():
        if folder is None:
            continue
        other = seen.setdefault(os.path.normcase(folder), key)
        if other != key:
            raise ConfigError(f"{other} and {key} point to the same folder: {folder}")


def _load(path: Path, model: type[SettingsType]) -> SettingsType:
    try:
        values = yaml.load(path.read_text(encoding="utf-8-sig"), Loader=_Loader)
    except OSError as error:
        raise ConfigError(f"{path}: cannot be read ({error.strerror})") from error
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path}: is not saved as UTF-8") from error
    except yaml.YAMLError as error:
        hint = " Use forward slashes in paths." if "escape" in str(error) else ""
        raise ConfigError(f"{path}: is not valid YAML.{hint}\n{error}") from error
    if not isinstance(values, dict):
        raise ConfigError(f"{path}: has no settings")
    try:
        return model.model_validate(values, context={"base_dir": path.absolute().parent})
    except ValidationError as error:
        problems = (f"{'.'.join(map(str, item['loc']))}: {item['msg']}" for item in error.errors())
        raise ConfigError(f"{path}:\n  " + "\n  ".join(problems)) from error
