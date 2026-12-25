"""probe_recording and decode_tracks on small generated files."""

import subprocess
from fractions import Fraction

import numpy as np
import pytest

from roughcut.errors import RecordingError
from roughcut.media.audio import SAMPLE_RATE, decode_tracks
from roughcut.media.probe import layout_warnings, probe_recording

TONE = "0.2*sin(2*PI*440*t)"


@pytest.mark.parametrize("extension", ["mkv", "mp4"])
@pytest.mark.parametrize(("rate", "frames"), [("30", 59), ("60", 59), ("60", 120), ("60000/1001", 100), ("60000/1001", 121)])
def test_probe_counts_every_frame(make_obs_file, tmp_path, extension, rate, frames):
    path = make_obs_file(tmp_path / f"clip.{extension}", rate=rate, seconds=3, output=("-frames:v", str(frames)))
    found = probe_recording(path, "rec01")
    assert (found.frame_rate, found.frame_count) == (Fraction(rate), frames)
    assert found.duration == float(frames / Fraction(rate))
    assert (found.width, found.height, found.variable_rate, found.path) == (64, 64, False, path)


def test_length_comes_from_the_video_not_the_longer_audio(make_obs_file, tmp_path):
    path = make_obs_file(tmp_path / "clip.mkv", seconds=1, audio_seconds=2)
    assert probe_recording(path, "rec01").frame_count == 60


@pytest.mark.parametrize("extension", ["mkv", "mp4"])
def test_video_that_starts_late_counts_from_the_file_start(make_obs_file, tmp_path, extension):
    """Resolve 21.2.2 also counts the empty half second, so 60 frames end at frame 90."""
    source = make_obs_file(tmp_path / f"source.{extension}", seconds=1, audio_seconds=2)
    late = tmp_path / f"late.{extension}"
    subprocess.run([
        "ffmpeg", "-v", "error", "-itsoffset", "0.5", "-i", str(source), "-i", str(source),
        "-map", "0:v", "-map", "1:a", "-c", "copy", str(late),
    ], check=True)
    assert probe_recording(late, "rec01").frame_count == 90


@pytest.mark.parametrize("rate", ["60", "24000/1001"])
def test_remux_that_resolve_misreads_is_refused_and_can_be_repaired(
    make_obs_file, remux_to_mp4, run_suggested_repair, tmp_path, rate,
):
    source = make_obs_file(tmp_path / "caf\u00e9 take 1.mkv", rate=rate, seconds=20)
    original = probe_recording(source, "rec01")
    with pytest.raises(RecordingError, match="Resolve would read the wrong frame rate") as error:
        probe_recording(remux_to_mp4(source), "rec01")
    repaired = probe_recording(run_suggested_repair(str(error.value)), "rec01")
    assert (repaired.frame_rate, repaired.variable_rate) == (Fraction(rate), False)
    assert repaired.frame_count == original.frame_count


def test_remux_that_resolve_reads_correctly_is_accepted(make_obs_file, remux_to_mp4, tmp_path):
    remuxed = remux_to_mp4(make_obs_file(tmp_path / "clip.mkv", rate="30", seconds=10))
    found = probe_recording(remuxed, "rec01")
    assert (found.frame_rate, found.frame_count, found.variable_rate) == (30, 300, False)


def test_variable_rate_is_reported(make_obs_file, tmp_path):
    steady = make_obs_file(tmp_path / "steady.mkv")
    uneven = make_obs_file(tmp_path / "uneven.mp4", seconds=4, video_filter="select='not(between(t,1,3)*mod(n,2))'")
    found = [probe_recording(path, "rec01") for path in (steady, uneven)]
    assert [recording.variable_rate for recording in found] == [False, True]
    assert found[1].frame_count == pytest.approx(240, abs=1)
    assert layout_warnings(found) == ["uneven.mp4: variable frame rate, frames can be off by one"]


