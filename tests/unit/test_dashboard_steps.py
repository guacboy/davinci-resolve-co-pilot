"""The buttons of the dashboard: run a step, show what is done, and delete a video. Everything happens in temporary folders."""

import json
import os
import shutil
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
import yaml
from test_dashboard_server import ask, config_path, footage, visitors  # noqa: F401  (fixtures)

from roughcut.config import load_config, load_project
from roughcut.dashboard import server, steps
from roughcut.dashboard import videos as videos_module
from roughcut.dashboard.steps import MOST_LINES, Runner, last_job, progress_of
from roughcut.dashboard.videos import SHARED_FOLDERS, LibraryForm, VideoForm, Videos
from roughcut.errors import ConfigError, RoughcutError
from roughcut.media.probe import probe_recording
from roughcut.media.recordings import find_recordings
from roughcut.plan.store import save_new_version
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex
from roughcut.schemas.edit_plan import EditPlan, Keep
from roughcut.schemas.final_cut import FinalCut
from roughcut.video import Video

LIBRARY = {"sfx_dir": "lib/sfx", "music_dir": "lib/music", "memes_dir": "lib/memes"}
ODD_NAME = "caf\u00e9 #2 100% \u65e5\u672c"
ODD_ADDRESS = "caf%C3%A9%20%232%20100%25%20%E6%97%A5%E6%9C%AC"
# A step runs with the folder of config.yaml as its working directory, so this stand-in is found before the real program.
FAKE_PROGRAM = '''
import json, subprocess, sys, time
from pathlib import Path

step = sys.argv[1]
print(json.dumps(sys.argv[1:]))
if step == "read":  # until it is stopped or let go
    while not Path("go").exists():
        time.sleep(0.02)
    print("ready")
if step == "build":
    print("error: caf\\u00e9 \\U0001f3ae", file=sys.stderr)
    sys.exit(1)
if step == "finish":  # like ffmpeg or the local model
    child = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    print(f"child {child.pid}")
    child.wait()
if step == "diff":
    sys.stdout.buffer.write(b"not text \\xff\\n")
    for number in range(1000):
        print(number)
'''


def wait_until(is_true, seconds: float = 15) -> None:
    deadline = time.monotonic() + seconds
    while not is_true():
        assert time.monotonic() < deadline, "it took too long"
        time.sleep(0.02)


def is_running(pid: int) -> bool:
    handle = steps.subprocess.run(["tasklist", "/NH", "/FI", f"PID eq {pid}"], capture_output=True, text=True, errors="replace")
    return str(pid) in handle.stdout


@pytest.fixture
def program(tmp_path):
    folder = tmp_path / "roughcut"
    folder.mkdir()
    (folder / "__init__.py").touch()
    (folder / "cli.py").write_text(FAKE_PROGRAM, encoding="utf-8")


@pytest.fixture
def settings(config_path):  # noqa: F811
    """Write config.yaml and another video that uses the same footage."""
    config_path.write_text(yaml.safe_dump({"library": LIBRARY, "workspace_dir": "work"}), encoding="utf-8")
    one = yaml.safe_load((config_path.parent / "projects" / "one.yaml").read_text(encoding="utf-8"))

    def add(name: str, **changes) -> Path:
        path = config_path.parent / "projects" / f"{name}.yaml"
        path.write_text(yaml.safe_dump(one | {"video_id": name} | changes, allow_unicode=True), encoding="utf-8")
        return path

    return add


@pytest.fixture
def runner(config_path, settings, program):  # noqa: F811
    made = Runner(config_path)
    yield made
    made.stop()


@pytest.fixture
def start(runner, tmp_path):
    def run(step: str, name: str = "one") -> Path:
        workspace = tmp_path / "work" / name
        runner.start(name, step, tmp_path / "projects" / f"{name}.yaml", workspace)
        return workspace

    return run


def first_line(runner: Runner) -> str:
    wait_until(lambda: runner.now().lines)
    return runner.now().lines[0]


