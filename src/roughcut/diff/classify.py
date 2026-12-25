"""Tell what a clip is by the folder its file is in."""

import os
from pathlib import Path

from roughcut.config import Config, Project
from roughcut.schemas.final_cut import ClipKind


def folder_kinds(config: Config, project: Project) -> dict[Path, ClipKind]:
    library = config.library
    folders: dict[Path | None, ClipKind] = {
        library.sfx_dir: "sfx",
        library.music_dir: "music",
        library.png_dir: "png",
        library.green_screen_dir: "green_screen",
        project.voiceover_dir: "voiceover",
        # These hold no library media, so their files stay unknown inside a library folder too.
        project.raw_footage_dir: "unknown",
        project.final_video_dir: "unknown",
    }
    return {folder: kind for folder, kind in folders.items() if folder}


def path_key(path: Path | str) -> str:
    return os.path.normcase(os.path.abspath(path))


def classify(path: Path, folders: dict[Path, ClipKind]) -> ClipKind:
    """The most specific folder decides. A file outside all of them is unknown."""
    by_key = {path_key(folder): kind for folder, kind in folders.items()}
    for parent in Path(path_key(path)).parents:
        if str(parent) in by_key:
            return by_key[str(parent)]
    return "unknown"
