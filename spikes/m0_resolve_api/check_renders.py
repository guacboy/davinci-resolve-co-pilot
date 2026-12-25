"""Decode the spike renders and compare every frame and beep with what the timeline says."""

import array
import json
import math
import subprocess
from concurrent.futures import ThreadPoolExecutor
from fractions import Fraction
from pathlib import Path

from make_media import BAR_COUNT, FRAME_BITS, OUT_DIR, RECORDINGS

TIMELINE_FPS = 60
SAMPLE_RATE = 48000
WINDOW = 48  # 1 ms
TONES = {"mix": 440, "mic": 1000, "game": 2500, "sfx_short": 5000, "sfx_long": 6000}
SOURCE_RATES = {name: (number, float(Fraction(rate))) for number, (name, rate, _) in RECORDINGS.items()}


def decode(*args: str) -> bytes:
    return subprocess.run(["ffmpeg", "-loglevel", "error", *args, "-"], check=True, capture_output=True).stdout


def read_barcodes(path: Path) -> list[tuple[int, int]]:
    raw = decode("-i", str(path), "-vf", f"scale={BAR_COUNT}:1:flags=area,format=gray", "-f", "rawvideo")
    codes = [sum(1 << bit for bit in range(BAR_COUNT) if raw[i + bit] > 127) for i in range(0, len(raw), BAR_COUNT)]
    return [(code >> FRAME_BITS, code & ((1 << FRAME_BITS) - 1)) for code in codes]


def tone_envelope(path: Path, frequency: int) -> list[float]:
    """RMS of one tone per millisecond, aligned to the container clock."""
    band = f"aresample=async=1:first_pts=0,bandpass=f={frequency}:width_type=h:w=300,bandpass=f={frequency}:width_type=h:w=300"
    samples = array.array("h", decode("-i", str(path), "-vn", "-af", band, "-ac", "1", "-ar", str(SAMPLE_RATE), "-f", "s16le"))
    return [math.sqrt(sum(v * v for v in samples[i:i + WINDOW]) / WINDOW) for i in range(0, len(samples) - WINDOW + 1, WINDOW)]


def active_ranges(envelope: list[float]) -> list[tuple[float, float]]:
    """Ranges in seconds where the tone is above a third of its peak."""
    threshold, ranges, start = max(envelope, default=0) / 3, [], None
    if threshold < 100:
        return []
    for ms, level in enumerate(envelope + [0.0]):
        if level > threshold and start is None:
            start = ms
        elif level <= threshold and start is not None:
            if ms - start > 20:
                ranges.append((start / 1000, ms / 1000))
            start = None
    return ranges


def check(job: dict) -> dict:
    path = next((OUT_DIR / "renders").glob(job["file"] + ".*"))
    report = {"tones": {name: active_ranges(tone_envelope(path, hz)) for name, hz in TONES.items()}}
    if job["file"] == "library":
        return report

    shown = read_barcodes(path)
    errors, wrong_recording, beep_offsets = [], 0, []
    mic_starts = [start for start, _ in report["tones"].pop("mic")]
    for item in job["items"]:
        number, rate = SOURCE_RATES[item["name"]]
        first, last = (int(frame - job["origin"]) for frame in item["timeline"])
        source_start = item["source"][0]
        for frame in range(first, min(last, len(shown))):
            expected = source_start + math.floor((frame - first) * rate / TIMELINE_FPS + 1e-6)
            recording, seen = shown[frame]
            wrong_recording += recording != number
            errors.append(seen - expected)
        # Beeps start on whole source seconds, so each one has a known timeline position.
        begin, length = source_start / rate, (last - first) / TIMELINE_FPS
        for second in range(math.ceil(begin), math.ceil(begin + length - 0.1)):
            expected_at = first / TIMELINE_FPS + second - begin
            nearest = min(mic_starts, key=lambda start: abs(start - expected_at), default=math.inf)
            beep_offsets.append(round((nearest - expected_at) * 1000))
    report["frames"] = {"rendered": len(shown), "compared": len(errors), "wrong_recording": wrong_recording}
    report["frame_error_counts"] = {error: errors.count(error) for error in sorted(set(errors))}
    report["beep_offsets_ms"] = beep_offsets
    return report


def main() -> None:
    results = json.loads((OUT_DIR / "results.json").read_text(encoding="utf-8"))
    jobs = {name: value for name, value in results["render"].items() if isinstance(value, dict)}
    with ThreadPoolExecutor(max_workers=3) as pool:
        reports = dict(zip(jobs, pool.map(check, jobs.values())))
    (OUT_DIR / "render_check.json").write_text(json.dumps(reports, indent=1), encoding="utf-8")
    for name, report in reports.items():
        print(name, json.dumps(report, indent=None))


if __name__ == "__main__":
    main()