def ended(runner: Runner, workspace: Path):
    wait_until(lambda: not runner.is_busy and last_job(workspace))
    return runner.now()


def test_command_of_a_step(runner, start, tmp_path):
    workspace = start("diff", ODD_NAME)
    job = ended(runner, workspace)
    assert (job.state, len(job.lines), job.lines[-1]) == ("done", MOST_LINES, "999")
    assert last_job(workspace) == job
    start("build", ODD_NAME)
    assert json.loads(first_line(runner)) == ["build", str(tmp_path / "projects" / f"{ODD_NAME}.yaml"), "--config", str(tmp_path / "config.yaml")]
    wait_until(lambda: not runner.is_busy)
    assert (runner.now().state, runner.now().lines[1:]) == ("failed", ["error: caf\u00e9 \U0001f3ae"])


def test_only_one_of_many_starts_wins(runner, start):
    def attempt(number: int) -> str:
        try:
            start("read", f"video{number}")
            return "started"
        except RoughcutError as error:
            return str(error)

    with ThreadPoolExecutor(8) as pool:
        answers = list(pool.map(attempt, range(8)))
    assert answers.count("started") == 1
    assert all(f"{runner.now().video} is still busy" in answer for answer in answers if answer != "started")


def test_stop_ends_the_children_too(runner, start):
    workspace = start("finish")
    wait_until(lambda: len(runner.now().lines) == 2)
    child = int(runner.now().lines[1].split()[1])
    assert is_running(child)
    runner.stop()
    runner.stop()  # a second click
    wait_until(lambda: not is_running(child), 5)
    assert ended(runner, workspace).state == last_job(workspace).state == "stopped"


def test_start_right_after_a_stop(runner, start, tmp_path):
    for _ in range(5):
        start("read")
        runner.stop()
        workspace = start("read", "two")
        assert (runner.now().video, runner.now().state) == ("two", "running")
        first_line(runner)
        runner.stop()
    start("read", "two")
    (tmp_path / "go").touch()
    wait_until(lambda: not runner.is_busy)
    job = runner.now()
    # Nothing of the stopped ones is mixed in.
    assert (job.state, len(job.lines), job.lines[1], json.loads(job.lines[0])[1]) == ("done", 2, "ready", str(tmp_path / "projects" / "two.yaml"))
    wait_until(lambda: last_job(workspace) == job)


def test_stop_without_a_step_changes_nothing(runner, start):
    runner.stop()
    assert runner.now() is None
    job = ended(runner, start("build"))
    runner.stop()
    assert runner.now() == job


@pytest.mark.parametrize("content", [b"", b"{", b"\xff\xfe", b"[]", b'{"video": "one", "step": "dance"}', None])
def test_damaged_log_of_the_last_step(tmp_path, content):
    path = tmp_path / "last_step.json"
    path.mkdir() if content is None else path.write_bytes(content)
    assert last_job(tmp_path) is None


@pytest.fixture
def ready(config_path, settings, footage):  # noqa: F811
    """Load the video one, whose own copy of the footage was read."""
    raw = shutil.copytree(footage, config_path.parent / "raw")
    order = ["2026-01-02 10-00-00.mkv", "2026-01-01 10-00-00.mkv"]
    path = settings("one", raw_footage_dir="../raw", recording_order=order)
    recordings = [probe_recording(file, f"rec{number:02d}") for number, file in enumerate(find_recordings(raw, order), start=1)]
    silent = {"mic_silences": [], "voice_peaks": [], "game_events": [], "segments": []}

    def load() -> Video:
        return Video(load_config(config_path), load_project(path))

    ChunkIndex(video_id="one", recordings=[RecordingIndex(recording=item, **silent) for item in recordings]).save(load().index_path)
    return load


def save_plan(video: Video, planner: str = "silence_baseline") -> Path:
    recordings = [item.recording for item in video.load_index().recordings]
    return save_new_version(EditPlan(video_id="one", planner={"name": planner}, recordings=recordings, keep=[Keep(recording="rec01", start=0, end=0.5, reason="speech")]), video.plans)


