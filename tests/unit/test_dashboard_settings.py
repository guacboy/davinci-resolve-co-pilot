"""What the dashboard writes into the settings files of the user."""

import os
import time
from concurrent.futures import ThreadPoolExecutor
from threading import Event

import pytest
import yaml
from pydantic import RootModel

from roughcut.config import _load, load_config, load_project
from roughcut.dashboard.settings_file import change_settings, read_settings, save_settings
from roughcut.dashboard.videos import LibraryForm, VideoForm, Videos, form_of
from roughcut.errors import ConfigError

LIBRARY = {"sfx_dir": "D:/Lib/SFX", "music_dir": "D:/Lib/Music", "memes_dir": "D:/Lib/Memes"}
VIDEO = """# my notes
video_id: "one"   # never change
resolve_project_name: "One"
raw_footage_dir: "D:/Raw/One"
voiceover_dir: ""
final_video_dir: ""
recording_order: []
webcam:   # not set yet
"""


@pytest.fixture
def videos(tmp_path):
    (tmp_path / "projects").mkdir()
    return Videos(tmp_path / "config.yaml")


@pytest.fixture
def write(videos):
    def run(text: str | bytes, name: str = "one"):
        path = videos.folder / f"{name}.yaml"
        path.write_bytes(text if isinstance(text, bytes) else text.encode())
        return path

    return run


def form(**changes) -> VideoForm:
    return VideoForm(**{"video_id": "one", "resolve_project_name": "One", "raw_footage_dir": "D:/Raw/One"} | changes)


@pytest.mark.parametrize(("text", "changes", "expected"), [
    pytest.param("a: 1  # why\nb: 2\n", {"a": "x"}, 'a: "x"  # why\nb: 2\n', id="comment behind the value"),
    pytest.param("a:   # why\nb: 2\n", {"a": [1, 2]}, "a: [1, 2]   # why\nb: 2\n", id="no value yet"),
    pytest.param("a: 1", {"b": "x"}, 'a: 1\nb: "x"\n', id="new key without a line end"),
    pytest.param("", {"a.b": 1, "a.c": 2}, "a:\n  b: 1\n  c: 2\n", id="empty file"),
    pytest.param("# only this\n", {"a": 1}, "# only this\na: 1\n", id="only a comment"),
    pytest.param("a:\n  # first\n  - x\n  - y\n# about b\nb: 2\n", {"a": []}, "a: []\n# about b\nb: 2\n", id="list with dashes"),
    pytest.param("a:\n- x  # best\nb: 2\n", {"a": ["y"]}, 'a: ["y"]  # best\nb: 2\n', id="list without indent"),
    pytest.param("a: [x,\n  y]\nb: 2\n", {"a": ["z"]}, 'a: ["z"]\nb: 2\n', id="list over two lines"),
    pytest.param("l:\n    # mine\n    c: 1\n", {"l.a": 2, "l.b": 3}, "l:\n    # mine\n    a: 2\n    b: 3\n    c: 1\n", id="new keys in a group"),
    pytest.param("l: {c: 1}\n", {"l.a": 2, "l.c": 3}, "l: {a: 2, c: 3}\n", id="group in braces"),
    pytest.param("a: 'it''s'\r\nb: 2\r\n", {"a": 'say "hi" \u00e9\U0001f3ae'}, 'a: "say \\"hi\\" \u00e9\U0001f3ae"\r\nb: 2\r\n', id="quotes, emoji and Windows line ends"),
    pytest.param('"a:b": 1\na: 2\n', {"a:b": 3}, '"a:b": 3\na: 2\n', id="colon in a key"),
])
def test_only_the_value_changes(text, changes, expected):
    assert change_settings(text, changes) == expected


@pytest.mark.parametrize(("text", "changes"), [
    pytest.param("a: |\n  long\n  text\nb: 2\n", {"a": "x"}, id="text over several lines"),
    pytest.param("a: >-\n  long\n  text\n", {"a": "x", "b": 3}, id="folded text at the end"),
    pytest.param("a: &same one\nb: *same\n", {"b": "x"}, id="reference to another value"),
    pytest.param("a: &same one\nb: *same\n", {"a": "x", "b": "y"}, id="both values of a reference"),
    pytest.param("l:\nb: 2\n", {"l.c": 1, "l.d": 2}, id="empty group"),
    pytest.param("l: {}\n", {"l.c": 1}, id="empty group in braces"),
    pytest.param("  a: 1\n  b: 2\n", {"c": 3}, id="everything indented"),
    pytest.param("{a: 1, b: 2}\n", {"c": 3}, id="everything in braces"),
    pytest.param("a: 1\n...\n", {"c": 3}, id="end mark"),
])
def test_unusual_yaml_is_never_damaged_without_a_word(tmp_path, text, changes):
    """The file has the new values and all the others, or saving is refused and it stays as it was."""
    wanted = yaml.safe_load(text)
    for key, value in changes.items():
        group, _, name = key.rpartition(".")
        if group:
            wanted[group] = (wanted[group] or {}) | {name: value}
        else:
            wanted[name] = value
    path = tmp_path / "one.yaml"
    path.write_text(text, encoding="utf-8")
    try:
        save_settings(path, change_settings(text, changes), lambda file: _load(file, RootModel[dict]))
    except ConfigError:
        assert path.read_text(encoding="utf-8") == text
    else:
        assert yaml.safe_load(path.read_text(encoding="utf-8")) == wanted


