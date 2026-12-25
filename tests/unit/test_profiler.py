"""Sound metrics, profiles and the profile command, with fakes for Demucs and Whisper."""

import json
import os
import shutil
import subprocess
import sys

import numpy as np
import pytest
import yaml
from edited_video import write_video
from fakes import FakeTranscriber

from roughcut import cli
from roughcut.config import Reference, ReferenceVideo
from roughcut.errors import ProfileError
from roughcut.media.audio import SAMPLE_RATE
from roughcut.profiler import separation
from roughcut.profiler.combine import average, style_distance
from roughcut.profiler.measure import make_target, profile_creator, profile_video
from roughcut.profiler.policy import make_policy
from roughcut.profiler.separation import STEREO_RATE, read_sound
from roughcut.profiler.sound import find_sound_starts, measure_events, measure_speech
from roughcut.schemas.chunk_index import Word
from roughcut.schemas.style_profile import Metrics, TargetProfile

QUIET, LOUD = -70.0, -20.0


def levels(seconds: float, *loud: tuple[float, float], quiet: float = QUIET) -> np.ndarray:
    """Loudness per 10 ms, loud in the given ranges."""
    found = np.full(round(seconds * 100), quiet)
    for start, end in loud:
        found[round(start * 100):round(end * 100)] = LOUD
    return found


def said(*ranges: tuple[float, float]) -> list[Word]:
    """Two words per second."""
    return [Word(start=start + step / 2, end=start + step / 2 + 0.5, text="word") for start, end in ranges for step in range(round((end - start) * 2))]


def test_speech_with_pauses():
    """The model stretches the word before a pause, so loudness decides. The 12 s without speech are no pause."""
    voice = levels(60, (2, 7), (8, 14), (26, 30))
    words = [*said((2, 7)), Word(start=7, end=8, text="stretched"), *said((8, 14), (26, 30))]
    assert measure_speech(words, voice, 60) == {
        "speech_share": 0.25, "words_per_minute": 124, "first_word_seconds": 2, "pause_seconds_median": 1, "pause_seconds_long": 1,
    }


def test_speech_that_never_stops():
    found = measure_speech(said((0, 30)), levels(30, (0, 30)), 30)
    assert (found["speech_share"], found["words_per_minute"], found["pause_seconds_median"]) == (1, 120, None)


def test_no_speech():
    assert measure_speech([], levels(30), 30) == {"speech_share": 0}


def test_words_invented_in_silence_do_not_count():
    """Whisper can write words where nobody speaks. Their time is dropped, so they must not raise the speed."""
    voice = levels(60, (0, 10))
    assert measure_speech(said((0, 10), (40, 44)), voice, 60)["words_per_minute"] == 120


@pytest.mark.parametrize(("loud", "starts"), [
    ([(2, 2.2), (5, 6), (9, 9.1)], [2, 5, 9]),
    ([(2, 2.2), (2.4, 2.6)], [2]),
    ([(0, 10)], []),
    ([(9.95, 10)], [9.95]),
    ([], []),
], ids=["three sounds", "wavering sound", "loud all the time", "last moment", "silence"])
def test_sound_starts(loud, starts):
    assert find_sound_starts(levels(10, *loud)) == pytest.approx(starts, abs=0.05)


def test_music_that_fades_in_is_no_event():
    assert find_sound_starts(np.linspace(-70, -15, 1000)) == []


def test_sound_events_at_cuts_without_leaking_voices():
    others = levels(60, (10, 10.2), (20, 20.2), (30, 30.2), quiet=-60)
    voice = levels(60)
    others[3000:3020], voice[3000:3020] = -35, -20  # a word that is still heard in the other audio
    found = measure_events(others, voice, [10.2, 40], 60)
    assert found == {"sound_events_per_minute": 2, "sound_events_at_cuts": 0.5}


def metrics(**values) -> Metrics:
    base = {
        "cuts_per_minute": 10.0, "first_minute_cuts_per_minute": None, "pacing": [10.0] * 10, "shot_seconds_short": 1.0, "shot_seconds_median": 2.0,
        "shot_seconds_long": 5.0, "zooms_per_minute": 0.0, "zoom_scale": None, "zoom_seconds": None,
    }
    return Metrics(**base | values)


