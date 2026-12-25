"""Generate synthetic OBS-style recordings and library files for the Resolve API spike.

Every video frame carries its own frame number as a 16-bar barcode, and every
audio track has its own tone, so a render can be traced back to its source.
"""

import subprocess
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

OUT_DIR = Path(__file__).parent / "out"
MEDIA_DIR = OUT_DIR / "media"

WIDTH, HEIGHT = 640, 360
BAR_COUNT = 16
FRAME_BITS = 13  # the remaining 3 bars hold the recording number
SECONDS = 20

# OBS layout: track 1 = mic + game mix, track 2 = mic, track 3 = game.
# The mic beeps for the first 100 ms of every second, which gives a sync reference.
TRACK_TONES = {
    "mix": "0.40*sin(2*PI*440*t)",
    "mic": "0.20*sin(2*PI*1000*t)*lt(mod(t,1),0.1)",
    "game": "0.05*sin(2*PI*2500*t)",
}

# number -> (file name, frame rate, extra video filter)
RECORDINGS = {
    1: ("2026-01-01 10-00-00.mkv", "60", ""),
    2: ("2026-01-01 10-30-00.mp4", "60", ""),
    3: ("2026-01-01 11-00-00.mkv", "30", ""),
    4: ("2026-01-01 11-30-00.mkv", "60000/1001", ""),
    # Variable frame rate: half the frames are missing between 5 s and 8 s.
    5: ("2026-01-01 12-00-00.mp4", "60", ",select='not(between(t,5,8)*mod(n,2))'"),
}


def run_ffmpeg(*args: str) -> None:
    subprocess.run(["ffmpeg", "-hide_banner", "-loglevel", "error", "-y", *args], check=True)


def make_recording(number: int, name: str, rate: str, extra_filter: str) -> None:
    bar_width = WIDTH // BAR_COUNT
    code = f"(N+{number << FRAME_BITS})"
    barcode = f"geq=lum='if(bitand(floor({code}/pow(2,floor(X/{bar_width}))),1),235,16)':cb=128:cr=128"
    inputs = ["-f", "lavfi", "-i", f"color=black:s={WIDTH}x{HEIGHT}:r={rate}:d={SECONDS},format=yuv420p,{barcode}{extra_filter}"]
    maps = ["-map", "0:v"]
    for index, tone in enumerate(TRACK_TONES.values(), start=1):
        inputs += ["-f", "lavfi", "-i", f"aevalsrc='{tone}|{tone}':s=48000:d={SECONDS}"]
        maps += ["-map", f"{index}:a"]
    run_ffmpeg(
        *inputs, *maps,
        "-c:v", "libx264", "-preset", "veryfast", "-crf", "16", "-g", "120",
        "-fps_mode", "vfr" if extra_filter else "cfr",
        "-c:a", "aac", "-b:a", "160k",
        str(MEDIA_DIR / name),
    )


def make_library() -> None:
    run_ffmpeg("-f", "lavfi", "-i", "sine=frequency=5000:sample_rate=48000:duration=0.5", str(MEDIA_DIR / "sfx_short.wav"))
    run_ffmpeg("-f", "lavfi", "-i", "sine=frequency=6000:sample_rate=44100:duration=3", str(MEDIA_DIR / "sfx_long.wav"))
    run_ffmpeg("-f", "lavfi", "-i", "color=red@0.5:s=200x200,format=rgba", "-frames:v", "1", str(MEDIA_DIR / "overlay.png"))
    run_ffmpeg("-f", "lavfi", "-i", "color=0x00FF00:s=640x360:r=30:d=3", "-c:v", "libx264", "-pix_fmt", "yuv420p", str(MEDIA_DIR / "green_screen.mp4"))


def main() -> None:
    MEDIA_DIR.mkdir(parents=True, exist_ok=True)
    # Three at a time leaves processor headroom for Resolve.
    with ThreadPoolExecutor(max_workers=3) as pool:
        jobs = [pool.submit(make_recording, number, *spec) for number, spec in RECORDINGS.items()]
        jobs.append(pool.submit(make_library))
        for job in jobs:
            job.result()
    print(f"media ready in {MEDIA_DIR}")


if __name__ == "__main__":
    main()
