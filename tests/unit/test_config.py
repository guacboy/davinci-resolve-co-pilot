import pytest
import yaml

from roughcut.config import check_folders, load_config, load_project
from roughcut.errors import ConfigError

CONFIG = {
    "library": {"sfx_dir": "D:/Lib/SFX", "music_dir": "D:/Lib/Music", "png_dir": "D:/Lib/PNG", "green_screen_dir": "D:/Lib/Green"},
    "workspace_dir": "./workspace",
}
PROJECT = {"video_id": "my-video", "resolve_project_name": "My Video", "raw_footage_dir": "D:/Raw/My Video"}


@pytest.fixture
def write(tmp_path):
    def write_file(content: dict | str | bytes, name: str = "settings.yaml"):
        path = tmp_path / name
        text = yaml.safe_dump(content, allow_unicode=True) if isinstance(content, dict) else content
        path.write_bytes(text if isinstance(text, bytes) else text.encode("utf-8"))
        return path

    return write_file


def changed(settings: dict, key: str, value: object) -> dict:
    """Copy settings with one dotted key replaced."""
    first, _, rest = key.partition(".")
    return settings | {first: changed(settings.get(first, {}), rest, value) if rest else value}


def without(settings: dict, key: str) -> dict:
    return {name: value for name, value in settings.items() if name != key}


def test_defaults_match_the_example_file(write, repo_root):
    assert load_config(write(CONFIG)).dead_air == load_config(repo_root / "config.example.yaml").dead_air
    project = load_project(write(PROJECT))
    assert (project.voiceover_dir, project.final_video_dir, project.recording_order) == (None, None, [])


def test_byte_order_mark_is_accepted(write):
    assert load_project(write(b"\xef\xbb\xbf" + yaml.safe_dump(PROJECT).encode())).video_id == "my-video"


@pytest.mark.parametrize("content", [
    pytest.param("", id="empty"),
    pytest.param("# only a comment\n", id="comment"),
    pytest.param("- a\n- b\n", id="list"),
    pytest.param("a: [1,\n", id="broken yaml"),
    pytest.param("video_id: caf\u00e9".encode("latin-1"), id="not utf-8"),
])
def test_unusable_file_is_a_config_error(write, content):
    path = write(content)
    with pytest.raises(ConfigError, match="settings.yaml"):
        load_project(path)


def test_missing_file_and_folder_are_config_errors(tmp_path):
    for path in (tmp_path / "missing.yaml", tmp_path):
        with pytest.raises(ConfigError, match="cannot be read"):
            load_config(path)


@pytest.mark.parametrize(("key", "value"), [
    ("unknown_key", 1),
    ("library.extra_dir", "D:/x"),
    ("library.sfx_dir", 5),
    ("library.sfx_dir", ""),
    ("library.sfx_dir", None),
    ("workspace_dir", ["a"]),
    ("dead_air.padding_ms", 19),
    ("dead_air.padding_ms", 201),
    ("dead_air.padding_ms", 150.5),
    ("dead_air.padding_ms", "150"),
    ("dead_air.mic_silence_db", 1),
    ("dead_air.mic_silence_db", float("nan")),
    ("dead_air.min_silence_seconds", 0.1),
    ("dead_air.game_event_db", 0),
    ("transcription.model", None),
])
def test_bad_config_value_names_the_key(write, key, value):
    with pytest.raises(ConfigError) as error:
        load_config(write(changed(CONFIG, key, value)))
    assert f"  {key}: " in str(error.value)


@pytest.mark.parametrize(("key", "value"), [
    ("video_id", 2026),
    ("video_id", ""),
    ("video_id", "a/b"),
    ("video_id", "a\\b"),
    ("video_id", ".."),
    ("video_id", "part 1."),
    ("video_id", " padded "),
    ("video_id", "tab\there"),
    pytest.param("video_id", "NUL", id="video_id-NUL is a device name on Windows"),
    pytest.param("video_id", "com1.part 2", id="video_id-device name with an extension"),
    ("resolve_project_name", ""),
    ("recording_order", "one.mkv"),
    ("recording_order", [1]),
])
def test_bad_project_value_names_the_key(write, key, value):
    with pytest.raises(ConfigError) as error:
        load_project(write(changed(PROJECT, key, value)))
    assert f"  {key}" in str(error.value)


