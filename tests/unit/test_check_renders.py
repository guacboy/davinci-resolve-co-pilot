"""The measuring code behind docs/m0_findings.md."""

import array
import importlib

import pytest


@pytest.fixture
def make_media(monkeypatch, repo_root):
    monkeypatch.syspath_prepend(repo_root / "spikes" / "m0_resolve_api")
    return importlib.import_module("make_media")


@pytest.fixture
def check_renders(make_media):
    # Depends on make_media because that fixture puts the spike folder on the import path.
    return importlib.import_module("check_renders")


@pytest.fixture
def make_clip(make_media, monkeypatch, tmp_path):
    """Generate a two second recording with the spike's own generator."""
    monkeypatch.setattr(make_media, "MEDIA_DIR", tmp_path)
    monkeypatch.setattr(make_media, "SECONDS", 2)

    def make(number: int, rate: str):
        make_media.make_recording(number, "clip.mkv", rate, "")
        return tmp_path / "clip.mkv"

    return make


@pytest.mark.parametrize(("envelope", "expected"), [
    pytest.param([], [], id="empty"),
    pytest.param([0.0] * 500, [], id="digital silence"),
    pytest.param([299.0] * 500, [], id="noise just under the floor"),
    pytest.param([300.0] * 500, [(0.0, 0.5)], id="tone exactly at the floor"),
    pytest.param([0.0] * 100 + [1000.0] * 200, [(0.1, 0.3)], id="tone running to the end"),
    pytest.param([1000.0] * 200 + [0.0] * 100, [(0.0, 0.2)], id="tone from the start"),
    pytest.param([0.0] * 50 + [1000.0] * 19 + [0.0] * 50, [], id="19 ms blip"),
    pytest.param([0.0] * 50 + [1000.0] * 21 + [0.0] * 50, [(0.05, 0.071)], id="21 ms tone"),
    pytest.param([0.0] * 50 + [1000.0] * 19, [], id="blip at the very end"),
    pytest.param([1000.0] * 100 + [0.0] * 5 + [1000.0] * 5 + [0.0] * 5 + [900.0] * 100,
                 [(0.0, 0.1), (0.115, 0.215)], id="blip between two tones"),
])
def test_active_ranges(check_renders, envelope, expected):
    assert check_renders.active_ranges(envelope) == expected


def test_envelope_covers_the_last_millisecond(check_renders, monkeypatch, tmp_path):
    samples = array.array("h", [1000] * check_renders.SAMPLE_RATE)
    monkeypatch.setattr(check_renders, "decode", lambda *_: samples.tobytes())
    envelope = check_renders.tone_envelope(tmp_path / "unused.wav", 1000)
    assert check_renders.active_ranges(envelope) == [(0.0, 1.0)]


@pytest.mark.parametrize(("number", "rate", "frame_count"), [
    (1, "60", 120),
    (3, "30", 60),
    (7, "60000/1001", 120),  # 7 is the highest number that fits in the barcode
])
def test_barcodes_give_recording_and_frame(check_renders, make_clip, number, rate, frame_count):
    codes = check_renders.read_barcodes(make_clip(number, rate))
    assert codes == [(number, frame) for frame in range(frame_count)]


def test_mic_beeps_are_found_on_whole_seconds(check_renders, make_media, make_clip, tmp_path):
    # Like a real render: the mix track is disabled, so only mic and game are heard.
    render = tmp_path / "render.mov"
    make_media.run_ffmpeg(
        "-i", str(make_clip(1, "60")), "-filter_complex", "[0:a:1][0:a:2]amix=inputs=2:normalize=0",
        "-c:a", "pcm_s16le", str(render),
    )
    envelope = check_renders.tone_envelope(render, check_renders.TONES["mic"])
    starts = [start for start, _ in check_renders.active_ranges(envelope)]
    # docs/m0_findings.md measured up to 11 ms of error at the file start and 3 ms elsewhere.
    assert len(starts) == 2
    assert starts[0] == pytest.approx(0, abs=0.012)
    assert starts[1] == pytest.approx(1, abs=0.004)
