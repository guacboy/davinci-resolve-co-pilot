"""Whether everything the program needs is there, with what to do when it is not."""

import json
import os
import shutil
import sys
from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Literal

from pydantic import BaseModel

from roughcut.config import Config, load_config
from roughcut.dashboard.resolve_state import ResolveState, ask_resolve
from roughcut.errors import ConfigError, StyleGuideError
from roughcut.style_guide import load_style_guide
from roughcut.video import sound_folders

SERVER = "roughcut.mcp_server"
FOLDER_NAMES = {"sfx": "sound effects", "music": "music", "png": "PNG", "green_screen": "green screen"}


class Check(BaseModel):
    name: str
    state: Literal["ok", "warning", "error"]  # an error stops the rough cut, a warning only a part of it
    text: str
    fix: str = ""
    to_copy: str = ""


def run_checks(config_path: Path, ask: Callable[[], ResolveState] = ask_resolve) -> list[Check]:
    config: Config | None = None
    try:
        config = load_config(config_path)
        settings = [Check(name="Settings", state="ok", text=str(config_path)), _library(config)]
    except ConfigError as error:
        fix = "Fix the line that is named, or ask Claude." if config_path.exists() else "Choose your library folders below and save them."
        settings = [Check(name="Settings", state="error", text=str(error) if config_path.exists() else "There is no config.yaml yet.", fix=fix)]
    with ThreadPoolExecutor() as pool:
        resolve, graphics = pool.submit(ask), pool.submit(_graphics)
        checks = [*settings, _ffmpeg(), *_resolve(resolve.result()), graphics.result(), _claude(config_path)]
    if config:
        checks += [_style_guide(config), _summaries(config)]
    return checks


def _library(config: Config) -> Check:
    missing = [f"{FOLDER_NAMES[name]}: {folder}" for name, folder in sound_folders(config).items() if not folder.is_dir()]
    if missing:
        return Check(name="Library folders", state="error", text="Not found:\n" + "\n".join(missing), fix="Connect the drive, or choose the folders again below.")
    return Check(name="Library folders", state="ok", text="All four folders are there.")


def _ffmpeg() -> Check:
    missing = [name for name in ("ffmpeg", "ffprobe") if not shutil.which(name)]
    if missing:
        return Check(name="ffmpeg", state="error", text=f"{' and '.join(missing)} not found.", fix="Install ffmpeg, add it to PATH and restart the dashboard.")
    return Check(name="ffmpeg", state="ok", text="Installed.")


def _resolve(state: ResolveState) -> list[Check]:
    if state.problem:
        return [Check(name="DaVinci Resolve", state="warning", text=state.problem, fix="Needed to build and finish timelines, not to set up a video.")]
    if not state.is_studio:
        return [Check(name="DaVinci Resolve", state="error", text=f"Version {state.version} is not the Studio version.", fix="Scripting needs DaVinci Resolve Studio.")]
    font = Check(name="Subtitle font", state="ok", text="Open Sans ExtraBold is installed.")
    if state.font_problem:
        font = Check(name="Subtitle font", state="warning", text="Open Sans ExtraBold is missing.", fix="Install it from fonts.google.com/specimen/Open+Sans and restart Resolve.")
    return [Check(name="DaVinci Resolve", state="ok", text=f"Studio {state.version}, open project: {state.open_project or 'none'}."), font]


def _graphics() -> Check:
    # Slow to load, and only this check needs it.
    from roughcut.ingest.transcribe import cuda_ready

    if cuda_ready():
        return Check(name="Graphics card", state="ok", text="Speech recognition uses it.")
    return Check(name="Graphics card", state="warning", text="Speech recognition would run on the processor and take much longer.", fix="Needs an NVIDIA card, its driver and an installed DaVinci Resolve.")


def _claude(config_path: Path) -> Check:
    wanted = {"command": Path(sys.executable).as_posix(), "args": ["-m", SERVER, "--config", config_path.absolute().as_posix()]}
    entries = [entry for path in _claude_files() for entry in _entries(path)]
    if any(_same(entry, wanted) for entry in entries):
        return Check(name="Claude Desktop", state="ok", text="Connected to this folder.")
    return Check(
        name="Claude Desktop", state="warning",
        text="Connected to another folder or Python." if entries else "Not connected yet.",
        fix="In Claude Desktop, open Settings > Developer > Edit Config, add this entry, then quit and reopen the app.",
        to_copy=json.dumps({"mcpServers": {"roughcut": wanted}}, indent=2),
    )


def _claude_files() -> list[Path]:
    """Where the versions of Claude Desktop keep their settings."""
    name = "claude_desktop_config.json"
    local, roaming = Path(os.environ.get("LOCALAPPDATA", "")), Path(os.environ.get("APPDATA", ""))
    return [
        roaming / "Claude" / name,
        *local.glob(f"Claude-Data/*/{name}"),
        *local.glob(f"Packages/Claude_*/LocalCache/Roaming/Claude/{name}"),
    ]


def _entries(path: Path) -> list[dict]:
    """Only the ones that start this program. Others can hold passwords and are not looked at."""
    try:
        servers = json.loads(path.read_text(encoding="utf-8-sig"))["mcpServers"].values()
    except (OSError, ValueError, KeyError, AttributeError, TypeError):
        return []
    return [server for server in servers if isinstance(server, dict) and isinstance(server.get("args"), list) and SERVER in server["args"]]


def _same(entry: dict, wanted: dict) -> bool:
    def paths(server: dict) -> list[str]:
        return [os.path.normcase(os.path.abspath(str(value))) for value in (server.get("command", ""), server["args"][-1])]

    return paths(entry) == paths(wanted)


def _style_guide(config: Config) -> Check:
    fix = 'In a new chat, write: "Sync my style guide to roughcut."'
    try:
        guide = load_style_guide(config.workspace_dir)
    except StyleGuideError as error:
        return Check(name="Style guide", state="warning", text=str(error), fix=fix)
    if not guide:
        return Check(name="Style guide", state="warning", text="Not synced yet.", fix=fix)
    if not guide.is_as_synced:
        return Check(name="Style guide", state="warning", text=f"The copy of {guide.saved} was edited by hand.", fix=fix)
    return Check(name="Style guide", state="ok", text=f"Synced on {guide.saved}, {len(guide.text)} characters. Sync again after you change the skill.")


def _summaries(config: Config) -> Check:
    if not config.summarizer:
        return Check(name="Chapter summaries", state="ok", text="Turned off, so chapters show their first words.")
    missing = [str(path) for path in (config.summarizer.server, config.summarizer.model) if not path.is_file()]
    if missing:
        return Check(name="Chapter summaries", state="warning", text="Not found:\n" + "\n".join(missing), fix="Download the model as README.md says, or remove summarizer from config.yaml.")
    return Check(name="Chapter summaries", state="ok", text="The local model is there.")
