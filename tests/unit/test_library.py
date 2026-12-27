"""The list of sound files and the user's tags in it."""

import json
import os
import shutil
import wave
from functools import partial

import numpy as np
import pytest

from roughcut.errors import LibraryError, PlanError
from roughcut.ingest.library import scan_library


def write_sound(path, seconds: float = 0.5):
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as file:
        file.setnchannels(1)
        file.setsampwidth(2)
        file.setframerate(8000)
        file.writeframes(bytes(2 * round(seconds * 8000)))
    return path


@pytest.fixture
def folder(tmp_path):
    folder = tmp_path / "sfx"
    write_sound(folder / "boom.wav", 0.5)
    write_sound(folder / "voices" / "Wow \u6620.WAV", 1.25)
    return folder


@pytest.fixture
def scan(folder, tmp_path):
    return lambda *others: scan_library(folder, tmp_path / "work" / "sfx_library.json", others)


@pytest.fixture
def tag(tmp_path):
    """Write tags into the file, the way a user does."""
    def write(**tags):
        path = tmp_path / "work" / "sfx_library.json"
        content = json.loads(path.read_text(encoding="utf-8"))
        for sound in content["sounds"]:
            sound["tag"] = tags.get(sound["name"].partition(".")[0], sound["tag"])
        path.write_text(json.dumps(content), encoding="utf-8")

    return write


def found(library) -> dict:
    return {sound.name: (sound.duration, sound.tag) for sound in library.sounds}


def test_files_are_listed_with_their_length(scan):
    library, problems = scan()
    assert found(library) == {"boom.wav": (0.5, None), "voices/Wow \u6620.WAV": (1.25, None)}
    assert problems == []


def test_files_that_cannot_be_used_are_named(scan, folder):
    write_sound(folder / "empty.wav", 0)
    (folder / "damaged.mp3").write_bytes(b"not a sound")
    (folder / "nothing.wav").write_bytes(b"")
    (folder / "meme.ogg").write_bytes(b"")
    (folder / "read me.txt").write_text("hello", encoding="utf-8")
    (folder / "folder.wav").mkdir()
    write_sound(folder / "._boom.wav")
    library, problems = scan()
    assert list(found(library)) == ["boom.wav", "voices/Wow \u6620.WAV"]
    assert sorted(problems) == [
        "damaged.mp3: holds no readable sound", "empty.wav: holds no readable sound",
        "meme.ogg: Resolve cannot import .ogg, convert it to .wav", "nothing.wav: holds no readable sound",
    ]


def test_tags_survive_what_happens_to_the_files(scan, folder, tag):
    scan()
    tag(boom="loud")
    (folder / "boom.wav").rename(folder / "voices" / "explosion.wav")
    assert found(scan()[0])["voices/explosion.wav"] == (0.5, "loud")
    write_sound(folder / "voices" / "explosion.wav", 2)
    assert found(scan()[0])["voices/explosion.wav"] == (2, "loud")


def test_copies_of_one_file_keep_their_own_tags(scan, folder, tag):
    shutil.copy2(folder / "boom.wav", folder / "copy.wav")
    scan()
    tag(boom="first", copy="second")
    assert {name: value[1] for name, value in found(scan()[0]).items() if value[1]} == {"boom.wav": "first", "copy.wav": "second"}


def test_renamed_file_next_to_a_copy_with_another_tag(scan, folder, tag):
    shutil.copy2(folder / "boom.wav", folder / "copy.wav")
    scan()
    tag(boom="first", copy="second")
    (folder / "boom.wav").rename(folder / "explosion.wav")
    assert {name: value[1] for name, value in found(scan()[0]).items() if value[1]} == {"explosion.wav": "first", "copy.wav": "second"}


def test_second_scan_reads_no_file_again_and_writes_nothing(scan, tmp_path, monkeypatch):
    first = scan()[0]
    path = tmp_path / "work" / "sfx_library.json"
    before = path.stat().st_mtime_ns
    monkeypatch.setattr("roughcut.ingest.library._duration", lambda path: pytest.fail(f"{path} was measured again"))
    assert scan()[0] == first
    assert path.stat().st_mtime_ns == before


