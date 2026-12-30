"""Move files and folders to the Recycle Bin of Windows, so a mistake can be undone."""

import ctypes
from ctypes import wintypes
from pathlib import Path

from roughcut.errors import RoughcutError

DELETE = 3
SILENT, NO_QUESTIONS, TO_BIN, NO_ERROR_WINDOW, ASK_BEFORE_LOSING = 0x4, 0x10, 0x40, 0x400, 0x4000


class _Operation(ctypes.Structure):
    _fields_ = [
        ("window", wintypes.HWND), ("what", wintypes.UINT), ("source", ctypes.c_void_p), ("target", ctypes.c_void_p),
        ("flags", ctypes.c_ushort), ("was_stopped", wintypes.BOOL), ("names", ctypes.c_void_p), ("title", wintypes.LPCWSTR),
    ]


def recycle(paths: list[Path]) -> None:
    """Windows asks first when something does not fit into the bin and would be gone for good."""
    # The list ends with an empty name. The buffer adds the second zero itself.
    names = ctypes.create_unicode_buffer("".join(f"{path.absolute()}\0" for path in paths))
    operation = _Operation(what=DELETE, source=ctypes.addressof(names), flags=SILENT | NO_QUESTIONS | TO_BIN | NO_ERROR_WINDOW | ASK_BEFORE_LOSING)
    failed = ctypes.windll.shell32.SHFileOperationW(ctypes.byref(operation))
    left = [path.name for path in paths if path.exists()]
    if failed or operation.was_stopped or left:
        raise RoughcutError(f"Windows could not move everything to the Recycle Bin. Close programs that use these files and try again. Still there: {', '.join(left) or 'nothing'}")