@pytest.mark.parametrize("text", ["a: [1,\n", "- a\n", "just text\n", "a: *nothing\n"])
def test_broken_file_is_refused(text):
    with pytest.raises(ConfigError, match="nothing was changed"):
        change_settings(text, {"a": 1})


def test_failed_check_keeps_the_old_file(tmp_path):
    path = tmp_path / "one.yaml"
    path.write_text("old", encoding="utf-8")

    def check(file):
        raise ConfigError(f"{file}: is wrong")

    with pytest.raises(ConfigError) as error:
        save_settings(path, "new", check)
    assert str(error.value) == "one.yaml: is wrong"
    assert [(file.name, file.read_text(encoding="utf-8")) for file in tmp_path.iterdir()] == [("one.yaml", "old")]


def test_windows_that_save_at_the_same_time_keep_the_changes_of_each_other(videos, write):
    write(VIDEO)
    old = videos.load("one")

    def save(number: int) -> None:
        videos.set_webcam("one", [number, 0, 100, 100])
        videos.change("one", form_of(old).model_copy(update={"resolve_project_name": f"New {number}"}))

    with ThreadPoolExecutor(8) as pool:
        list(pool.map(save, range(1, 41)))
    project = videos.load("one")
    assert project.webcam[0] in range(1, 41) and project.resolve_project_name.startswith("New ")
    assert [file.name for file in videos.folder.iterdir()] == ["one.yaml"]


def test_video_never_disappears_from_the_list_during_a_save(videos, write):
    """The page reads the list whenever it likes, also in a second window."""
    write(VIDEO)
    is_done, seen = Event(), []

    def look() -> None:
        while not is_done.is_set():
            seen.append(videos.names())

    with ThreadPoolExecutor(1) as pool:
        looking = pool.submit(look)
        try:
            for number in range(150):
                videos.set_webcam("one", [number % 50, 0, 100, 100])
        finally:
            is_done.set()
        looking.result()
    assert len(seen) > 100
    assert [names for names in seen if names != ["one"]] == []


def test_file_that_another_program_has_open(videos, write):
    """It is saved, or the user is told and the old file stays."""
    path = write(VIDEO)
    with path.open(encoding="utf-8"):
        try:
            videos.set_webcam("one", [75, 75, 100, 100])
            saved = True
        except ConfigError as error:
            assert "one.yaml cannot be saved" in str(error)
            saved = False
    assert path.read_text(encoding="utf-8") == (VIDEO.replace("webcam:", "webcam: [75, 75, 100, 100]") if saved else VIDEO)
    assert [file.name for file in videos.folder.iterdir()] == ["one.yaml"]


@pytest.mark.parametrize("is_new", [True, False])
@pytest.mark.parametrize("name", ['a"b', "a<b", "a|b", "a?b", "a*b", "x" * 300])
def test_file_name_that_windows_does_not_allow_is_explained(tmp_path, name, is_new):
    """The cleanup fails on such a name too, and must not hide the message."""
    with pytest.raises(ConfigError, match="cannot be saved"):
        save_settings(tmp_path / f"{name}.yaml", VIDEO, lambda path: None, is_new)
    assert list(tmp_path.iterdir()) == []


def test_file_named_differently_than_its_id(videos, write):
    path = write(VIDEO, "renamed")
    videos.change("renamed", form(video_id="renamed", resolve_project_name="New"))
    assert path.read_text(encoding="utf-8") == VIDEO.replace('"One"', '"New"')


@pytest.mark.parametrize("name", ["one", "ONE"])
def test_id_of_a_file_that_was_renamed_by_hand_is_taken(videos, write, name):
    """Both videos would use the same workspace folder."""
    write(VIDEO, "renamed")
    write("video_id: [", "broken")
    with pytest.raises(ConfigError, match="renamed.yaml already uses the name"):
        videos.create(form(video_id=name))
    assert videos.create(form(video_id="two")) == "two"