def test_average_uses_weights_and_leaves_out_missing_values():
    combined = average([
        (metrics(cuts_per_minute=10.0, pacing=[0.0] * 10, zoom_scale=1.5), 1), (metrics(cuts_per_minute=40.0, pacing=[40.0] * 10), 3),
    ])
    assert (combined.cuts_per_minute, combined.pacing, combined.zoom_scale, combined.speech_share) == (32.5, [30] * 10, 1.5, None)


def test_aim_is_a_quarter_of_the_way_to_the_target():
    target = metrics(cuts_per_minute=20.0, pacing=[8.0] * 10, zoom_scale=None, speech_share=0.5)
    own = [metrics(cuts_per_minute=value, pacing=[0.0] * 10, zoom_scale=1.5) for value in (8.0, 16.0)]
    policy = make_policy(target, own)
    assert (policy.current_videos, policy.current.cuts_per_minute, policy.aim.cuts_per_minute) == (2, 12, 14)
    assert policy.aim.pacing == [2] * 10
    # Without a value on one side there is nothing to move from or to.
    assert (policy.aim.speech_share, policy.aim.zoom_scale) == (0.5, 1.5)


def test_aim_without_finished_videos_is_the_target():
    policy = make_policy(metrics(), [])
    assert (policy.current, policy.aim) == (None, metrics())


def test_style_distance():
    target = TargetProfile(creators=[], metrics=metrics(cuts_per_minute=20.0, speech_share=0.5))
    found = style_distance("v", metrics(), target)
    assert {metric.name: metric.distance for metric in found.metrics if metric.distance} == {"cuts_per_minute": 0.5}
    assert "speech_share" not in {metric.name for metric in found.metrics}
    assert found.distance == pytest.approx(0.5 / len(found.metrics), abs=0.001)


