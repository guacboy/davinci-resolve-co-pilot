"""Training examples: the right answers from a finished edit, and the file with all of them."""

import json
import shutil
from dataclasses import replace

import pytest
from finished import finish
from talk import say
from test_director import LINES, Desk

from roughcut import cli
from roughcut.planners.task import Part, answer_schema, video_parts
from roughcut.training.labels import right_answer
from roughcut.training.split import held_out

ALL = [(0.85, 2.65), (11.85, 13.25), (79.85, 80.85)]  # what the draft keeps, 4.2 s long


@pytest.fixture
def desk(tmp_path, new_recording):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((LINES, 100))
    desk.add_sounds(boom=1)
    return desk


def answer_for(desk, final):
    """The rows are First we go left, Then it explodes, Game over."""
    video = desk.video
    index = video.load_index()
    draft = video.draft(index)
    [part] = video_parts(index, draft, video.footage(index), None)
    found = right_answer(part, draft, final, video.sound_library("sfx").sounds)
    return found.cut, [(sound.row, sound.seconds, sound.file) for sound in found.sfx], found.voiceovers


@pytest.mark.parametrize(("shown", "more", "cut"), [
    pytest.param(ALL, {}, [], id="untouched"),
    pytest.param([ALL[0], ALL[2]], {}, [2], id="one cut"),
    pytest.param([ALL[2], ALL[1], ALL[0], ALL[0]], {}, [], id="reordered and repeated"),
    pytest.param(ALL, {"speed": 400.0}, [], id="fast"),
    pytest.param([(0.85, 1.7), *ALL[1:]], {}, [1], id="less than half"),
    pytest.param([(0.85, 1.8), *ALL[1:]], {}, [], id="more than half"),
    pytest.param([(0, 100)], {}, [], id="silence brought back"),
    pytest.param([(30, 40)], {}, [1, 2, 3], id="only silence"),
])
def test_cut_rows(desk, shown, more, cut):
    assert answer_for(desk, finish(desk, *shown, **more)) == (cut, [], [])


@pytest.mark.parametrize(("sounds", "expected"), [
    pytest.param([("boom.wav", 2.3)], [(2, 0.5, "boom.wav")], id="inside"),
    pytest.param([("BOOM.wav", 1.8)], [(2, 0.0, "boom.wav")], id="on the first frame after a cut, other case"),
    pytest.param([("boom.wav", 3.15)], [(2, 1.4, "boom.wav")], id="0.05 s before a cut"),
    pytest.param([("boom.wav", 3.18)], [(2, 1.4, "boom.wav")], id="last frame before a cut"),
    pytest.param([("boom.wav", 50)], [], id="after the last footage"),
    pytest.param([("deleted.wav", 2.3)], [], id="no longer in the library"),
    pytest.param([("boom.wav", 2.3), ("boom.wav", 2.8, 0.5)], [(2, 0.5, "boom.wav")], id="split in two"),
    pytest.param([("boom.wav", 0.5), ("boom.wav", 2.3)], [(1, 0.5, "boom.wav"), (2, 0.5, "boom.wav")], id="twice"),
])
def test_sounds(desk, sounds, expected):
    assert answer_for(desk, finish(desk, *ALL, sounds=sounds)) == ([], expected, [])


def test_sound_over_fast_footage_is_measured_in_the_recording(desk):
    assert answer_for(desk, finish(desk, *ALL, sounds=[("boom.wav", 1.15)], speed=200.0)) == ([], [(2, 0.5, "boom.wav")], [])


@pytest.mark.parametrize(("after", "expected"), [(0.0, [0.0]), (29.96, [30.0]), (30.0, [30.0]), (30.04, [30.0]), (30.1, []), (45.0, [])])
def test_latest_moment_of_a_sound(desk, after, expected):
    """The model can only answer up to 30 s, so a later sound must not be taught."""
    desk.ingest((say(" ".join(["word"] * 150), 1, length=0.4), 100))
    final = finish(desk, (0, 100), sounds=[("boom.wav", 0.85 + after)])
    video = desk.video
    index = video.load_index()
    draft, library = video.draft(index), video.sound_library("sfx").sounds
    footage = video.footage(index)
    [chapter] = index.chapters
    blocks = tuple(footage.blocks.values())
    whole = replace(blocks[0], end=blocks[-1].end, words=tuple(word for block in blocks for word in block.words))
    part = Part(chapter.id, (whole,), "")
    found = right_answer(part, draft, final, library)
    assert [sound.seconds for sound in found.sfx] == expected
    allowed = answer_schema(part, library)["properties"]["sfx"]["items"]["properties"]["seconds"]["enum"]
    assert set(expected) <= set(allowed) and (allowed[0], allowed[-1], len(allowed)) == (0, 30, 301)