def test_new_video(videos):
    made = form(video_id="My caf\u00e9 v1.0", raw_footage_dir=' "D:\\Raw\\One" ', voiceover_dir="D:\\Voice", recording_order=["b.mkv", "a's.mkv"])
    assert videos.create(made) == "My caf\u00e9 v1.0"
    project = videos.load("My caf\u00e9 v1.0")
    assert (project.video_id, project.raw_footage_dir.as_posix(), project.voiceover_dir.as_posix()) == ("My caf\u00e9 v1.0", "D:/Raw/One", "D:/Voice")
    assert (project.final_video_dir, project.recording_order, project.webcam) == (None, ["b.mkv", "a's.mkv"], None)


@pytest.mark.parametrize("name", ["", " ", "a/b", "..\\a", "..", "C:a", "con", "Example", "a.", "a\n", "x" * 300])
def test_unusable_name_is_refused(videos, name):
    with pytest.raises(ConfigError):
        videos.create(form(video_id=name))
    assert list(videos.folder.iterdir()) == []


@pytest.mark.parametrize("name", ["one", "ONE"])
def test_existing_video_is_never_replaced(videos, write, name):
    path = write(VIDEO)
    with pytest.raises(ConfigError, match="already exists"):
        videos.create(form(video_id=name))
    assert path.read_text(encoding="utf-8") == VIDEO


def test_wrong_folders_are_refused(videos, write):
    path = write(VIDEO)
    videos.config_path.write_text(yaml.safe_dump({"library": LIBRARY, "workspace_dir": "./workspace"}), encoding="utf-8")
    for folders in ({"raw_footage_dir": ""}, {"raw_footage_dir": "D:Raw"}, {"raw_footage_dir": "d:\\lib\\sfx"}, {"voiceover_dir": "D:/Raw/One"}):
        with pytest.raises(ConfigError):
            videos.change("one", form(**folders))
    assert path.read_text(encoding="utf-8") == VIDEO


@pytest.mark.parametrize("name", ["two", "../config", "..\\config", "example", ""])
def test_only_listed_videos_can_be_opened(videos, write, name):
    write(VIDEO)
    write(VIDEO, "example")
    for action in (videos.load, lambda name: videos.change(name, form()), lambda name: videos.set_webcam(name, [0, 0, 10, 10])):
        with pytest.raises(ConfigError, match="there is no video"):
            action(name)


def test_the_id_stays(videos, write):
    write(VIDEO)
    videos.change("one", form(video_id="other", resolve_project_name="New"))
    assert (videos.load("one").video_id, videos.load("one").resolve_project_name) == ("one", "New")


def test_byte_order_mark_and_windows_line_ends(videos, write):
    path = write(b"\xef\xbb\xbf" + VIDEO.replace("\n", "\r\n").encode())
    videos.set_webcam("one", [75.5, 75, 100, 100])
    assert read_settings(path) == VIDEO.replace("webcam:", "webcam: [75.5, 75, 100, 100]").replace("\n", "\r\n")


@pytest.mark.parametrize("text", [
    pytest.param(VIDEO.replace("recording_order: []", "recording_order:\n  - b.mkv  # the intro\n  - a.mkv"), id="comments in a list"),
    pytest.param(VIDEO.replace("D:/Raw/One", "../raw"), id="relative folder"),
    pytest.param("video_id: one\nresolve_project_name: One\nraw_footage_dir: D:/Raw/One\n", id="short file without quotes"),
])
def test_values_the_user_did_not_change_are_not_rewritten(videos, write, text):
    """The page always sends the whole form. README.md promises that comments stay."""
    path = write(text)
    videos.change("one", form_of(videos.load("one")).model_copy(update={"resolve_project_name": "New"}))
    assert videos.load("one").resolve_project_name == "New"
    before = [line for line in text.splitlines() if "resolve_project_name" not in line]
    assert [line for line in path.read_text(encoding="utf-8").splitlines() if "resolve_project_name" not in line] == before


def test_newest_video_stays_first_after_an_older_one_is_changed(videos, write):
    write(VIDEO)
    time.sleep(0.05)
    write(VIDEO.replace("one", "two"), "two")
    assert videos.names() == ["two", "one"]
    videos.set_webcam("one", [75, 75, 100, 100])
    assert videos.names() == ["two", "one"]


def test_first_library_keeps_the_comments_of_the_example(videos, repo_root):
    assert videos.library() is None
    example = (repo_root / "config.example.yaml").read_text(encoding="utf-8")
    videos.config_path.with_name("config.example.yaml").write_text(example, encoding="utf-8")
    videos.set_library(LibraryForm(**LIBRARY | {"sfx_dir": '"E:\\My SFX"'}))
    assert videos.library() == LibraryForm(**LIBRARY | {"sfx_dir": "E:/My SFX"})
    comments = [line for line in example.splitlines() if line.startswith("#")]
    assert [line for line in videos.config_path.read_text(encoding="utf-8").splitlines() if line.startswith("#")] == comments


