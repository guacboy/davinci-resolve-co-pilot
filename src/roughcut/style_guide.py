"""The local copy of the user's style guide, which is written in a Claude skill this program cannot read."""

import hashlib
import os
import re
from collections import Counter
from dataclasses import dataclass
from datetime import date
from pathlib import Path

from roughcut.errors import StyleGuideError

HEADER = re.compile(r"<!-- style guide of (\d{4}-\d{2}-\d{2}), version ([0-9a-f]{12}) -->\n")
LONGEST_GUIDE = 200_000  # characters
MUCH_SHORTER = 0.8  # share of the earlier length


@dataclass(frozen=True)
class StyleGuide:
    text: str
    saved: str  # date
    is_as_synced: bool  # false when somebody edited the file

    @property
    def version(self) -> str:
        """Follows from the text, so it is also right after an edit by hand."""
        return _version(self.text)

    def describe(self) -> str:
        first, last = _edges(self.text)
        edited = "" if self.is_as_synced else "\nwarning: the file was edited by hand after this date"
        return f"version {self.version} of {self.saved}, {len(self.text)} characters\nfirst line: {first}\nlast line: {last}{edited}"


def folder(workspace_dir: Path) -> Path:
    return workspace_dir / "style_guide"


def load_style_guide(workspace_dir: Path) -> StyleGuide | None:
    """The newest copy, or None before the first sync."""
    path = folder(workspace_dir) / "style_guide_snapshot.md"
    try:
        content = path.read_bytes().decode("utf-8")
    except FileNotFoundError:
        return None
    except (OSError, UnicodeDecodeError) as error:
        raise StyleGuideError(f"{path}: cannot be read, sync the style guide again") from error
    content = content.replace("\r\n", "\n")
    header = HEADER.match(content)
    if not header:
        raise StyleGuideError(f"{path}: its first line is damaged, sync the style guide again")
    text = content[header.end():]
    return StyleGuide(text, header[1], _version(text) == header[2])


def style_guide_version(workspace_dir: Path) -> str | None:
    """For plans and labels. They matter more than a damaged copy, and get_style_guide_version reports that one."""
    try:
        guide = load_style_guide(workspace_dir)
    except StyleGuideError:
        return None
    return guide.version if guide else None


def save_style_guide(workspace_dir: Path, text: str) -> str:
    """Save the text as it is, and answer with what the user needs to see that nothing is missing."""
    text = text.replace("\r\n", "\n")
    if not text.strip():
        raise StyleGuideError("the style guide is empty, nothing was saved")
    if len(text) > LONGEST_GUIDE:
        raise StyleGuideError(f"the style guide has {len(text)} characters, more than {LONGEST_GUIDE}. Nothing was saved")
    try:
        before = load_style_guide(workspace_dir)
    except StyleGuideError:
        before = None  # this sync repairs it
    guide = StyleGuide(text, date.today().isoformat(), is_as_synced=True)
    if before and before.text == text and before.is_as_synced:
        return f"nothing changed, this is still {before.describe()}"
    target = folder(workspace_dir)
    try:
        content = f"<!-- style guide of {guide.saved}, version {guide.version} -->\n{text}".encode()
        # Plans name the version they were made with, so every version stays.
        for path in (target / "versions" / f"{guide.version}.md", target / "style_guide_snapshot.md"):
            path.parent.mkdir(parents=True, exist_ok=True)
            partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
            partial.write_bytes(content)
            os.replace(partial, path)
    except (OSError, UnicodeEncodeError) as error:
        raise StyleGuideError(f"the style guide could not be saved: {error}") from error
    return "\n".join([f"saved {guide.describe()}", *_changes(before, guide)])


def _changes(before: StyleGuide | None, after: StyleGuide) -> list[str]:
    if not before:
        return ["this is the first version"]
    old, new = Counter(before.text.splitlines()), Counter(after.text.splitlines())
    removed, added = (old - new).total(), (new - old).total()
    lines = [f"compared with version {before.version} ({len(before.text)} characters): {removed} lines removed, {added} lines added"]
    if not removed and not added and before.text != after.text:
        lines.append("only the order of the lines or the line breaks at the end changed")
    if len(after.text) < MUCH_SHORTER * len(before.text):
        lines.append("warning: this is much shorter than before. Check that the whole style guide was sent")
    return lines


def _edges(text: str) -> tuple[str, str]:
    lines = [line for line in text.splitlines() if line.strip()] or [""]
    return lines[0], lines[-1]


def _version(text: str) -> str:
    return hashlib.sha256(text.encode("utf-8", "replace")).hexdigest()[:12]
