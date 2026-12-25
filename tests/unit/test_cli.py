"""Whole commands on generated recordings, with a fake Resolve and a fake speech model."""

import json
import shutil

import pytest
import yaml
from fakes import FakeResolve, FakeTranscriber

from roughcut import cli
from roughcut.errors import ResolveUnavailable
from roughcut.plan.store import save_new_version
from roughcut.schemas.edit_plan import EditPlan

TONE = "0.2*sin(2*PI*440*t)"
FIRST, SECOND = "2026-01-01 10-00-00.mkv", "2026-01-01 11-00-00.mkv"


@pytest.fixture(scope="module")
def footage(make_obs_file, tmp_path_factory):
    """Talking at 0 to 1 and 3 to 4 seconds, then a second recording with talking at 0 to 1."""
    folder = tmp_path_factory.mktemp("footage")
    make_obs_file(folder / FIRST, seconds=4, mic=f"{TONE}*(lt(t,1)+gte(t,3))")
    make_obs_file(folder / SECOND, seconds=2, mic=f"{TONE}*lt(t,1)")
    return folder


@pytest.fixture
def raw(footage, tmp_path):
    return shutil.copytree(footage, tmp_path / "raw")


@pytest.fixture
def resolve(monkeypatch):
    fake = FakeResolve()
    monkeypatch.setattr(cli, "connect", lambda: fake)
    monkeypatch.setattr(cli, "Transcriber", FakeTranscriber)
    return fake


@pytest.fixture
def run(raw, resolve, tmp_path):
    library = {f"{name}_dir": f"lib/{name}" for name in ("sfx", "music", "png", "green_screen")}
    config, project = tmp_path / "config.yaml", tmp_path / "my-video.yaml"
    config.write_text(yaml.safe_dump({"library": library, "workspace_dir": "work"}), encoding="utf-8")
    project.write_text(
        yaml.safe_dump({"video_id": "my-video", "resolve_project_name": "My Video", "raw_footage_dir": "raw"}), encoding="utf-8",
    )
    return lambda command, *extra: cli.main([command, str(project), "--config", str(config), *map(str, extra)])


def test_cut_builds_the_expected_timeline(run, resolve, raw, tmp_path):
    before = {path.name: (path.stat().st_size, path.stat().st_mtime_ns) for path in raw.iterdir()}
    assert run("cut") == 0
    placed = [(item.source_start, item.source_end) for item in resolve.current.tracks["video"][1]]
    assert placed == [(0, 69), (171, 240), (0, 69)]  # 150 ms of padding is 9 frames
    assert resolve.current.name == "my-video edit_plan_v001"
    assert {path.name: (path.stat().st_size, path.stat().st_mtime_ns) for path in raw.iterdir()} == before
    assert sorted(path.name for path in (tmp_path / "work" / "my-video").iterdir()) == [
        "backups", "chunk_index.json", "plans", "transcripts",
    ]


def test_closed_resolve_writes_an_otio_file(run, monkeypatch, tmp_path, capsys):
    def refuse():
        raise ResolveUnavailable("Resolve is not reachable")

    monkeypatch.setattr(cli, "connect", refuse)
    assert run("cut") == 0
    timeline = json.loads((tmp_path / "work" / "my-video" / "edit_plan_v001.otio").read_text(encoding="utf-8"))
    assert len(timeline["tracks"]["children"][0]["children"]) == 3
    assert "60 fps" in capsys.readouterr().out


@pytest.mark.parametrize(("command", "message"), [("plan", "run the ingest command first"), ("build", "run the plan command first")])
def test_steps_out_of_order(run, capsys, command, message):
    assert run(command) == 1
    assert message in capsys.readouterr().err


def test_plan_option_needs_build(run):
    with pytest.raises(SystemExit) as stopped:
        run("cut", "--plan", "x.json")
    assert stopped.value.code == 2


def test_missing_settings_file(tmp_path, capsys):
    assert cli.main(["cut", str(tmp_path / "missing.yaml"), "--config", str(tmp_path / "config.yaml")]) == 1
    assert "config.yaml: cannot be read" in capsys.readouterr().err


def test_plan_from_another_video(run, resolve, tmp_path, capsys):
    run("ingest")
    other = EditPlan(video_id="other", planner={"name": "test"}, keep=[{"recording": "rec01", "start": 0, "end": 1, "reason": "test"}])
    assert run("build", "--plan", save_new_version(other, tmp_path)) == 1
    assert "belongs to the video other" in capsys.readouterr().err
    assert resolve.log == []


def test_plan_that_does_not_name_its_recordings(run, resolve, tmp_path, capsys):
    """Plans saved before this was recorded could belong to any files."""
    run("ingest")
    old = EditPlan(video_id="my-video", planner={"name": "test"}, keep=[{"recording": "rec01", "start": 0, "end": 1, "reason": "test"}])
    assert run("build", "--plan", save_new_version(old, tmp_path)) == 1
    assert "made for other recordings" in capsys.readouterr().err
    assert resolve.log == []


def shorten(make_obs_file, path):
    make_obs_file(path, seconds=1)


def replace_with_other_sound(make_obs_file, path):
    make_obs_file(path, seconds=4, mic=f"{TONE}*between(t,1,3)")


def delete(_make_obs_file, path):
    path.unlink()


@pytest.mark.parametrize("change", [shorten, replace_with_other_sound, delete])
def test_recording_changed_after_ingest(run, resolve, raw, make_obs_file, capsys, change):
    run("ingest")
    run("plan")
    change(make_obs_file, raw / FIRST)
    assert run("build") == 1
    assert FIRST in capsys.readouterr().err
    assert resolve.log == []


def test_plan_made_before_the_recordings_were_renumbered(run, resolve, raw):
    """An earlier recording turns rec01 into rec02, so the old plan now points at the wrong files."""
    run("ingest")
    run("plan")
    shutil.copy2(raw / FIRST, raw / "2026-01-01 09-00-00.mkv")
    run("ingest")
    assert run("build") == 1
    assert resolve.log == []
