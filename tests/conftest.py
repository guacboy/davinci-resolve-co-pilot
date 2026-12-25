"""Fixtures shared by every test folder."""

import os
import subprocess
from pathlib import Path

import pytest

GIT_CONFIG = """[user]
    name = Test
    email = test@example.invalid
[init]
    defaultBranch = main
"""


@pytest.fixture(scope="session")
def repo_root() -> Path:
    return Path(__file__).resolve().parents[1]


@pytest.fixture(scope="session")
def git(tmp_path_factory):
    """Run git without the user's settings.

    GIT_* variables are dropped because git sets them while the pre-push hook runs this suite, and
    they would point the temporary repositories back at the real one.
    """
    config = tmp_path_factory.mktemp("git") / "gitconfig"
    config.write_text(GIT_CONFIG, encoding="utf-8")
    base_env = {name: value for name, value in os.environ.items() if not name.startswith(("GIT_", "PYTEST_"))}
    base_env |= {"GIT_CONFIG_GLOBAL": str(config), "GIT_CONFIG_NOSYSTEM": "1"}

    def run(cwd: Path, *args, check: bool = True, **env: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            ["git", *map(str, args)], cwd=cwd, env=base_env | env, check=check,
            capture_output=True, encoding="utf-8", errors="replace", timeout=60,
        )

    return run


@pytest.fixture(scope="session")
def make_obs_file():
    """Write a small recording: video plus three stereo tracks (mix, mic, game).

    mic and game are ffmpeg expressions of t. Uncompressed audio keeps loud and quiet edges exact.
    """
    def make(
        path: Path, *, seconds: float = 2, rate: str = "60", mic: str = "0", game: str = "0", tracks: int = 3,
        videos: int = 1, size: str = "64x64", video_filter: str = "null", audio_seconds: float | None = None,
        output: tuple[str, ...] = (),
    ) -> Path:
        inputs, maps = [], []
        for _ in range(videos):
            inputs += ["-f", "lavfi", "-i", f"color=gray:s={size}:r={rate}:d={seconds},{video_filter}"]
        for sound in (f"({mic})+({game})", mic, game, "0")[:tracks]:
            inputs += ["-f", "lavfi", "-i", f"aevalsrc='{sound}|{sound}':s=48000:d={audio_seconds or seconds}"]
        for index in range(videos + tracks):
            maps += ["-map", str(index)]
        codec = ["-c:v", "libx264", "-preset", "ultrafast", "-pix_fmt", "yuv420p", "-fps_mode", "passthrough"]
        audio = ["-c:a", "aac" if path.suffix.lower() == ".mp4" else "pcm_s16le"]
        subprocess.run(["ffmpeg", "-v", "error", "-y", *inputs, *maps, *codec, *audio, *output, str(path)], check=True)
        return path

    return make


@pytest.fixture(scope="session")
def remux_to_mp4():
    """Copy the video of an .mkv into an .mp4, which keeps its frame times rounded to 1 ms."""
    def remux(source: Path) -> Path:
        target = source.with_suffix(".mp4")
        command = ["ffmpeg", "-v", "error", "-i", str(source), "-map", "0", "-c:v", "copy", "-c:a", "aac", str(target)]
        subprocess.run(command, check=True)
        return target

    return remux


@pytest.fixture(scope="session")
def run_suggested_repair():
    """Run the ffmpeg command from an error message, exactly as a user would paste it."""
    def run(message: str) -> Path:
        command = message[message.index("ffmpeg -i"):]
        subprocess.run(command, check=True, capture_output=True, stdin=subprocess.DEVNULL)
        return Path(command.split('"')[-2])

    return run
