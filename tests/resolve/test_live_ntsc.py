"""The whole finish command in a 59.94 fps project with drop frame timecode. Only runs with ROUGHCUT_RESOLVE_TESTS=1."""

import subprocess

import pytest
from scratch import SCRATCH, live, places, rendered, timecode, track_named, white_area

from roughcut.media.probe import probe_recording
from roughcut.plan.music import Tune
from roughcut.plan.spans import Span
from roughcut.plan.zooms import webcam_view
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.finish_timeline import finish_timeline
from roughcut.schemas.edit_plan import Music, Subtitle, SubtitleLine, Zoom

pytestmark = live

RATE = 60000 / 1001
WEBCAM = [75, 75, 100, 100]


def test_everything_past_the_first_minute(resolve, make_obs_file, tmp_path):
    """Drop frame timecode skips numbers there. Frames and seconds of the recording are not whole."""
    project = resolve.GetProjectManager().GetCurrentProject()
    assert project.SetSetting("timelineFrameRate", "59.94")
    assert project.SetSetting("timelineDropFrameTimecode", "1")
    corner = "drawbox=x=480:y=270:w=160:h=90:c=white:t=fill"
    recording = probe_recording(make_obs_file(tmp_path / "ntsc.mkv", seconds=80, rate="60000/1001", size="640x360", video_filter=corner), "rec01")
    build_timeline(resolve, SCRATCH, "ntsc", [Span(recording, 0, 1800), Span(recording, 1900, 4700)], tmp_path / "backup")
    original = project.GetCurrentTimeline()
    assert original.GetSettings()["timelineDropFrameTimecode"] == "1" and ";" in original.GetStartTimecode()
    music = tmp_path / "calm.wav"
    subprocess.run(["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=frequency=440:sample_rate=44100:duration=60", "-ac", "2", str(music)], check=True)

    zoom = Zoom(id="rec01_seg_0001", size="medium", recording="rec01", start=64.0, end=66.0, at=64.0)
    tune = Music(id="rec01_seg_0002", to="rec01_seg_0002", file="calm.wav", recording="rec01", start=20.0, end=70.0, at=20.0)
    line = Subtitle(id="rec01_seg_0003", lines=[SubtitleLine(text="hi there", words=[(67.0, 68.0)])], recording="rec01", start=67.0, end=68.0, at=67.0)
    result = finish_timeline(
        resolve, SCRATCH, original, [(zoom, webcam_view(WEBCAM, "medium"))], [recording], tmp_path / "backup", [tune], {"calm.wav": Tune(music, 0.0, 60.0, -20.0)}, [line],
    )
    assert (result.zooms, result.music, result.subtitles, result.skipped, result.partial) == (1, 1, 1, [], [])
    made = project.GetCurrentTimeline()

    def seen(frame, until=100.0):
        return white_area(rendered(project, made, timecode(frame, 60, True), tmp_path / f"{frame}.png"), until)

    (first, last), = places(made, track_named(made, "Zooms"))
    assert (first, last) == pytest.approx((64 * RATE - 100, 66 * RATE - 100), abs=1)
    assert seen(first) == pytest.approx(WEBCAM, abs=0.5)
    assert seen(first + 10) == pytest.approx([62.5, 62.5, 100, 100], abs=0.5)
    assert seen(last) == pytest.approx(WEBCAM, abs=0.5)

    (first, last), = places(made, track_named(made, "Music", "audio"), "audio")
    assert (first, last) == pytest.approx((20 * RATE, 70 * RATE - 100), abs=2)

    (first, last), = places(made, track_named(made, "Subtitles"))
    assert (first, last) == pytest.approx((67 * RATE - 100, 68 * RATE - 100), abs=1)
    assert not seen(first - 1, 74)
    assert seen(first, 74) and seen(last - 1, 74)
    assert not seen(last, 74)
