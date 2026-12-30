"""Whole commands on generated recordings, with a fake Resolve and a fake speech model."""

import json
import os
import shutil
import sys
import types

import pytest
import yaml
from fakes import FakeClip, FakeItem, FakeResolve, FakeTranscriber
from talk import say
from test_library import write_sound

from roughcut import cli
from roughcut.errors import ResolveUnavailable
from roughcut.plan.store import save_new_version
from roughcut.schemas.edit_plan import EditPlan, Planner, Sfx
from roughcut.schemas.sound_library import SoundLibrary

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
    library = {f"{name}_dir": f"lib/{name}" for name in ("sfx", "music", "memes")}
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
    assert placed == [(0, 62), (178, 240), (0, 62)]  # 40 ms of padding is 2.4 frames
    assert resolve.current.name == "my-video edit_plan_v001"
    assert {path.name: (path.stat().st_size, path.stat().st_mtime_ns) for path in raw.iterdir()} == before
    assert sorted(path.name for path in (tmp_path / "work" / "my-video").iterdir()) == [
        "backups", "chunk_index.json", "levels", "plans", "transcripts",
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


@pytest.fixture
def workspace(tmp_path):
    return tmp_path / "work" / "my-video"


def final_and_report(workspace) -> tuple[dict, dict]:
    return tuple(json.loads((workspace / name).read_text(encoding="utf-8")) for name in ("final_cut.json", "diff_report.json"))


def test_diff_of_an_untouched_build_equals_the_plan(run, resolve, workspace, capsys):
    run("cut")
    log = list(resolve.log)
    assert run("diff") == 0
    final, report = final_and_report(workspace)
    keep = json.loads((workspace / "plans" / "edit_plan_v001.json").read_text(encoding="utf-8"))["keep"]
    assert [(item["recording"], item["start"], item["end"]) for item in final["kept"]] == [
        (item["recording"], *(pytest.approx(round(item[edge] * 60) / 60) for edge in ("start", "end"))) for item in keep  # whole frames
    ]
    assert final["shown"] == final["kept"]
    assert (final["repeated"], final["mic_only"], report["added"]) == ([], [], {})
    assert (report["precision"], report["recall"], report["removed_count"], report["reordered"]) == (1, 1, 0, False)
    assert resolve.log == log
    assert "100% of the plan stayed" in capsys.readouterr().out


def test_diff_uses_the_plan_in_the_timeline_name(run, resolve, workspace, capsys):
    run("cut")
    run("plan")
    for name, plan in (
        ("my-video edit_plan_v001", "edit_plan_v001.json"), ("my-video edit_plan_v001 (2)", "edit_plan_v001.json"),
        ("Final", "edit_plan_v002.json"),
    ):
        resolve.current.name = name
        capsys.readouterr()
        assert run("diff") == 0
        assert final_and_report(workspace)[1]["plan"] == plan
        warning = "warning: the name Final holds no plan, so the newest one is used, edit_plan_v002.json"
        assert (warning in capsys.readouterr().out) == (name == "Final")
    assert run("diff", "--plan", workspace / "plans" / "edit_plan_v001.json") == 0
    assert final_and_report(workspace)[1]["plan"] == "edit_plan_v001.json"


def test_diff_does_not_swap_a_deleted_plan_for_another(run, resolve, workspace, capsys):
    """The timeline says it was built from version 1, so comparing it with version 2 gives false edits."""
    run("cut")
    run("plan")
    (workspace / "plans" / "edit_plan_v001.json").unlink()
    assert run("diff") == 1
    assert "edit_plan_v001" in capsys.readouterr().err
    assert run("diff", "--plan", workspace / "plans" / "edit_plan_v002.json") == 0
    assert final_and_report(workspace)[1]["plan"] == "edit_plan_v002.json"


def swap_talking(items):
    """The first two cuts are equally long, so only the order changes."""
    first, second = items[:2]
    first.source_start, second.source_start = second.source_start, first.source_start
    first.source_end, second.source_end = second.source_end, first.source_end


def repeat_last(items):
    last = items[-1]
    items.append(FakeItem(last.end, last.end + last.GetDuration(), last.source_start, last.source_end, clip=last.clip))


def trim_last(items):
    items[-1].end -= 1
    items[-1].source_end -= 1


@pytest.mark.parametrize(("change", "is_warned"), [
    pytest.param(lambda items: None, True, id="untouched"),
    pytest.param(trim_last, False, id="one frame shorter"),
    pytest.param(swap_talking, False, id="reordered"),
    pytest.param(repeat_last, False, id="last clip repeated"),
])
def test_diff_warns_only_about_a_timeline_nobody_edited(run, resolve, workspace, capsys, change, is_warned):
    run("cut")
    change(resolve.current.tracks["video"][1])
    capsys.readouterr()
    assert run("diff") == 0
    assert ("cut exactly like the plan" in capsys.readouterr().out) == is_warned


def test_small_edit_of_a_long_video_is_not_called_untouched(run, workspace, capsys, monkeypatch):
    """In 30 minutes, one removed frame leaves a precision that rounds to 1."""
    compare = cli.compare
    monkeypatch.setattr(cli, "compare", lambda *args: compare(*args).model_copy(update={"removed_count": 1}))
    run("cut")
    capsys.readouterr()
    assert run("diff") == 0
    assert "cut exactly like the plan" not in capsys.readouterr().out


def test_diff_reads_the_open_one_of_several_timelines(run, resolve, workspace, capsys):
    run("cut")
    run("plan")
    run("build")
    edited, newest = resolve.timelines
    edited.name += " finished"
    trim_last(edited.tracks["video"][1])
    for timeline, plan, removed in ((edited, "edit_plan_v001.json", 1), (newest, "edit_plan_v002.json", 0)):
        resolve.SetCurrentTimeline(timeline)
        capsys.readouterr()
        assert run("diff") == 0
        final, report = final_and_report(workspace)
        assert (final["timeline"], report["plan"], report["removed_count"]) == (timeline.name, plan, removed)
        assert f"reading the open timeline: {timeline.name}" in capsys.readouterr().out


def close_timeline(_run, resolve, _raw):
    resolve.current = None


def close_project(_run, resolve, _raw):
    resolve.name = None


def move_recording(_run, _resolve, raw):
    (raw / FIRST).rename(raw / "renamed.mkv")


def touch_recording(_run, _resolve, raw):
    os.utime(raw / FIRST, ns=(0, 1_000_000_000))


def empty_timeline(_run, resolve, _raw):
    for tracks in resolve.current.tracks.values():
        for items in tracks.values():
            items.clear()


def show_other_footage(_run, resolve, _raw):
    start = resolve.current.GetStartFrame()
    resolve.add_timeline("Intro").tracks["video"][1] = [FakeItem(start, start + 60, 0, 60, clip=FakeClip("D:/Other/intro.mp4", "60"))]


@pytest.mark.parametrize(("change", "message"), [
    (close_timeline, "open the timeline you have edited"),
    (close_project, "open the project My Video"),
    (move_recording, FIRST),
    (touch_recording, f"{FIRST}: changed since ingest"),
    (empty_timeline, "is empty"),
    (show_other_footage, "Intro shows no footage of my-video"),
])
def test_refused_diff_leaves_earlier_labels_alone(run, resolve, raw, workspace, capsys, change, message):
    run("cut")
    run("diff")
    before = [(workspace / name).read_bytes() for name in ("final_cut.json", "diff_report.json")]
    change(run, resolve, raw)
    capsys.readouterr()
    assert run("diff") == 1
    assert message in capsys.readouterr().err
    assert [(workspace / name).read_bytes() for name in ("final_cut.json", "diff_report.json")] == before


def test_diff_needs_resolve(run, monkeypatch, workspace, capsys):
    def refuse():
        raise ResolveUnavailable("Resolve is not reachable")

    run("cut")
    monkeypatch.setattr(cli, "connect", refuse)
    assert run("diff") == 1
    assert "Resolve is not reachable" in capsys.readouterr().err
    assert not (workspace / "final_cut.json").exists()


def test_diff_warns_about_what_it_cannot_label(run, resolve, workspace, capsys):
    """The second recording is gone, one file is from nowhere, and a Fusion clip hides its content."""
    run("cut")
    video = resolve.current.tracks["video"]
    end = video[1].pop().start
    video[1].append(FakeItem(end, end + 60, 0, 60, clip=FakeClip("", "")))
    video[2] = [FakeItem(end, end + 30, 0, 30, clip=FakeClip("E:/Downloads/meme.mp4", "30"))]
    assert run("diff") == 0
    out = capsys.readouterr().out
    assert "meme.mp4 is not in any configured folder" in out
    assert "cannot be read, so footage inside it is missing" in out
    assert f"nothing of {SECOND} is in the finished timeline" in out
    assert final_and_report(workspace)[1]["added"] == {"unknown": 1}


@pytest.fixture
def with_sound(run, resolve, workspace, tmp_path):
    """A finished build that has one sound effect 0.2 s after the start."""
    sound = write_sound(tmp_path / "lib" / "sfx" / "boom.wav")
    (tmp_path / "lib" / "music").mkdir()
    run("ingest")
    run("plan")
    plan = EditPlan.load(workspace / "plans" / "edit_plan_v001.json")
    boom = Sfx(id="rec01_seg_0001", file="boom.wav", reason="joke", recording="rec01", at=0.2)
    save_new_version(plan.model_copy(update={"sfx": [boom]}), workspace / "plans")
    assert run("build") == 0
    return sound


def test_untouched_sound_is_kept(run, with_sound, workspace):
    assert run("diff") == 0
    assert final_and_report(workspace)[1]["sound_counts"] == {"kept": 1}


@pytest.mark.parametrize("change", [
    pytest.param(lambda sound: sound.rename(sound.with_name("explosion.wav")), id="renamed"),
    pytest.param(lambda sound: shutil.rmtree(sound.parent), id="folder is gone"),
])
def test_library_that_changed_after_the_edit_does_not_block_the_labels(run, with_sound, workspace, change):
    """The labels come from the timeline. Tidying up the library later must not make them impossible."""
    change(with_sound)
    assert run("diff") == 0
    assert final_and_report(workspace)[1]["sound_counts"] == {"kept": 1}


def test_voiceovers_are_transcribed_once(run, resolve, workspace, tmp_path, monkeypatch):
    project = tmp_path / "my-video.yaml"
    project.write_text(project.read_text(encoding="utf-8") + "voiceover_dir: voice\n", encoding="utf-8")
    voice = write_sound(tmp_path / "voice" / "part 1" / "take.wav", 2)
    run("cut")
    start = resolve.current.GetStartFrame()
    resolve.current.tracks["audio"][5] = [FakeItem(start + 60, start + 120, 0, 60, clip=FakeClip(str(voice), "60"), kind="audio")]
    heard = FakeTranscriber(words=say("hello there my friend", 0))
    monkeypatch.setattr(cli, "Transcriber", lambda model, language: heard)
    for _ in range(2):
        assert run("diff") == 0
    final, report = final_and_report(workspace)
    assert [(take["file"], take["start"], take["text"]) for take in final["voiceovers"]] == [("part 1/take.wav", 1, "hello there my")]
    assert (report["unscripted_voiceovers"], heard.calls) == (1, 1)


@pytest.fixture
def library(with_sound, tmp_path, monkeypatch, capsys):
    """Run the library command with a fake instead of the model. Returns the exit code and the text."""
    def run_library(load=object, suggest=lambda *_: []):
        module = types.ModuleType("roughcut.ingest.sound_tags")
        module.Listener, module.add_suggestions = load, suggest
        monkeypatch.setitem(sys.modules, module.__name__, module)
        capsys.readouterr()
        code = cli.main(["library", "--config", str(tmp_path / "config.yaml")])
        return code, "".join(capsys.readouterr())

    return run_library


def test_library_command_needs_no_video(library, with_sound, tmp_path):
    (with_sound.parent / "meme.ogg").write_bytes(b"")
    loaded = []

    def suggest(path, folder, kind, load):
        load()
        listed = SoundLibrary.load(path)
        SoundLibrary(sounds=[sound.model_copy(update={"suggestion": "pop"}) for sound in listed.sounds]).save(path)
        return [f"{kind} from {folder.name}: cannot be decoded"]

    code, out = library(lambda: loaded.append(1), suggest)
    assert code == 0
    assert "warning: meme.ogg: Resolve cannot import .ogg" in out
    assert "warning: sfx from sfx: cannot be decoded" in out and "warning: music from music: cannot be decoded" in out
    assert "1 sound effects, 0 with your tag, 1 with a suggested one" in out and "0 music files, 0 with your tag, 0 with" in out
    assert loaded == [1]  # one model for both lists


@pytest.mark.parametrize(("tag", "counts"), [(None, "0 with your tag, 1 with"), ("mine", "1 with your tag, 0 with"), ("", "0 with your tag, 0 with")])
def test_library_command_counts_only_suggestions_that_are_used(library, tag, counts):
    def suggest(path, _folder, _kind, _load):
        sounds = SoundLibrary.load(path).sounds
        SoundLibrary(sounds=[sound.model_copy(update={"suggestion": "pop", "tag": tag}) for sound in sounds]).save(path)
        return []

    assert f"1 sound effects, {counts} a suggested one" in library(suggest=suggest)[1]


@pytest.mark.parametrize("missing", ["torch", "transformers"])
def test_library_command_without_the_optional_packages(run, with_sound, tmp_path, monkeypatch, capsys, missing):
    monkeypatch.delitem(sys.modules, "roughcut.ingest.sound_tags", raising=False)
    monkeypatch.setitem(sys.modules, "torch", types.ModuleType("torch"))
    monkeypatch.setitem(sys.modules, missing, None)
    assert cli.main(["library", "--config", str(tmp_path / "config.yaml")]) == 0
    out = capsys.readouterr().out
    assert f"because {missing} is missing. README.md says how to install it" in out
    assert "1 sound effects, 0 with your tag, 0 with a suggested one" in out and "0 music files" in out


def test_library_command_when_the_model_cannot_be_downloaded(library, tmp_path):
    """transformers raises OSError without internet. The lists do not need the model."""
    def offline():
        raise OSError("We couldn't connect to 'https://huggingface.co'")

    code, out = library(offline, lambda path, folder, kind, load: load())
    assert code == 0
    assert out.count("warning: no tags are suggested: We couldn't connect to 'https://huggingface.co'") == 1
    assert sorted(path.name for path in (tmp_path / "work" / "library").iterdir()) == ["music_library.json", "sfx_library.json"]


def test_read_keeps_a_plan_that_still_fits(run, workspace, capsys):
    """Reading again must not hide a directed plan behind a new draft."""
    assert run("read") == 0
    assert "newest plan is version 1" in capsys.readouterr().out
    first = workspace / "plans" / "edit_plan_v001.json"
    directed = EditPlan.load(first).model_copy(update={"planner": Planner(name="claude_director")})
    save_new_version(directed, workspace / "plans")
    assert run("read") == 0
    assert "newest plan is version 2" in capsys.readouterr().out
    assert len(list((workspace / "plans").iterdir())) == 2


def damage(_make_obs_file, _raw, workspace):
    (workspace / "plans" / "edit_plan_v001.json").write_text("{", encoding="utf-8")


def add_recording(_make_obs_file, raw, _workspace):
    shutil.copy2(raw / FIRST, raw / "2026-01-01 09-00-00.mkv")


def drop_recording(_make_obs_file, raw, _workspace):
    (raw / SECOND).unlink()


@pytest.mark.parametrize("change", [damage, add_recording, drop_recording, lambda make, raw, _: replace_with_other_sound(make, raw / FIRST)])
def test_read_makes_a_draft_when_the_plan_no_longer_fits(run, raw, workspace, make_obs_file, capsys, change):
    run("read")
    change(make_obs_file, raw, workspace)
    capsys.readouterr()
    assert run("read") == 0
    assert "making a new draft" in capsys.readouterr().out
    assert run("build") == 0
    assert "v002" in capsys.readouterr().out