@pytest.mark.parametrize("key", ["library", "workspace_dir"])
def test_missing_config_key_is_named(write, key):
    with pytest.raises(ConfigError, match=f"  {key}: Field required"):
        load_config(write(without(CONFIG, key)))


@pytest.mark.parametrize("key", list(PROJECT))
def test_missing_project_key_is_named(write, key):
    with pytest.raises(ConfigError, match=f"  {key}: Field required"):
        load_project(write(without(PROJECT, key)))


@pytest.mark.parametrize("path", [
    r"D:\new", r"D:\YouTube", r"D:\x", r"D:\PNG", r"D:\New", r"D:\Library", r"D:\_Raw",
])
def test_backslashes_in_double_quotes_are_refused(write, path):
    """YAML turns \\n, \\P, \\N, \\L and \\_ into invisible characters, so the folder would be a wrong one."""
    text = f'video_id: a\nresolve_project_name: b\nraw_footage_dir: "{path}"\n'
    with pytest.raises(ConfigError, match="forward slashes"):
        load_project(write(text))


def test_repeated_key_is_refused(write):
    """YAML keeps the last one, so the first folder would be ignored without a word."""
    text = yaml.safe_dump(PROJECT) + "raw_footage_dir: D:/Other\n"
    with pytest.raises(ConfigError, match="raw_footage_dir"):
        load_project(write(text))
    with pytest.raises(ConfigError, match="padding_ms is set more than once"):
        load_config(write(yaml.safe_dump(CONFIG) + "dead_air: {padding_ms: 100, 'padding_ms': 200}\n"))


@pytest.mark.parametrize("written", [
    "D:/Raw/Caf\u00e9 Video", "D:/Raw/Caf\u00e9 Video/", "D:\\Raw\\Caf\u00e9 Video", " D:/Raw/x/../Caf\u00e9 Video ",
])
def test_spellings_of_one_path_load_the_same(write, written):
    project = load_project(write(changed(PROJECT, "raw_footage_dir", written)))
    assert str(project.raw_footage_dir) == "D:\\Raw\\Caf\u00e9 Video"


def test_relative_path_counts_from_the_settings_file(write, tmp_path, monkeypatch, repo_root):
    path = write(CONFIG)
    monkeypatch.chdir(repo_root)
    assert load_config(path).workspace_dir == tmp_path / "workspace"


@pytest.mark.parametrize("value", ["", None])
@pytest.mark.parametrize("key", ["voiceover_dir", "final_video_dir"])
def test_optional_folders_can_be_empty(write, key, value):
    assert getattr(load_project(write(changed(PROJECT, key, value))), key) is None


@pytest.mark.parametrize("same", ["D:/Lib/Music", "d:\\lib\\MUSIC\\", "D:/Lib/x/../Music"])
def test_two_roles_on_one_folder(write, same):
    with pytest.raises(ConfigError, match="library.sfx_dir and library.music_dir"):
        load_config(write(changed(CONFIG, "library.sfx_dir", same)))
    with pytest.raises(ConfigError, match="raw_footage_dir and voiceover_dir"):
        load_project(write(PROJECT | {"raw_footage_dir": "D:/Lib/Music", "voiceover_dir": same}))
    config = load_config(write(CONFIG))
    project = load_project(write(changed(PROJECT, "voiceover_dir", same)))
    with pytest.raises(ConfigError, match="library.music_dir and voiceover_dir"):
        check_folders(config, project)


def test_nested_folders_are_allowed(write):
    config = load_config(write(changed(CONFIG, "library.sfx_dir", "D:/Lib/Music/SFX")))
    check_folders(config, load_project(write(changed(PROJECT, "voiceover_dir", "D:/Lib/Music/Voice"))))