def test_mixed_rates_and_sizes_give_warnings(new_recording):
    first = new_recording(1)
    other = new_recording(2, rate="60000/1001").model_copy(update={"width": 1280, "height": 720})
    assert layout_warnings([first, first]) == []
    assert layout_warnings([first, other]) == [
        "clip 2.mkv: 59.94 fps, but clip 1.mkv is 60 fps", "clip 2.mkv: 1280x720, but clip 1.mkv is 1920x1080",
    ]


@pytest.mark.parametrize(("layout", "message"), [
    ({"tracks": 0}, "expected 3 audio tracks .* found 0"),
    ({"tracks": 1}, "expected 3 audio tracks .* found 1"),
    ({"tracks": 2}, "expected 3 audio tracks .* found 2"),
    ({"tracks": 4}, "expected 3 audio tracks .* found 4"),
    ({"videos": 0}, "expected 1 video track, found 0"),
    ({"videos": 2}, "expected 1 video track, found 2"),
], ids=str)
def test_wrong_layout_is_refused(make_obs_file, tmp_path, layout, message):
    path = make_obs_file(tmp_path / "clip.mkv", seconds=0.5, **layout)
    with pytest.raises(RecordingError, match=message):
        probe_recording(path, "rec01")


def test_recording_that_was_cut_off_asks_for_a_remux(make_obs_file, run_suggested_repair, tmp_path):
    """Writing to a pipe leaves out the length, the same as OBS crashing."""
    path = make_obs_file(tmp_path / "clip.mkv")
    copy = ["ffmpeg", "-v", "error", "-i", str(path), "-map", "0", "-c", "copy", "-f", "matroska", "-"]
    path.with_name("crashed.mkv").write_bytes(subprocess.run(copy, check=True, capture_output=True).stdout)
    with pytest.raises(RecordingError, match="Remux") as error:
        probe_recording(path.with_name("crashed.mkv"), "rec01")
    assert probe_recording(run_suggested_repair(str(error.value)), "rec01").frame_count == 120


@pytest.mark.parametrize("keep", [0, 0.5], ids=["empty", "half"])
def test_damaged_file_is_refused(make_obs_file, tmp_path, keep):
    data = make_obs_file(tmp_path / "clip.mp4").read_bytes()
    damaged = tmp_path / "damaged.mp4"
    damaged.write_bytes(data[:int(len(data) * keep)])
    with pytest.raises(RecordingError, match="damaged.mp4: cannot be read"):
        probe_recording(damaged, "rec01")


def test_mic_and_game_are_not_swapped_and_keep_their_time(make_obs_file, tmp_path):
    path = make_obs_file(tmp_path / "caf\u00e9 \u6620.mkv", mic=f"{TONE}*gte(t,1)", game=f"{TONE}*lt(t,0.5)")
    mic, game = decode_tracks(probe_recording(path, "rec01"), tmp_path)
    assert len(mic) == len(game) == 2 * SAMPLE_RATE
    assert np.flatnonzero(np.abs(mic) > 500)[0] == pytest.approx(SAMPLE_RATE, abs=50)
    assert np.flatnonzero(np.abs(game) > 500)[-1] == pytest.approx(SAMPLE_RATE / 2, abs=50)


def test_track_that_starts_late_is_padded(make_obs_file, tmp_path):
    source = make_obs_file(tmp_path / "source.mkv", mic=TONE)
    late = tmp_path / "late.mkv"
    subprocess.run([
        "ffmpeg", "-v", "error", "-i", str(source), "-itsoffset", "0.5", "-i", str(source),
        "-map", "0:v", "-map", "0:a:0", "-map", "1:a:1", "-map", "0:a:2", "-c", "copy", str(late),
    ], check=True)
    mic, _ = decode_tracks(probe_recording(late, "rec01"), tmp_path)
    assert np.flatnonzero(np.abs(mic) > 500)[0] == pytest.approx(SAMPLE_RATE / 2, abs=50)
