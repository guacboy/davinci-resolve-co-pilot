"""Change single values in a settings file. Everything else in it stays, with the user's comments."""

import ctypes
import json
import msvcrt
import os
import time
from collections.abc import Callable
from ctypes import wintypes
from pathlib import Path
from uuid import uuid4

import yaml

from roughcut.errors import ConfigError

KERNEL = ctypes.WinDLL("kernel32", use_last_error=True)
KERNEL.SetFileTime.argtypes = [wintypes.HANDLE, *[ctypes.POINTER(wintypes.FILETIME)] * 3]
YEAR_1970 = 116_444_736_000_000_000  # in the clock of Windows, which counts 100 ns since 1601
TRIES, WAIT_SECONDS = 10, 0.05  # when another program has the file open for a moment
Change = tuple[int, int, str]  # from, to, and what is written there instead


def change_settings(text: str, changes: dict[str, object]) -> str:
    """The keys look like webcam or library.sfx_dir. Keys the file does not have yet are added."""
    try:
        root = yaml.compose(text, Loader=yaml.SafeLoader)
    except yaml.YAMLError as error:
        raise ConfigError(f"the settings file is not valid YAML, so nothing was changed\n{error}") from error
    if root is not None and not isinstance(root, yaml.MappingNode):
        raise ConfigError("the settings file has no settings, so nothing was changed")
    places: list[Change] = []
    new: dict[str, object] = {}
    keys = {key.value: (key, value) for key, value in root.value} if root else {}
    for key, value in changes.items():
        place = _place(text, root, key.split("."), json.dumps(value, ensure_ascii=False)) if root else None
        if place:
            places.append(place)
        else:
            _nest(new, key.split("."), value)
    for name in [name for name, value in new.items() if isinstance(value, dict) and name in keys]:
        key, value = keys[name]
        if value.value and value.tag != "tag:yaml.org,2002:null":
            continue  # something else is written there, which the check refuses
        colon = text.index(":", key.end_mark.index) + 1
        places.append((colon, max(colon, value.end_mark.index), "\n" + "".join(_lines(new.pop(name), "  ")).rstrip("\n")))
    for start, end, written in sorted(places, reverse=True):
        text = text[:start] + written + text[end:]
    if new:
        text = text + ("\n" if text and not text.endswith("\n") else "") + "".join(_lines(new))
    return text


def _place(text: str, node: yaml.MappingNode, names: list[str], written: str) -> Change | None:
    """Where the value belongs. None when it has to be added at the end of the file."""
    found = next(((key, value) for key, value in node.value if key.value == names[0]), None)
    if len(names) > 1:
        if not found or not isinstance(found[1], yaml.MappingNode) or not found[1].value:
            return None
        inside = _place(text, found[1], names[1:], written)
        if inside or len(names) > 2:
            return inside
        first = found[1].value[0][0].start_mark
        separator = ", " if found[1].flow_style else "\n" + " " * first.column
        return first.index, first.index, f"{names[1]}: {written}{separator}"
    if not found:
        return None
    key, value = found
    colon = text.index(":", key.end_mark.index) + 1
    if value.start_mark.index == value.end_mark.index:
        return colon, colon, f" {written}"  # nothing was written after the colon
    if isinstance(value, yaml.CollectionNode) and not value.flow_style:
        return colon, _end(value), f" {written}"
    return value.start_mark.index, value.end_mark.index, written


def _end(node: yaml.Node) -> int:
    """A list with dashes counts as ending at the next key, behind comments that are not part of it."""
    if isinstance(node, yaml.CollectionNode) and not node.flow_style:
        last = node.value[-1]
        return _end(last[1] if isinstance(last, tuple) else last)
    return node.end_mark.index


def _nest(target: dict, names: list[str], value: object) -> None:
    for name in names[:-1]:
        target = target.setdefault(name, {})
    target[names[-1]] = value


def _lines(settings: dict, indent: str = "") -> list[str]:
    lines = []
    for name, value in settings.items():
        if isinstance(value, dict):
            lines += [f"{indent}{name}:\n", *_lines(value, indent + "  ")]
        else:
            lines.append(f"{indent}{name}: {json.dumps(value, ensure_ascii=False)}\n")
    return lines


def read_settings(path: Path) -> str:
    try:
        return path.read_bytes().decode("utf-8-sig")
    except OSError as error:
        raise ConfigError(f"{path.name} cannot be read ({error.strerror})") from error
    except UnicodeDecodeError as error:
        raise ConfigError(f"{path.name} is not saved as UTF-8") from error


def save_settings(path: Path, text: str, check: Callable[[Path], object], is_new: bool = False) -> None:
    """Replace the file in one step, and only when the check can read the new one."""
    partial = path.with_name(f"{path.stem}.{uuid4().hex}.partial")
    try:
        path.parent.mkdir(parents=True, exist_ok=True)
        partial.write_bytes(text.encode("utf-8"))
        check(partial)
        if is_new:
            os.rename(partial, path)
        else:
            _set_creation_time(partial, path.stat().st_birthtime_ns)  # it sorts the videos
            _replace(partial, path)
    except ConfigError as error:
        raise ConfigError(str(error).replace(str(partial), path.name)) from error
    except FileExistsError as error:
        raise ConfigError(f"{path.name} already exists") from error
    except (OSError, UnicodeEncodeError) as error:
        raise ConfigError(f"{path.name} cannot be saved: {error}") from error
    finally:
        if partial.exists():  # unlink would fail on a name that Windows does not allow
            partial.unlink()


def _set_creation_time(path: Path, birthtime_ns: int) -> None:
    ticks = birthtime_ns // 100 + YEAR_1970
    with path.open("r+b") as file:
        created = wintypes.FILETIME(ticks & 0xFFFFFFFF, ticks >> 32)
        if not KERNEL.SetFileTime(msvcrt.get_osfhandle(file.fileno()), created, None, None):
            raise ctypes.WinError(ctypes.get_last_error())


def _replace(partial: Path, path: Path) -> None:
    """In one step, so the file is never missing."""
    for _ in range(TRIES - 1):
        try:
            os.replace(partial, path)
            return
        except PermissionError:
            time.sleep(WAIT_SECONDS)
    os.replace(partial, path)