def test_progress_from_nothing_to_a_saved_edit(ready, settings, config_path):  # noqa: F811
    settings("two")
    assert progress_of(Video(load_config(config_path), load_project(config_path.parent / "projects" / "two.yaml"))) == steps.Progress()
    video = ready()
    assert (progress_of(video).footage, progress_of(video).plan) == ("ready", None)
    save_plan(video)
    assert (progress_of(video).plan, progress_of(video).is_directed, progress_of(video).script) == ("v001", False, None)
    save_plan(video, "claude_director")
    script = video.workspace / "one script v002.docx"
    script.touch()
    FinalCut(video_id="one", timeline="My edit", recordings=[], kept=[], shown=[], repeated=[], mic_only=[], clips=[]).save(video.workspace / "final_cut.json")
    found = progress_of(video)
    assert (found.plan, found.is_directed, found.script, found.problems) == ("v002", True, str(script), [])
    assert found.saved_edit.startswith("My edit, saved on 20")


def replaced(raw: Path, _settings) -> None:
    (raw / "2026-01-01 10-00-00.mkv").write_bytes(b"other")


def touched(raw: Path, _settings) -> None:
    os.utime(raw / "2026-01-01 10-00-00.mkv", ns=(1, 1))


def reordered(_raw: Path, settings) -> None:  # noqa: F811
    settings("one", raw_footage_dir="../raw", recording_order=["2026-01-01 10-00-00.mkv", "2026-01-02 10-00-00.mkv"])


def left_out(_raw: Path, settings) -> None:  # noqa: F811
    settings("one", raw_footage_dir="../raw", recording_order=["2026-01-02 10-00-00.mkv"])


def removed(raw: Path, _settings) -> None:
    (raw / "2026-01-01 10-00-00.mkv").unlink()


def disconnected(raw: Path, _settings) -> None:
    raw.rename(raw.with_name("elsewhere"))


@pytest.mark.parametrize(("change", "problems"), [(replaced, 0), (touched, 0), (reordered, 0), (left_out, 0), (removed, 1), (disconnected, 1)])
def test_changed_recordings_are_noticed(ready, settings, tmp_path, change, problems):
    save_plan(ready())
    change(tmp_path / "raw", settings)
    found = progress_of(ready())
    assert (found.footage, found.plan, len(found.problems)) == ("changed", "v001", problems)


def test_new_file_outside_the_order_changes_nothing(ready, tmp_path):
    (tmp_path / "raw" / "2026-01-09 10-00-00.mkv").touch()
    assert progress_of(ready()).footage == "ready"


@pytest.mark.parametrize("content", [b"", b"{}", b"\xff\xfe", None])
def test_damaged_files_never_break_the_page(ready, content):
    video = ready()
    save_plan(video)
    for path in (video.plans / "edit_plan_v001.json", video.workspace / "final_cut.json"):
        path.unlink(missing_ok=True)
        path.mkdir() if content is None else path.write_bytes(content)
    found = progress_of(video)
    assert (found.footage, found.plan, found.saved_edit, len(found.problems)) == ("ready", None, "a file that cannot be read", 1)
    video.index_path.write_bytes(content or b"[]")
    assert progress_of(video).footage == "changed"


def test_steps_over_the_page(ask, settings, program, monkeypatch, tmp_path):  # noqa: F811
    settings(ODD_NAME)
    address = f"/api/videos/{ODD_ADDRESS}"
    assert ask("GET", f"{address}/progress")[2]["footage"] == "missing"
    assert ask("GET", f"{address}/job")[2] is None
    assert ask("POST", f"{address}/steps/read", {})[0] == 200
    status, _, content = ask("POST", "/api/videos/one/steps/build", {})
    assert status == 400 and f"{ODD_NAME} is still busy" in content["problem"]
    # The other video shows what is running as well.
    assert [ask("GET", f"/api/videos/{name}/job")[2]["video"] for name in ("one", ODD_ADDRESS)] == [ODD_NAME] * 2
    assert ask("DELETE", "/api/job")[0] == 200
    assert ask("GET", f"{address}/job")[2]["state"] == "stopped"
    assert ask("GET", "/api/videos/one/job")[2] is None

    opened = []
    monkeypatch.setattr(server.subprocess, "Popen", opened.append)
    assert ask("POST", f"{address}/script")[0] == 400
    found = steps.Progress(script=str(tmp_path / ODD_NAME / "a script v001.docx"))
    monkeypatch.setattr(server, "progress_of", lambda _: found)
    assert ask("POST", f"{address}/script")[0] == 200
    assert opened == [f'explorer /select,"{found.script}"']


