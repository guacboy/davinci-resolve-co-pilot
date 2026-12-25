"""Find the recordings of one video and put them in playback order."""

import re
from datetime import datetime
from pathlib import Path

from roughcut.errors import RecordingError

EXTENSIONS = {".mkv", ".mp4"}
OBS_TIMESTAMP = re.compile(r"(?<!\d)(\d{4})-(\d\d)-(\d\d)[ _](\d\d)-(\d\d)-(\d\d)(?!\d)")


def list_recordings(folder: Path) -> list[Path]:
    """Every .mkv and .mp4 directly inside the folder. Subfolders are not searched."""
    if not folder.is_dir():
        raise RecordingError(f"recordings folder not found: {folder}")
    return list_videos(folder, EXTENSIONS)


def list_videos(folder: Path, extensions: set[str]) -> list[Path]:
    return [path for path in folder.iterdir() if path.is_file() and path.suffix.lower() in extensions]


def find_recordings(folder: Path, order: list[str]) -> list[Path]:
    """Return recordings in playback order.

    An empty order sorts by the OBS timestamp in the file name, then by creation time. A filled order
    is used as written, and files it leaves out are not part of the video.
    """
    found = list_recordings(folder)
    if order:
        return _in_manual_order(folder, found, order)
    if not found:
        raise RecordingError(f"no .mkv or .mp4 recordings in {folder}")
    _reject_copies(found)
    return sorted(found, key=lambda path: (recorded_at(path), path.stat().st_birthtime, path.name.lower()))


def recorded_at(path: Path) -> datetime:
    match = OBS_TIMESTAMP.search(path.name)
    if match:
        try:
            return datetime(*map(int, match.groups()))
        except ValueError:
            pass  # digits that are not a real date
    return datetime.fromtimestamp(path.stat().st_birthtime)


def _reject_copies(paths: list[Path]) -> None:
    stems: dict[str, Path] = {}
    for path in paths:
        twin = stems.setdefault(path.stem.lower(), path)
        if twin is not path:
            raise RecordingError(
                f"{twin.name} and {path.name} look like one recording saved twice (OBS remux). "
                "List only one of them in recording_order"
            )


def _in_manual_order(folder: Path, found: list[Path], order: list[str]) -> list[Path]:
    by_name = {path.name.lower(): path for path in found}
    names = [name.lower() for name in order]
    for name, original in zip(names, order):
        if name not in by_name:
            raise RecordingError(f"recording_order: {original} is not an .mkv or .mp4 in {folder}")
        if names.count(name) > 1:
            raise RecordingError(f"recording_order: {original} is listed more than once")
    chosen = [by_name[name] for name in names]
    _reject_copies(chosen)
    return chosen
