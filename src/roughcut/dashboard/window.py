"""Show the dashboard in a window of its own, and put a shortcut to it on the desktop."""

import os
import subprocess
import sys
import webbrowser
from pathlib import Path

from roughcut.errors import RoughcutError

NAME = "Roughcut"
ICON = Path(__file__).with_name("icon.ico")
# The values come in as environment variables, so no character in a path can end the script early.
SHORTCUT = """
$ErrorActionPreference = 'Stop'
$path = Join-Path ([Environment]::GetFolderPath('Desktop')) ($env:ROUGHCUT_NAME + '.lnk')
$link = (New-Object -ComObject WScript.Shell).CreateShortcut($path)
$link.TargetPath = $env:ROUGHCUT_PYTHON
$link.Arguments = $env:ROUGHCUT_ARGUMENTS
$link.WorkingDirectory = $env:ROUGHCUT_FOLDER
$link.IconLocation = $env:ROUGHCUT_ICON
$link.Save()
"""


def open_window(url: str) -> None:
    """In Edge without tabs or an address bar, or as a normal page in the default browser."""
    for root in filter(None, map(os.environ.get, ("PROGRAMFILES(X86)", "PROGRAMFILES"))):
        edge = Path(root) / "Microsoft/Edge/Application/msedge.exe"
        if edge.is_file():
            subprocess.Popen([edge, f"--app={url}", "--window-size=1280,900"])
            return
    webbrowser.open(url)


def add_shortcut(config_path: Path) -> None:
    """Replaces an earlier one, so it is also the repair after the folder was moved."""
    values = {
        "ROUGHCUT_NAME": NAME,
        "ROUGHCUT_PYTHON": str(Path(sys.executable).with_name("pythonw.exe")),
        "ROUGHCUT_ARGUMENTS": subprocess.list2cmdline(["-m", "roughcut.dashboard", "--config", str(config_path)]),
        "ROUGHCUT_FOLDER": str(config_path.parent),
        "ROUGHCUT_ICON": str(ICON),
    }
    command = ["powershell", "-NoProfile", "-NonInteractive", "-Command", SHORTCUT]
    if subprocess.run(command, env=os.environ | values, capture_output=True, stdin=subprocess.DEVNULL).returncode:
        raise RoughcutError("Windows did not create the shortcut")
