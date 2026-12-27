"""Sounds in a project with the frame rate of the recordings, which is how the user works. Needs ROUGHCUT_RESOLVE_TESTS=1."""

import subprocess

from scratch import SCRATCH, live

from roughcut.media.probe import probe_recording
from roughcut.plan.sounds import place_sounds
from roughcut.plan.spans import Span
from roughcut.resolve.build_timeline import build_timeline
from roughcut.schemas.edit_plan import Sfx

pytestmark = live

# Lengths that end between two frames, at usual sample rates.
SOUNDS = {"a.wav": (0.508, 44100), "b.wav": (0.0251, 48000), "c.mp3": (1.013, 44100), "d.flac": (0.7499, 48000), "e.m4a": (0.333, 48000)}


def test_whole_sounds_at_60_fps(resolve, make_obs_file, tmp_path):
    project = resolve.GetProjectManager().GetCurrentProject()
    assert project.SetSetting("timelineFrameRate", "60")
    recording = probe_recording(make_obs_file(tmp_path / "clip.mkv", seconds=8, size="640x360"), "rec01")
    for name, (seconds, rate) in SOUNDS.items():
        source = f"sine=frequency=440:sample_rate={rate}:duration={seconds}"
        subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, str(tmp_path / name)], check=True)
    sfx = [Sfx(id="rec01_seg_0001", file=name, reason="test", recording="rec01", at=1.5 * number) for number, name in enumerate(SOUNDS)]
    spans = [Span(recording, 0, 480)]
    sounds = place_sounds(sfx, spans, {name: [(0.0, seconds)] for name, (seconds, _) in SOUNDS.items()}, tmp_path)
    build_timeline(resolve, SCRATCH, "sounds", spans, tmp_path / "backup", sounds=sounds)
    items = project.GetCurrentTimeline().GetItemListInTrack("audio", 4)
    assert [(item.GetName(), item.GetStart() - 216000) for item in items] == [(name, 90 * number) for number, name in enumerate(SOUNDS)]
    for item, (name, (seconds, _)) in zip(items, SOUNDS.items()):
        extra = item.GetDuration() - seconds * 60
        assert 0 <= extra <= 2, f"{name} is {extra:.2f} frames longer than its file"


def test_parts_of_one_file(resolve, make_obs_file, tmp_path):
    """The second part reaches the end of its file, so rounding up must not ask for more than there is."""
    project = resolve.GetProjectManager().GetCurrentProject()
    assert project.SetSetting("timelineFrameRate", "60")
    recording = probe_recording(make_obs_file(tmp_path / "clip.mkv", seconds=8, size="640x360"), "rec01")
    source = "sine=frequency=440:sample_rate=44100:duration=3.008"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", source, str(tmp_path / "parts.wav")], check=True)
    parts = [(0.508, 1.0), (2.491, 3.008)]
    sfx = [Sfx(id="rec01_seg_0001", file="parts.wav", part=number, reason="test", recording="rec01", at=2 * number) for number in (1, 2)]
    spans = [Span(recording, 0, 480)]
    build_timeline(resolve, SCRATCH, "parts", spans, tmp_path / "backup", sounds=place_sounds(sfx, spans, {"parts.wav": parts}, tmp_path))
    items = project.GetCurrentTimeline().GetItemListInTrack("audio", 4)
    assert [item.GetStart() - 216000 for item in items] == [120, 240]
    for item, (start, end) in zip(items, parts, strict=True):
        assert abs(item.GetSourceStartFrame() - start * 60) <= 1
        assert -1 <= item.GetDuration() - (end - start) * 60 <= 2
