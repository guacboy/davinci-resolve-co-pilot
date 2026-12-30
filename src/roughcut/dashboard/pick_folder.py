"""Ask for a folder with the normal Windows window. A page in the browser cannot see full paths.

Runs as its own process, because the window needs a main thread.
"""

import ctypes
import json
import subprocess
import sys
from pathlib import Path
from threading import Lock

from roughcut.errors import RoughcutError

WAIT_SECONDS = 600
_open = Lock()


def pick_folder(title: str, start: str) -> str | None:
    """None when the user cancels."""
    if not _open.acquire(blocking=False):
        raise RoughcutError("a folder window is already open, maybe behind another window")
    try:
        result = subprocess.run(
            [sys.executable, "-m", __name__, title, start], capture_output=True, encoding="utf-8", timeout=WAIT_SECONDS, stdin=subprocess.DEVNULL,
        )
    except subprocess.TimeoutExpired:
        return None
    finally:
        _open.release()
    if result.returncode:
        raise RoughcutError("the folder window could not be opened. Paste the path instead")
    return json.loads(result.stdout) or None


def _ask(title: str, start: str) -> str:
    from tkinter import Tk, filedialog

    ctypes.windll.shcore.SetProcessDpiAwareness(1)
    root = Tk()
    root.withdraw()
    root.attributes("-topmost", True)  # otherwise it opens behind the browser
    near = next((folder for folder in (Path(start), *Path(start).parents) if start and folder.is_dir()), None)
    return filedialog.askdirectory(parent=root, title=title, initialdir=near, mustexist=True)


if __name__ == "__main__":
    print(json.dumps(_ask(*sys.argv[1:3])))
