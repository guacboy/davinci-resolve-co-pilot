"""List the sound files of a library folder. The files are only read."""

import json
import subprocess
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from roughcut.errors import LibraryError, RecordingError
from roughcut.ingest.loudness import find_sounds, measure_levels
from roughcut.intervals import Interval
from roughcut.media.audio import SAMPLE_RATE, decode_sound
from roughcut.schemas.sound_library import LibrarySound, SoundLibrary

# Measured in Resolve 21.2.2. It refuses the second group.
SOUND_TYPES = {".wav", ".mp3", ".flac", ".m4a", ".aac", ".aif", ".aiff"}
REFUSED_TYPES = {".ogg", ".opus", ".wma"}
READERS = 6  # files measured at the same time


def scan_library(folder: Path, list_path: Path, others: Iterable[Path] = (), has_parts: bool = False) -> tuple[SoundLibrary, list[str]]:
    """Update the list with new, changed and deleted files. Also returns a line for each file that cannot be used.

    Folders in others have their own role, so their files are left out when they are inside this one.
    With has_parts, the separate sounds in each file are found as well.
    """
    if not folder.is_dir():
        raise LibraryError(f"the library folder {folder} does not exist")
    # A damaged list stops the scan, because the user's tags are in it.
    known = SoundLibrary.load(list_path).sounds if list_path.exists() else []
    by_name = {sound.name: sound for sound in known}
    nested = [other for other in others if other != folder and other.is_relative_to(folder)]
    files, problems = [], []
    for path in sorted(folder.rglob("*")):
        kind = path.suffix.lower()
        if kind not in SOUND_TYPES | REFUSED_TYPES or path.name.startswith(".") or any(map(path.is_relative_to, nested)) or not path.is_file():
            continue
        if kind in REFUSED_TYPES:
            problems.append(f"{path.relative_to(folder).as_posix()}: Resolve cannot import {kind}, convert it to .wav")
        else:
            files.append(path)

    # A file that is gone was probably renamed when another one has its size and time.
    present = {path.relative_to(folder).as_posix() for path in files}
    gone = {(sound.file_size, sound.modified_ns): sound for sound in known if sound.name not in present}

    def read(path: Path) -> LibrarySound | None:
        name, file = path.relative_to(folder).as_posix(), path.stat()
        stamp = (file.st_size, file.st_mtime_ns)
        # A renamed file keeps its tag, and so does one that was replaced by a new version.
        before = by_name.get(name) or gone.get(stamp)
        is_unchanged = before and (before.file_size, before.modified_ns) == stamp
        duration = before.duration if is_unchanged else _duration(path)
        if not duration:
            return None
        heard = before.model_dump(include={"suggestion", "suggested_by", "parts"}) if is_unchanged else {}
        if has_parts and heard.get("parts") is None:
            heard["parts"] = _parts(path, duration)
        return LibrarySound(name=name, duration=duration, tag=before.tag if before else None, file_size=stamp[0], modified_ns=stamp[1], **heard)

    with ThreadPoolExecutor(READERS) as pool:
        found = list(pool.map(read, files))
    problems += [f"{path.relative_to(folder).as_posix()}: holds no readable sound" for path, sound in zip(files, found) if not sound]
    library = SoundLibrary(sounds=[sound for sound in found if sound])
    if library.sounds != known or not list_path.exists():
        library.save(list_path)
    return library, problems


def _parts(path: Path, duration: float) -> list[Interval]:
    try:
        samples = decode_sound(path)
    except RecordingError:
        return []
    return [(start, min(end, duration)) for start, end in find_sounds(measure_levels(samples, len(samples) / SAMPLE_RATE)) if start < duration]


def _duration(path: Path) -> float | None:
    command = ["ffprobe", "-v", "error", "-select_streams", "a:0", "-show_entries", "stream=codec_type:format=duration", "-of", "json", str(path)]
    result = subprocess.run(command, capture_output=True, stdin=subprocess.DEVNULL, encoding="utf-8", errors="replace")
    if result.returncode:
        return None
    found = json.loads(result.stdout)
    seconds = float(found.get("format", {}).get("duration", 0))
    return round(seconds, 3) if found.get("streams") and seconds >= 0.001 else None
