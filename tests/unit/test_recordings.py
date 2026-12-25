import time

import pytest

from roughcut.errors import RecordingError
from roughcut.media.recordings import find_recordings


@pytest.fixture
def create(tmp_path):
    """Create files one after another, far enough apart to have different creation times."""
    def make(*names: str) -> None:
        for name in names:
            (tmp_path / name).write_bytes(b"x")
            time.sleep(0.02)

    return make


def names(folder, order=()) -> list[str]:
    return [path.name for path in find_recordings(folder, list(order))]


@pytest.mark.parametrize(("created", "expected"), [
    pytest.param(["2026-01-02 00-01-00.mkv", "2026-01-01 23-59-00.mkv"], [1, 0], id="across midnight"),
    pytest.param(["2026-01-01_10-00-00.mp4", "Replay 2026-01-01 09-00-00.MKV"], [1, 0], id="prefix, underscore, uppercase"),
    pytest.param(["zebra.mkv", "caf\u00e9 \u6620.mkv", "apple.mkv"], [0, 1, 2], id="no timestamp uses creation time"),
    pytest.param(["2026-13-45 99-99-99.mkv", "2020-01-01 00-00-00.mkv", "2099-01-01 00-00-00.mkv"], [1, 0, 2], id="impossible date"),
    pytest.param(["2026-01-01 10-00-00.mkv", "2026-01-01 10-00-00 (2).mkv"], [0, 1], id="equal timestamps use creation time"),
])
def test_playback_order(tmp_path, create, created, expected):
    create(*created)
    assert names(tmp_path) == [created[index] for index in expected]


def test_other_files_and_subfolders_are_ignored(tmp_path, create):
    create("a.mkv", "notes.txt", "a.mkv.partial", "voice.wav")
    (tmp_path / "folder.mkv").mkdir()
    (tmp_path / "old").mkdir()
    (tmp_path / "old" / "b.mkv").write_bytes(b"x")
    assert names(tmp_path) == ["a.mkv"]


def test_manual_order_is_used_exactly(tmp_path, create):
    create("2026-01-01 10-00-00.mkv", "2026-01-01 11-00-00.mkv", "2026-01-01 12-00-00.mkv")
    order = ["2026-01-01 12-00-00.MKV", "2026-01-01 10-00-00.mkv"]
    assert names(tmp_path, order) == ["2026-01-01 12-00-00.mkv", "2026-01-01 10-00-00.mkv"]


def test_remuxed_copy_needs_a_choice(tmp_path, create):
    create("Take.mkv", "take.mp4")
    with pytest.raises(RecordingError, match="saved twice"):
        find_recordings(tmp_path, [])
    assert names(tmp_path, ["take.mp4"]) == ["take.mp4"]


@pytest.mark.parametrize("order", [
    pytest.param(["missing.mkv"], id="missing"),
    pytest.param(["take.mkv", "TAKE.MKV"], id="listed twice"),
    pytest.param(["notes.txt"], id="not a recording"),
    pytest.param(["take"], id="no extension"),
    pytest.param(["take.mkv", "take.mp4"], id="both copies of one recording"),
])
def test_bad_manual_order(tmp_path, create, order):
    create("take.mkv", "take.mp4", "notes.txt")
    with pytest.raises(RecordingError, match="recording_order"):
        find_recordings(tmp_path, order)


def test_empty_and_missing_folder(tmp_path):
    with pytest.raises(RecordingError, match="no .mkv or .mp4"):
        find_recordings(tmp_path, [])
    with pytest.raises(RecordingError, match="not found"):
        find_recordings(tmp_path / "missing", [])