@pytest.mark.parametrize(("method", "path"), [("DELETE", "/api/videos/one"), ("POST", "/api/videos/one/steps/read"), ("DELETE", "/api/job"), ("POST", "/api/videos/one/script")])
def test_new_routes_refuse_other_websites(ask, settings, monkeypatch, method, path):  # noqa: F811
    def refuse(*_):
        raise AssertionError("this must not run")

    monkeypatch.setattr(videos_module, "recycle", refuse)
    for headers in ({"X_Roughcut": None, "Sec_Fetch_Site": None}, {"Sec_Fetch_Site": "cross-site"}, {"Host": "evil.example"}):
        assert ask(method, path, {}, **headers)[0] == 403
    assert ask.runner.now() is None


def test_unknown_step_or_video(ask, settings, program):  # noqa: F811
    for step in ("cut", "train", "READ", "read%20--plan"):
        assert ask("POST", f"/api/videos/one/steps/{step}", {})[0] == 422
    for name in ("none", "example", "..%5cconfig", "%2e%2e%2fconfig"):
        assert ask("POST", f"/api/videos/{name}/steps/read", {})[0] in (400, 404, 405)
    assert ask.runner.now() is None


def test_saved_edit_is_only_replaced_on_purpose(ask, settings, program, tmp_path):  # noqa: F811
    edit = tmp_path / "work" / "one" / "final_cut.json"
    edit.parent.mkdir(parents=True)
    edit.write_text("{}", encoding="utf-8")
    for form in ({}, {"replace": False}):
        status, _, content = ask("POST", "/api/videos/one/steps/diff", form)
        assert status == 400 and "saved edit" in content["problem"]
    assert ask.runner.now() is None
    assert ask("POST", "/api/videos/one/steps/diff", {"replace": True})[0] == 200
    ended(ask.runner, edit.parent)


@pytest.mark.parametrize("broken", ["settings", "config", "no config"])
def test_broken_settings_are_explained(ask, settings, program, config_path, broken):  # noqa: F811
    if broken == "no config":
        config_path.unlink()
    else:
        (config_path if broken == "config" else config_path.parent / "projects" / "one.yaml").write_text("a: [", encoding="utf-8")
    for method, path in (("GET", "progress"), ("GET", "job"), ("POST", "steps/read"), ("POST", "script")):
        status, _, content = ask(method, f"/api/videos/one/{path}", {})
        assert status == 400 and content["problem"]


@pytest.fixture
def bin_(monkeypatch, tmp_path):
    """Stands in for the Recycle Bin, so the tests do not fill the one of the user."""
    folder = tmp_path / "bin"
    folder.mkdir()

    def recycle(paths: list[Path]) -> None:
        for path in paths:
            path.rename(folder / path.name)

    monkeypatch.setattr(videos_module, "recycle", recycle)
    return lambda: sorted(path.name for path in folder.iterdir())


@pytest.fixture
def made(config_path, settings):  # noqa: F811
    """What the program made for the video one, and the list of videos."""
    settings("one")
    workspace = config_path.parent / "work" / "one"
    workspace.mkdir(parents=True)
    (workspace / "chunk_index.json").touch()
    return Videos(config_path)