class FakeSeparator:
    """Every sound is something else than a voice."""

    calls = 0

    def split(self, sound):
        self.calls += 1
        positions = np.arange(len(sound) * SAMPLE_RATE // STEREO_RATE) * STEREO_RATE // SAMPLE_RATE
        others = sound[positions, 0]
        return np.zeros_like(others), others


BEEPS = ["-f", "lavfi", "-i", "aevalsrc='0.3*sin(2764*t)*lt(mod(t,5),0.2)*gte(t,1)':s=48000:d=12"]


@pytest.fixture(scope="module")
def footage(tmp_path_factory):
    """A video of 12 s with a cut and beeps at 5 and 10 s, one without cuts or sound, and variants of the first."""
    folder = tmp_path_factory.mktemp("references")

    def convert(name: str, *options: str, source: str = "picture.mkv") -> None:
        subprocess.run(["ffmpeg", "-v", "error", "-i", str(folder / source), *options, str(folder / name)], check=True)

    write_video(folder / "picture.mkv", [(5, 1, "cut", 1), (7, 2, "cut", 1)])
    write_video(folder / "calm.mkv", [(12, 3, "cut", 1)])
    convert("beeps.mkv", *BEEPS, "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le")
    convert("mono late.mkv", "-itsoffset", "3", "-f", "lavfi", "-i", "sine=d=4:r=44100", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le")
    convert("silent.mkv", "-f", "lavfi", "-i", "anullsrc=d=12", "-map", "0:v", "-map", "1:a", "-c:v", "copy", "-c:a", "pcm_s16le")
    convert("short.mkv", "-t", "4", "-c", "copy")
    subprocess.run(
        ["ffmpeg", "-v", "error", "-f", "lavfi", "-i", "sine=d=12", "-f", "lavfi", "-i", "color=red:s=64x64", "-map", "0", "-map", "1", "-frames:v", "1",
         "-c:v", "mjpeg", "-disposition:v:0", "attached_pic", str(folder / "podcast.mp4")], check=True,
    )
    whole = (folder / "beeps.mkv").read_bytes()
    (folder / "cut off.mkv").write_bytes(whole[: len(whole) * 23 // 25])
    (folder / "damaged.mp4").write_bytes(b"not a video")
    (folder / "empty.mp4").touch()
    return folder


@pytest.fixture
def creator(footage, tmp_path):
    """Measure a folder that holds the given files, stored under new names if wanted."""
    def run(*names, seen=None, separator=None, transcriber=None, videos=None):
        folder = tmp_path / "Creator"
        folder.mkdir(exist_ok=True)
        for name in names:
            source, target = name if isinstance(name, tuple) else (name, name)
            if not (folder / target).exists():
                shutil.copy2(footage / source, folder / target)
        reference = Reference.model_construct(creator="Creator", folder=folder, weight=1.0, videos=videos or {})
        return profile_creator(reference, tmp_path / "out", transcriber or FakeTranscriber(), separator or FakeSeparator(), {} if seen is None else seen)

    return run


@pytest.mark.parametrize(("name", "events", "share"), [("beeps.mkv", 10, 0), ("picture.mkv", None, None), ("silent.mkv", None, None)])
def test_missing_sound_is_missing_and_not_zero(footage, tmp_path, name, events, share):
    found = profile_video(footage / name, tmp_path / "cache.json", FakeTranscriber(), FakeSeparator())
    assert (found.metrics.sound_events_per_minute, found.metrics.speech_share) == (events, share)
    assert found.metrics.cuts_per_minute == 5


def test_mono_audio_that_starts_late_keeps_its_time(footage, tmp_path):
    sound = read_sound(footage / "mono late.mkv", tmp_path)
    loud = np.flatnonzero(np.abs(sound[:, 0]) > 500) / STEREO_RATE
    assert (loud[0], loud[-1]) == pytest.approx((3, 7), abs=0.05)


def test_unusable_videos_are_named_and_the_others_continue(creator, capsys):
    found = creator("damaged.mp4", "empty.mp4", "short.mkv", "beeps.mkv")
    assert [video.file_name for video in found.videos] == ["beeps.mkv"]
    skipped = [line for line in capsys.readouterr().out.splitlines() if line.startswith("skipped")]
    assert [next(name for name in ("damaged.mp4", "empty.mp4", "short.mkv") if name in line) for line in skipped] == ["damaged.mp4", "empty.mp4", "short.mkv"]


def test_sound_file_with_a_cover_picture_does_not_stop_the_run(creator):
    assert [video.file_name for video in creator("beeps.mkv", "podcast.mp4").videos] == ["beeps.mkv"]


def test_video_that_was_cut_off_is_reported(creator, capsys):
    """An interrupted download still opens. Measured without a word, half a video would count as a whole one."""
    creator("cut off.mkv")
    assert [line for line in capsys.readouterr().out.splitlines() if "cut off.mkv" in line and not line.startswith("measuring")]


def test_only_unusable_videos_give_no_profile(creator, tmp_path):
    assert creator("damaged.mp4") is None
    assert not (tmp_path / "out" / "reference_profile.json").exists()


def test_copy_counts_once_and_the_video_with_settings_stays(creator, capsys):
    seen = {}
    videos = {"Z.MKV": ReferenceVideo(weight=2.0, hook_seconds=17.0)}
    found = creator(("beeps.mkv", "a.mkv"), ("beeps.mkv", "z.mkv"), "calm.mkv", seen=seen, videos=videos)
    assert [(video.file_name, video.weight) for video in found.videos] == [("z.mkv", 2), ("calm.mkv", 1)]
    assert "a.mkv is a copy of" in capsys.readouterr().out
    assert found.metrics.cuts_per_minute == round(5 * 2 / 3, 3)
    assert (found.metrics.hook_seconds, found.metrics.sound_events_per_minute) == (17, 10)
    assert make_target([(found, 3.0)]).metrics == found.metrics


def test_unknown_video_in_the_settings_and_missing_folder(creator, tmp_path):
    with pytest.raises(ProfileError, match="nope.mp4"):
        creator("calm.mkv", videos={"nope.mp4": ReferenceVideo()})
    with pytest.raises(ProfileError, match="folder not found"):
        profile_creator(Reference.model_construct(creator="X", folder=tmp_path / "none", videos={}), tmp_path, None, None, {})


def test_video_is_measured_again_only_when_needed(footage, tmp_path):
    path, cache, separator = tmp_path / "video.mkv", tmp_path / "cache.json", FakeSeparator()
    shutil.copy2(footage / "beeps.mkv", path)

    def calls(model: str = "tiny") -> int:
        profile_video(path, cache, FakeTranscriber(model), separator)
        return separator.calls

    assert (calls(), calls()) == (1, 1)
    assert calls("large") == 2
    cache.write_text(cache.read_text(encoding="utf-8")[:200], encoding="utf-8")
    assert calls("large") == 3
    os.utime(path, ns=(0, 1_000_000_000))
    assert calls("large") == 4
    old = json.loads(cache.read_text(encoding="utf-8"))
    cache.write_text(json.dumps(old | {"method": old["method"] - 1}), encoding="utf-8")
    assert calls("large") == 5
    assert sorted(item.name for item in tmp_path.iterdir()) == ["cache.json", "video.mkv"]


@pytest.fixture
def run(footage, tmp_path, monkeypatch):
    monkeypatch.setattr(cli, "Transcriber", FakeTranscriber)
    monkeypatch.setattr(separation, "Separator", FakeSeparator)
    for name, files in {"One": ["beeps.mkv"], "Two": ["calm.mkv"], "final": ["picture.mkv"], "none": []}.items():
        (tmp_path / name).mkdir()
        for file in files:
            shutil.copy2(footage / file, tmp_path / name)

    def start(*creators, project: bool = False, final: str = "final") -> int:
        library = {f"{name}_dir": f"lib/{name}" for name in ("sfx", "music", "png", "green_screen")}
        references = [{"creator": name, "folder": folder, "weight": weight} for name, folder, weight in creators]
        (tmp_path / "config.yaml").write_text(yaml.safe_dump({"library": library, "workspace_dir": "work", "references": references}), encoding="utf-8")
        settings = {"video_id": "my-video", "resolve_project_name": "My Video", "raw_footage_dir": "raw", "final_video_dir": final}
        (tmp_path / "video.yaml").write_text(yaml.safe_dump(settings), encoding="utf-8")
        return cli.main(["profile", *([str(tmp_path / "video.yaml")] if project else []), "--config", str(tmp_path / "config.yaml")])

    return start


def test_profile_command(run, tmp_path, capsys):
    before = {path: path.stat().st_mtime_ns for path in tmp_path.rglob("*.mkv")}
    assert run(("One", "One", 3), ("Two", "Two", 1), ("Nobody", "none", 5), project=True) == 0
    out = capsys.readouterr().out
    assert "no usable video of Nobody" in out
    assert "style distance: " in out
    target = json.loads((tmp_path / "work" / "references" / "target_profile.json").read_text(encoding="utf-8"))
    assert target["creators"] == [{"creator": "One", "weight": 3}, {"creator": "Two", "weight": 1}]
    assert target["metrics"]["cuts_per_minute"] == 3.75
    comparison = json.loads((tmp_path / "work" / "my-video" / "style_comparison.json").read_text(encoding="utf-8"))
    assert next(metric for metric in comparison["metrics"] if metric["name"] == "cuts_per_minute") == {
        "name": "cuts_per_minute", "own": 5, "target": 3.75, "distance": 0.25,
    }
    assert {path: path.stat().st_mtime_ns for path in tmp_path.rglob("*.mkv")} == before


@pytest.mark.parametrize(("creators", "options", "message"), [
    ([], {}, "lists no references"),
    ([("One", "One", 1), ("ONE", "Two", 1)], {}, "lists a creator more than once"),
    ([("One", "One", 0)], {}, "greater than 0"),
    ([("One", "lib/sfx", 1)], {}, "point to the same folder"),
    ([("One", "One", 1), ("Two", "One", 1)], {}, "point to the same folder"),
    ([("One", "One", 1)], {"project": True, "final": "One"}, "point to the same folder"),
    ([("One", "none", 1)], {}, "no reference video could be measured"),
    ([("One", "One", 1)], {"project": True, "final": "none"}, "exactly one finished video, found 0"),
    ([("a/b", "One", 1)], {}, "cannot contain any of"),
])
def test_profile_refuses_wrong_settings(run, capsys, creators, options, message):
    assert run(*creators, **options) == 1
    assert message in capsys.readouterr().err


def test_other_commands_work_without_the_profiler_packages(tmp_path):
    code = (
        "import sys\n"
        "for name in ('torch', 'demucs', 'scenedetect', 'cv2', 'julius'): sys.modules[name] = None\n"
        "from roughcut import cli\n"
        "sys.exit(cli.main(sys.argv[1:]))"
    )
    folders = "".join(f"  {name}_dir: lib/{name}\n" for name in ("sfx", "music", "png", "green_screen"))
    (tmp_path / "config.yaml").write_text(f"library:\n{folders}workspace_dir: work\n", encoding="utf-8")
    (tmp_path / "video.yaml").write_text("video_id: v\nresolve_project_name: V\nraw_footage_dir: raw\n", encoding="utf-8")

    def start(command: str) -> str:
        command_line = [sys.executable, "-c", code, command, str(tmp_path / "video.yaml"), "--config", str(tmp_path / "config.yaml")]
        return subprocess.run(command_line, capture_output=True, encoding="utf-8").stderr

    assert "run the ingest command first" in start("plan")
    assert "is missing, install the profiler packages" in start("profile")
