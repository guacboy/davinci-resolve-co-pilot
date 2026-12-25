"""The only module that imports DaVinciResolveScript."""

import sys

from roughcut.errors import ResolveUnavailable

MODULES_DIR = r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules"


def connect():
    """Return the running Resolve application."""
    if MODULES_DIR not in sys.path:
        sys.path.append(MODULES_DIR)
    try:
        import DaVinciResolveScript
    except ImportError as error:
        raise ResolveUnavailable(f"the Resolve scripting module cannot be loaded: {error}") from error
    resolve = DaVinciResolveScript.scriptapp("Resolve")
    if not resolve:
        raise ResolveUnavailable(
            "Resolve is not reachable. Open it and set Preferences > System > General > External scripting to Local"
        )
    return resolve