def test_changed_and_deleted_files(scan, folder):
    scan()
    write_sound(folder / "boom.wav", 0.75)
    shutil.rmtree(folder / "voices")
    assert found(scan()[0]) == {"boom.wav": (0.75, None)}


def test_folder_with_another_role_inside_this_one(scan, folder):
    write_sound(folder / "music" / "song.wav")
    assert "music/song.wav" in found(scan()[0])
    assert "music/song.wav" not in found(scan(folder, folder / "music", folder.parent)[0])


def test_empty_and_missing_folder(scan, folder):
    shutil.rmtree(folder)
    with pytest.raises(LibraryError, match="sfx does not exist"):
        scan()
    folder.mkdir()
    assert scan()[0].sounds == []


@pytest.mark.parametrize("content", ["", "{", '{"sounds": []}', '{"schema_version": 1, "sounds": [{"name": "boom.wav"}]}'])
def test_damaged_list_is_never_replaced(scan, tmp_path, content):
    path = tmp_path / "work" / "sfx_library.json"
    path.parent.mkdir()
    path.write_text(content, encoding="utf-8")
    with pytest.raises(PlanError, match="sfx_library.json"):
        scan()
    assert path.read_text(encoding="utf-8") == content


def test_other_files_with_the_time_and_size_of_a_tagged_one(scan, folder, tag):
    """Sounds unpacked from one archive often share both. The tag belongs to the file that has it."""
    scan()
    tag(boom="loud")
    stamp = (folder / "boom.wav").stat().st_mtime_ns
    write_sound(folder / "whisper.wav", 0.5)
    os.utime(folder / "whisper.wav", ns=(stamp, stamp))
    tags = {name: value[1] for name, value in found(scan()[0]).items()}
    assert (tags["boom.wav"], tags["whisper.wav"]) == ("loud", None)


def write_beeps(path, *parts: tuple[float, float]):
    """Seconds and loudness from 0 to 1, one after the other."""
    samples = np.concatenate([level * np.sin(np.arange(round(seconds * 8000))) for seconds, level in parts])
    with wave.open(str(path), "wb") as file:
        file.setparams((1, 2, 8000, 0, "NONE", ""))
        file.writeframes((samples * 32767).astype("<i2").tobytes())


def parts(library) -> dict:
    return {sound.name: sound.parts for sound in library.sounds}


def test_sounds_inside_a_file(folder, tmp_path):
    scan = partial(scan_library, folder, tmp_path / "sfx.json", has_parts=True)
    shutil.rmtree(folder / "voices")
    write_beeps(folder / "two.wav", (1, 0), (0.5, 0.5), (1, 0), (0.3, 0.5), (0.4, 0))
    write_beeps(folder / "tiny.wav", (0.004, 0.5))
    library = scan()[0]
    found = parts(library)
    assert (found["boom.wav"], found["tiny.wav"]) == ([], [(0, 0.004)])
    assert np.array(found["two.wav"]) == pytest.approx(np.array([(0.98, 1.55), (2.48, 2.85)]), abs=0.011)  # resampling blurs the edges
    assert library.sounds[0].playable == [(0, 0.5)]  # completely silent
    write_beeps(folder / "two.wav", (0.5, 0.5))
    assert parts(scan()[0])["two.wav"] == [(0, 0.5)]


def test_older_list_is_measured_once_and_keeps_its_tags(folder, tmp_path, tag, scan, monkeypatch):
    path = tmp_path / "work" / "sfx_library.json"
    scan()
    tag(boom="mine")
    content = json.loads(path.read_text(encoding="utf-8"))
    for sound in content["sounds"]:
        del sound["parts"]
        sound["suggestion"] = "pop"
    path.write_text(json.dumps(content), encoding="utf-8")
    first = scan_library(folder, path, has_parts=True)[0]
    assert [(sound.tag, sound.suggestion, sound.parts) for sound in first.sounds] == [("mine", "pop", []), (None, "pop", [])]
    monkeypatch.setattr("roughcut.ingest.library.decode_sound", lambda path: pytest.fail(f"{path} was measured again"))
    assert scan_library(folder, path, has_parts=True)[0] == first