def test_delete_over_the_page(ask, settings, bin_, program, tmp_path):  # noqa: F811
    settings(ODD_NAME)
    assert ask("POST", f"/api/videos/{ODD_ADDRESS}/steps/read", {})[0] == 200
    assert ask("DELETE", f"/api/videos/{ODD_ADDRESS}")[0] == 400
    assert bin_() == []
    ask("DELETE", "/api/job")
    wait_until(lambda: last_job(tmp_path / "work" / ODD_NAME))
    assert ask("DELETE", f"/api/videos/{ODD_ADDRESS}")[0] == 200
    assert bin_() == sorted([ODD_NAME, f"{ODD_NAME}.yaml"])
    assert [entry["name"] for entry in ask("GET", "/api/videos")[2]] == ["one"]
    assert ask("DELETE", f"/api/videos/{ODD_ADDRESS}")[0] == 400


def test_new_video_does_not_show_the_log_of_a_deleted_one(ask, settings, bin_, program, tmp_path):  # noqa: F811
    settings("two")
    ask("POST", "/api/videos/two/steps/build", {})
    ended(ask.runner, tmp_path / "work" / "two")
    assert ask("DELETE", "/api/videos/two")[0] == 200
    settings("two")
    assert ask("GET", "/api/videos/two/job")[2] is None


def test_deleted_folder_does_not_come_back_after_a_stop(ask, settings, bin_, monkeypatch, program, tmp_path):  # noqa: F811
    """The log is saved by a thread that can still be waiting for the last output."""
    follow = Runner._follow

    def slowly(*arguments) -> None:
        time.sleep(0.5)
        follow(*arguments)

    monkeypatch.setattr(Runner, "_follow", slowly)
    settings("two")
    ask("POST", "/api/videos/two/steps/read", {})
    ask("DELETE", "/api/job")
    assert ask("DELETE", "/api/videos/two")[0] == 200
    time.sleep(1.5)
    assert not (tmp_path / "work" / "two").exists()


def test_delete_leaves_other_things_alone(made, bin_, settings, tmp_path):
    settings("two")
    (tmp_path / "work" / "two").mkdir()
    made.delete("one")
    assert bin_() == ["one", "one.yaml"]
    assert made.names() == ["two"] and (tmp_path / "work" / "two").is_dir()


@pytest.mark.parametrize("name", ["none", "example", "", ".", "../config", "ONE"])
def test_only_listed_videos_can_be_deleted(made, bin_, settings, name):
    settings("example")
    with pytest.raises(ConfigError, match="there is no video"):
        made.delete(name)
    assert bin_() == []


@pytest.mark.parametrize("other_id", ["one", "ONE"])
def test_workspace_of_two_settings_files_stays(made, bin_, settings, tmp_path, other_id):
    settings("copy", video_id=other_id)
    made.delete("copy")
    assert bin_() == ["copy.yaml"] and (tmp_path / "work" / "one").is_dir()
    made.delete("one")
    assert bin_() == ["copy.yaml", "one", "one.yaml"]


@pytest.mark.parametrize("name", SHARED_FOLDERS)
def test_folders_of_the_program_are_never_deleted(made, bin_, settings, tmp_path, name):
    with pytest.raises(ConfigError, match="folder of the program"):
        made.create(VideoForm(video_id=name.upper(), resolve_project_name="x", raw_footage_dir="D:/Raw"))
    (tmp_path / "work" / name).mkdir()
    settings("old", video_id=name)
    made.delete("old")
    assert bin_() == ["old.yaml"] and (tmp_path / "work" / name).is_dir()


@pytest.mark.parametrize("key", ["raw_footage_dir", "video_dir", "voiceover_dir", "final_video_dir"])
@pytest.mark.parametrize("folder", ["../work/one", "../WORK/One/mine"])
def test_own_folder_of_the_video_blocks_the_delete(made, bin_, settings, key, folder):
    settings("one", **{key: folder})
    with pytest.raises(ConfigError, match="inside the folder that would be deleted"):
        made.delete("one")
    assert bin_() == []