@pytest.mark.parametrize("library", ["library:\n", "library:\n  # sfx_dir: D:/Old\n", "library: {}\n", "library: null  # later\n", "library:  # later\n", "", "library:\n  sfx_dir: D:/Old\n"])
def test_library_with_missing_folders_can_be_repaired(videos, library):
    """The setup page shows this problem and tells the user to choose the folders again."""
    videos.config_path.write_text(f"{library}workspace_dir: ./workspace\n", encoding="utf-8")
    videos.set_library(LibraryForm(**LIBRARY))
    assert {name: folder.as_posix() for name, folder in load_config(videos.config_path).library} == LIBRARY


def test_library_in_two_roles_is_refused(videos):
    videos.config_path.write_text(yaml.safe_dump({"library": LIBRARY, "workspace_dir": "./workspace"}), encoding="utf-8")
    before = videos.config_path.read_bytes()
    with pytest.raises(ConfigError, match="same folder"):
        videos.set_library(LibraryForm(**LIBRARY | {"music_dir": "d:\\lib\\sfx\\"}))
    assert videos.config_path.read_bytes() == before


def test_write_protected_file_is_a_readable_error(videos, write):
    path = write(VIDEO)
    os.chmod(path, 0o444)
    try:
        with pytest.raises(ConfigError, match="one.yaml cannot be saved"):
            videos.set_webcam("one", [0, 0, 10, 10])
        assert load_project(path).webcam is None
        assert [file.name for file in videos.folder.iterdir()] == ["one.yaml"]
    finally:
        os.chmod(path, 0o666)


@pytest.mark.parametrize("folder, expected", [
    ("D:/YouTube/Caf\u00e9 & Bar v1.0", "cafe-bar-v1-0"),
    (' "D:\\YouTube\\My Video\\" ', "my-video"),
    ("D:/YouTube/\u05e9\u05dc\u05d5\u05dd", "video"),
    ("D:/YouTube/One", "one-2"),
    ("D:/YouTube/training", "training-2"),
    ("D:/YouTube/con", "con-2"),
    ("D:/", "video"),
])
def test_new_video_is_named_after_its_folder(videos, write, folder, expected):
    write(VIDEO)
    assert videos.create(form(video_id="", video_dir=folder)) == expected
    assert videos.load(expected).video_id == expected


def test_long_folder_name_is_cut_without_a_dash_at_the_end(videos):
    name = videos.create(form(video_id="", video_dir=f"D:/YouTube/{'a' * 59} {'b' * 30}"))
    assert name == "a" * 59


def test_automatic_name_skips_every_name_that_is_in_use(videos, write, tmp_path):
    """my-video is a settings file, -2 an ID in a renamed file, -3 a workspace folder of a deleted video, -4 a broken file."""
    videos.config_path.write_text(yaml.safe_dump({"library": LIBRARY, "workspace_dir": "work"}), encoding="utf-8")
    write(VIDEO.replace('"one"', '"My-Video"'), "My-Video")
    write(VIDEO.replace('"one"', '"my-video-2"'), "renamed")
    left = tmp_path / "work" / "my-video-3" / "plans" / "edit_plan_v001.json"
    left.parent.mkdir(parents=True)
    left.touch()
    write("video_id: [", "my-video-4")
    assert videos.create(form(video_id="", video_dir="D:/YouTube/My Video")) == "my-video-5"
    assert left.exists()


@pytest.mark.parametrize("folder", ["", "  ", '""'])
def test_video_without_a_name_and_a_folder_is_refused(videos, folder):
    with pytest.raises(ConfigError):
        videos.create(form(video_id="", video_dir=folder))
    assert list(videos.folder.iterdir()) == []


def test_new_video_with_broken_shared_settings_is_refused(videos):
    """Without them, it is not known which names the workspace uses."""
    videos.config_path.write_text("library: [", encoding="utf-8")
    with pytest.raises(ConfigError, match="config.yaml"):
        videos.create(form(video_id="", video_dir="D:/YouTube/My Video"))
    assert list(videos.folder.iterdir()) == []


def test_two_windows_create_a_video_from_the_same_folder(videos):
    """The user never chose the name, so a taken one is not their problem."""
    with ThreadPoolExecutor(8) as pool:
        names = list(pool.map(lambda _: videos.create(form(video_id="", video_dir="D:/YouTube/My Video")), range(8)))
    assert sorted(names) == ["my-video", *(f"my-video-{number}" for number in range(2, 9))]
    assert sorted(videos.names()) == sorted(names)
