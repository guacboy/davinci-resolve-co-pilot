"""Read the facts about a recording that later stages depend on."""

import json
import subprocess
from fractions import Fraction
from math import floor
from pathlib import Path

from roughcut.errors import RecordingError
from roughcut.schemas.recording import Recording
from roughcut.timebase import frame_to_seconds, snap_rate

AUDIO_TRACKS = 3  # mic and game mix, mic, game
FRAME_TOLERANCE = 0.2  # stored lengths are rounded, .mkv to 1 ms, so a full frame can look slightly short
# Resolve reads these as 59.94 and 24 fps when an .mp4 holds rounded frame times, and shows the wrong frames.
MISREAD_RATES = (Fraction(60), Fraction(24000, 1001))


def probe_recording(path: Path, recording_id: str) -> Recording:
    streams = read_streams(path)
    video = [stream for stream in streams if stream["codec_type"] == "video"]
    audio = [stream for stream in streams if stream["codec_type"] == "audio"]
    if len(video) != 1:
        raise RecordingError(f"{path.name}: expected 1 video track, found {len(video)}")
    if len(audio) != AUDIO_TRACKS:
        raise RecordingError(
            f"{path.name}: expected {AUDIO_TRACKS} audio tracks (mix, mic, game), found {len(audio)}. "
            "Check the recording tracks in the OBS output settings"
        )
    rate = snap_rate(Fraction(video[0]["r_frame_rate"]))
    if rate in MISREAD_RATES and _has_rounded_times(video[0], rate):
        raise RecordingError(
            f"{path.name}: Resolve would read the wrong frame rate, because remuxing to .mp4 rounded the frame times. "
            f"Use the original .mkv if you have it, or repair this file. {_remux_hint(path)}"
        )
    # The container can run longer than the video track, and a cut past the last frame breaks the timeline.
    frame_count = floor(float(video_seconds(path, video[0]) * rate) + FRAME_TOLERANCE)
    if frame_count < 1:
        raise RecordingError(f"{path.name}: the video track is empty")
    file = path.stat()
    return Recording(
        id=recording_id,
        path=path.absolute(),
        frame_rate=rate,
        frame_count=frame_count,
        duration=frame_to_seconds(frame_count, rate),
        width=video[0]["width"],
        height=video[0]["height"],
        variable_rate=snap_rate(Fraction(video[0]["avg_frame_rate"])) != rate,
        file_size=file.st_size,
        modified_ns=file.st_mtime_ns,
    )


def layout_warnings(recordings: list[Recording]) -> list[str]:
    """Differences that still build but deserve a look."""
    first = recordings[0]
    warnings = []
    for recording in recordings:
        name = recording.path.name
        if recording.variable_rate:
            warnings.append(f"{name}: variable frame rate, frames can be off by one")
        if recording.frame_rate != first.frame_rate:
            warnings.append(f"{name}: {recording.rate_name} fps, but {first.path.name} is {first.rate_name} fps")
        if (recording.width, recording.height) != (first.width, first.height):
            warnings.append(f"{name}: {recording.width}x{recording.height}, but {first.path.name} is {first.width}x{first.height}")
    return warnings


def read_streams(path: Path) -> list[dict]:
    command = ["ffprobe", "-v", "error", "-show_streams", "-of", "json", str(path)]
    result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode:
        raise RecordingError(f"{path.name}: cannot be read, it may be damaged or still recording\n{result.stderr.strip()}")
    return json.loads(result.stdout)["streams"]


def video_seconds(path: Path, stream: dict) -> Fraction:
    if "duration" in stream:
        # Resolve counts frames from the start of the file, also when the video starts later.
        return Fraction(stream["duration"]) + max(Fraction(stream.get("start_time", 0)), Fraction(0))
    # Matroska keeps the length of each track in a tag such as 01:02:03.456000000
    tag = stream.get("tags", {}).get("DURATION")
    if not tag:
        raise RecordingError(f"{path.name}: has no length, so the recording was cut off. {_remux_hint(path)}")
    hours, minutes, seconds = tag.split(":")
    return int(hours) * 3600 + int(minutes) * 60 + Fraction(seconds)


def _has_rounded_times(stream: dict, rate: Fraction) -> bool:
    """True for an .mp4 whose clock cannot hold the length of one frame exactly.

    Matroska always rounds to 1 ms, but it also stores the frame length, which Resolve uses.
    """
    return "duration" in stream and (1 / (Fraction(stream["time_base"]) * rate)).denominator != 1


def _remux_hint(path: Path) -> str:
    """Always to .mkv: a remux to .mp4, also the one in OBS, rounds the frame times."""
    fixed = path.with_name(f"{path.stem} remuxed.mkv")
    return (
        'Remux it with this command and move the old file out of the folder: '
        f'ffmpeg -i "{path}" -map 0:v -map 0:a -c copy "{fixed}"'
    )