def test_sound_and_voiceover_on_a_row_that_counts_as_cut(desk):
    final = finish(desk, ALL[0], (11.85, 12.3), ALL[2], sounds=[("boom.wav", 1.9)], takes=[(1.9, "rec01", 11.95, "hi")])
    assert answer_for(desk, final) == ([2], [], [])


def test_voiceovers(desk):
    takes = [(0.1, "rec01", 0.95, "a"), (0.5, "rec01", 1.35, "b"), (3.3, "rec01", 79.95, "c"), (90, None, None, "d")]
    assert answer_for(desk, finish(desk, *ALL, takes=takes)) == ([], [], [1, 3])


def test_other_padding_since_the_plan(desk):
    """The labels compare with a new draft, so wider or tighter cuts are no decision about a sentence."""
    final = finish(desk, *ALL)
    for milliseconds in (100, 200):
        desk.set_padding(milliseconds)
        assert answer_for(desk, final) == ([], [], [])


@pytest.fixture
def dataset(desk, capsys):
    path = desk.folder / "work" / "training" / "dataset.jsonl"

    def run():
        capsys.readouterr()
        code = cli.main(["dataset", "--config", str(desk.config)])
        lines = path.read_text(encoding="utf-8").splitlines() if path.exists() else []
        return code, "".join(capsys.readouterr()), [json.loads(line) for line in lines]

    return run


def another(desk, name, recorded=1, lines=LINES):
    more = Desk(desk.folder, desk.new_recording, name)
    more.ingest((lines, 100), recorded=recorded)
    return more


def test_broken_video_does_not_stop_the_others(desk, dataset):
    finish(desk, ALL[0], ALL[2])
    another(desk, "unfinished")
    damaged = another(desk, "damaged")
    finish(damaged, *ALL)
    (damaged.workspace / "final_cut.json").write_text("{", encoding="utf-8")
    changed = another(desk, "changed")
    finish(changed, *ALL)
    changed.ingest((LINES, 101))
    (desk.folder / "projects" / "broken.yaml").write_text("video_id: [", encoding="utf-8")
    code, out, examples = dataset()
    assert code == 0
    assert "unfinished: has no finished edit yet" in out and "damaged: " in out and "changed: its finished edit was read with other recordings" in out
    assert "broken.yaml" in out and "1 examples from 1 videos" in out
    assert [(example["video_id"], json.loads(example["answer"])) for example in examples] == [("my-video", {"cut": [2], "sfx": [], "voiceovers": []})]


def test_new_transcript_after_the_diff_still_gives_labels(desk, dataset):
    finish(desk, ALL[0], ALL[2])
    desk.ingest(([*say("First we went left.", 1), *say("Then it exploded.", 12), *say("Game over.", 80)], 100))
    [example] = dataset()[2]
    assert "2 1.1 Then it exploded." in example["question"] and json.loads(example["answer"])["cut"] == [2]


def test_failed_run_keeps_the_old_file(desk, dataset):
    code, out, _ = dataset()
    assert (code, "no video has a finished edit yet" in out) == (1, True)
    finish(desk, *ALL)
    before = dataset()[2]
    (desk.workspace / "final_cut.json").write_text("{", encoding="utf-8")
    code, out, after = dataset()
    assert (code, after, "final_cut.json" in out) == (1, before, True)
    assert [path.name for path in (desk.folder / "work" / "training").iterdir()] == ["dataset.jsonl"]


def test_two_settings_files_for_one_video(desk, dataset):
    """A copied settings file must not put every example into the file twice."""
    finish(desk, *ALL)
    shutil.copy(desk.project, desk.project.with_name("copy.yaml"))
    code, _, examples = dataset()
    assert len(examples) == (1 if code == 0 else 0)


def test_examples_hold_no_paths(desk, dataset):
    finish(desk, *ALL, sounds=[("boom.wav", 0.5)])
    text = json.dumps(dataset()[2])
    assert not [found for found in ("C:", str(desk.folder.name), "clip 1", ".mkv") if found in text]


def test_newest_videos_are_held_out():
    recorded = {f"v{number}": number for number in range(1, 12)}
    assert held_out(recorded) == held_out(dict(reversed(recorded.items()))) == {"v9", "v10", "v11"}
    assert held_out({"only": 0}) == {"only"}
    assert held_out({"a": 5, "b": 5, "c": 5}) == {"c"}


def test_held_out_videos_stay_held_out_when_newer_ones_follow():
    """A video that was trained on would score too well later."""
    trained: set[str] = set()
    for count in range(1, 40):
        recorded = {f"v{number:02d}": number for number in range(count)}
        unseen = held_out(recorded)
        assert not unseen & trained
        trained |= set(recorded) - unseen