@pytest.mark.parametrize("owner", ["memes_dir", "youtube_dir", "references", "raw footage of another video"])
def test_any_other_folder_of_the_user_blocks_the_delete(made, bin_, settings, config_path, owner):  # noqa: F811
    """The page promises that the user's own folders are not touched."""
    mine = "work/one/mine"
    values = {"library": dict(LIBRARY), "workspace_dir": "work"}
    if owner == "memes_dir":
        values["library"]["memes_dir"] = mine
    elif owner == "youtube_dir":
        values["youtube_dir"] = mine
    elif owner == "references":
        values["references"] = [{"creator": "Somebody", "folder": mine}]
    else:
        settings("two", raw_footage_dir=f"../{mine}")
    config_path.write_text(yaml.safe_dump(values), encoding="utf-8")
    with pytest.raises(ConfigError):
        made.delete("one")
    assert bin_() == []


def test_delete_with_broken_files(made, bin_, settings, config_path, tmp_path):  # noqa: F811
    settings("two").write_text("video_id: [", encoding="utf-8")
    made.delete("two")
    assert bin_() == ["two.yaml"]
    config_path.write_text("library: [", encoding="utf-8")
    with pytest.raises(ConfigError):
        made.delete("one")
    config_path.unlink()
    made.delete("one")
    assert bin_() == ["one.yaml", "two.yaml"] and (tmp_path / "work" / "one").is_dir()


@pytest.mark.parametrize("old", [
    "library:\n  sfx_dir: D:/Lib/SFX\n  music_dir: D:/Lib/Music\n  png_dir: D:/Lib/PNG\n  green_screen_dir: D:/Lib/Green\nworkspace_dir: work\n",
    "library:\n  png_dir: \"D:/Lib/PNG\"  # images\n  green_screen_dir: 'D:/Lib/Green #2'\nworkspace_dir: work\n",
    "library:\r\n    png_dir:\r\n    green_screen_dir: D:/Lib/Green\r\n    sfx_dir: D:/Lib/SFX\r\nworkspace_dir: work\r\n",
    "library:\n  sfx_dir: D:/Lib/SFX\n  green_screen_dir: D:/Lib/Green\nworkspace_dir: work\nyoutube_dir: ''\n",
    "workspace_dir: work\nlibrary:\n  sfx_dir: D:/Lib/SFX\n  green_screen_dir: D:/Lib/Green",
], ids=["plain", "only old ones with comments", "Windows line ends", "youtube_dir is there", "last line"])
def test_settings_from_before_memes_had_one_folder_can_be_repaired(made, config_path, old):  # noqa: F811
    """The setup page is where the user chooses the folders again."""
    config_path.write_bytes(f"# mine: png_dir was here\n{old}".encode())
    form = LibraryForm(sfx_dir="D:/Lib/SFX", music_dir="D:/Lib/Music", memes_dir="D:/Lib/Memes", youtube_dir="D:/YouTube")
    made.set_library(form)
    assert made.library() == form
    assert config_path.read_text(encoding="utf-8").startswith("# mine: png_dir was here\n")


def test_old_folders_in_braces_are_refused_without_damage(made, config_path):  # noqa: F811
    """Only somebody who writes the file by hand has this, and the message names the lines to remove."""
    config_path.write_text("library: {sfx_dir: D:/Lib/SFX, png_dir: D:/Lib/PNG}\nworkspace_dir: work\n", encoding="utf-8")
    before = config_path.read_bytes()
    with pytest.raises(ConfigError, match="png_dir"):
        made.set_library(LibraryForm(sfx_dir="D:/Lib/SFX", music_dir="D:/Lib/Music", memes_dir="D:/Lib/Memes"))
    assert config_path.read_bytes() == before


def test_delete_during_a_step_of_another_video(ask, settings, bin_, program):  # noqa: F811
    settings("two")
    ask("POST", "/api/videos/one/steps/read", {})
    first_line(ask.runner)
    assert ask("DELETE", "/api/videos/two")[0] == 200
    assert (ask.runner.now().video, ask.runner.now().state) == ("one", "running")
