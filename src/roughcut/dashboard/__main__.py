"""Start the dashboard: python -m roughcut.dashboard --config config.yaml

With pythonw, as in the desktop shortcut, everything runs without a console window.
"""

import argparse
import ctypes
import http.client
import json
import os
import socket
import subprocess
import sys
import tempfile
import threading
import time
import urllib.request
from pathlib import Path

import uvicorn

from roughcut.dashboard.server import PAGE, Visitors, make_app
from roughcut.dashboard.steps import Runner
from roughcut.dashboard.window import NAME, open_window
from roughcut.errors import RoughcutError

PORTS = range(8765, 8770)
LONELY_SECONDS = 120  # without an open page, the server ends. A reload or a slow start is shorter
START_SECONDS = 15
LOG = Path(tempfile.gettempdir()) / "roughcut-dashboard.log"
# System proxies must not see requests to this computer.
LOCAL = urllib.request.build_opener(urllib.request.ProxyHandler({}))


def run_dashboard(config_path: Path) -> None:
    """Open the page, and serve it until its last window is closed."""
    config_path = config_path.absolute()
    if not (PAGE / "index.html").is_file():
        raise RoughcutError(f"the page is not built yet. Run this in {PAGE.parent}: npm install && npm run build")
    listener = None
    for port in PORTS:
        url = f"http://127.0.0.1:{port}"
        listener = _listen(port)
        if listener:
            break
        if _is_ours(url, config_path):
            open_window(url)
            return
    if not listener:
        raise RoughcutError(f"other programs use the ports {PORTS[0]} to {PORTS[-1]}")
    visitors, runner = Visitors(), Runner(config_path)
    server = uvicorn.Server(uvicorn.Config(make_app(config_path, visitors, runner, page=PAGE), log_level="warning", timeout_graceful_shutdown=2))
    threading.Thread(target=_end_when_lonely, args=(server, visitors, runner), daemon=True).start()
    open_window(url)
    print(f"dashboard: {url}\nclose its window to end it, or press Ctrl+C", flush=True)
    try:
        server.run(sockets=[listener])
    except KeyboardInterrupt:
        pass  # Ctrl+C, after the server has ended
    finally:
        runner.stop()


def _listen(port: int) -> socket.socket | None:
    """Only reachable from this computer. None when the port is taken."""
    listener = socket.socket()
    listener.setsockopt(socket.SOL_SOCKET, socket.SO_EXCLUSIVEADDRUSE, 1)
    try:
        listener.bind(("127.0.0.1", port))
        listener.listen()  # from now on, a page that opens early waits
    except OSError:
        listener.close()
        return None
    return listener


def _is_ours(url: str, config_path: Path) -> bool:
    try:
        with LOCAL.open(f"{url}/api/hello", timeout=2) as answer:
            told = json.load(answer)
            return told["program"] == "roughcut" and os.path.normcase(told["config"]) == os.path.normcase(config_path)
    except (OSError, ValueError, KeyError, TypeError, http.client.HTTPException):
        return False


def _end_when_lonely(server: uvicorn.Server, visitors: Visitors, runner: Runner) -> None:
    """A step goes on after the page is closed."""
    while runner.is_busy or visitors.gone_for() < LONELY_SECONDS:
        time.sleep(1)
    server.should_exit = True


def _start_hidden(arguments: list[str]) -> str | None:
    """Start again with a console that has no window. Without one, every ffmpeg call would show its own. Returns what went wrong."""
    with LOG.open("wb") as log:
        process = subprocess.Popen(
            [Path(sys.executable).with_name("python.exe"), "-m", __spec__.name.removesuffix(".__main__"), *arguments],
            stdin=subprocess.DEVNULL, stdout=log, stderr=subprocess.STDOUT, creationflags=subprocess.CREATE_NO_WINDOW,
        )
    try:
        failed = process.wait(START_SECONDS)
    except subprocess.TimeoutExpired:
        return None
    return LOG.read_text(encoding="utf-8", errors="replace")[-1500:] if failed else None


def main() -> int:
    parser = argparse.ArgumentParser(prog="python -m roughcut.dashboard", description="Set up your videos in a window.")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"), help="shared settings, with the projects folder next to it")
    options = parser.parse_args()
    if sys.stdout is None:  # pythonw
        problem = _start_hidden(sys.argv[1:])
        if problem:
            ctypes.windll.user32.MessageBoxW(None, problem, f"{NAME} did not start", 0x10)
        return 1 if problem else 0
    try:
        run_dashboard(options.config)
    except RoughcutError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
