"""Plans of different planners compared with finished edits."""

import json

import pytest
from finished import finish
from test_director import CUT_FIRST, LINES, Desk
from test_training import ALL, another

from roughcut import cli
from roughcut.evaluation.evaluate import evaluate_videos, table
from roughcut.plan.store import save_new_version
from roughcut.schemas.edit_plan import Planner, Sfx, Voiceover


@pytest.fixture
def desk(tmp_path, new_recording):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((LINES, 100), recorded=100)
    desk.ask("get_chunk_index")
    return desk


def add_plan(desk, name="local_model", model="small", **changes):
    """A copy of the draft by another planner."""
    save_new_version(desk.plan(1).model_copy(update={"planner": Planner(name=name, model=model), **changes}), desk.workspace / "plans")


def sound(at, file="boom.wav"):
    return Sfx(id="rec01_seg_0002", file=file, reason="joke", recording="rec01", at=at)


def script(at, text="hello there my friend"):
    return Voiceover(id="rec01_seg_0002", place="over", purpose="other", text=text, recording="rec01", at=at, seconds=0.0, room=5.0)


def result(desk, planner="local_model"):
    evaluation, _ = evaluate_videos([desk.video])
    return next(line for line in evaluation.videos if line.planner == planner)


def test_right_plan_and_silence_baseline(desk):
    """The edit leaves out the second sentence, 1.4 s of 4.2."""
    finish(desk, ALL[0], ALL[2])
    draft = desk.plan(1)
    add_plan(desk, keep=[draft.keep[0], draft.keep[2]])
    right, silence = result(desk), result(desk, "silence_baseline")
    assert (right.keep.f1, right.cut.f1, right.manual_edits, right.failure_rate) == (1, 1, 0, 0)
    assert (silence.keep.precision, silence.keep.recall, silence.keep.f1) == (pytest.approx(2.8 / 4.2, abs=1e-4), 1, 0.8)
    assert (silence.cut.precision, silence.cut.recall) == (1, pytest.approx(95.8 / 97.2, abs=1e-4))
    assert silence.manual_edits == 1


def test_plan_with_nothing_right(desk):
    finish(desk, ALL[0])
    add_plan(desk, keep=desk.plan(1).keep[1:])
    assert result(desk).keep.f1 == 0


@pytest.mark.parametrize(("planned", "used", "scores"), [
    pytest.param([], [], (None, None, None), id="nothing planned or used"),
    pytest.param([], [("boom.wav", 2.3)], (None, 0, 0), id="nothing planned"),
    pytest.param([sound(12.35)], [], (0, None, 0), id="nothing used"),
    pytest.param([sound(12.35)], [("boom.wav", 2.3)], (1, 1, 1), id="same moment"),
    pytest.param([sound(12.35)], [("boom.wav", 3.2)], (1, 1, 1), id="0.9 s later"),
    pytest.param([sound(12.35)], [("boom.wav", 3.4)], (0, 0, 0), id="1.1 s later"),
    pytest.param([sound(12.35)], [("boom.wav", 2.3), ("boom.wav", 2.8, 0.5)], (1, 1, 1), id="split in two"),
    pytest.param([sound(12.35)], [("other.wav", 2.3)], (0, 0, 0), id="another file"),
])
def test_sound_scores(desk, planned, used, scores):
    finish(desk, *ALL, sounds=used)
    add_plan(desk, sfx=planned)
    found = result(desk).sfx
    assert (found.precision, found.recall, found.f1) == scores


def test_split_sound_is_one_edit(desk):
    """The minutes saved count what the user would have done without a plan."""
    finish(desk, *ALL, sounds=[("boom.wav", 2.3)])
    add_plan(desk, sfx=[sound(12.35)])
    whole = result(desk).minutes_saved
    finish(desk, *ALL, sounds=[("boom.wav", 2.3), ("boom.wav", 2.8, 0.5)])
    assert result(desk).minutes_saved == whole


@pytest.mark.parametrize(("planned", "takes", "scores"), [
    pytest.param([], [], (None, None, None), id="nothing"),
    pytest.param([script(1)], [(4.9 + 0.15, "rec01", 80.0, "x")], (1, 1, 1), id="4.9 s later"),
    pytest.param([script(1)], [(5.1 + 0.15, "rec01", 80.0, "x")], (0, 0, 0), id="5.1 s later"),
    pytest.param([script(1), script(12)], [(0.2, "rec01", 1.05, "x")], (0.5, 1, 0.6667), id="one of two"),
    pytest.param([script(1)], [(0.2, "rec01", 1.05, "x"), (0.3, "rec01", 1.15, "y")], (1, 0.5, 0.6667), id="two takes for one"),
])
def test_voiceover_scores(desk, planned, takes, scores):
    finish(desk, *ALL, takes=takes)
    add_plan(desk, voiceovers=planned)
    found = result(desk).voiceovers
    assert (found.precision, found.recall, found.f1) == scores


def test_placeholder_is_no_rewritten_script(desk):
    """The local planner only marks the place, so there is no script the user could have rewritten."""
    finish(desk, *ALL, takes=[(2.0, "rec01", 12.05, "so this is what happened")])
    add_plan(desk, voiceovers=[script(12, "(write a script here)")])
    assert result(desk).scripts_rewritten is None


def test_newest_valid_plan_and_the_share_of_invalid_ones(desk):
    finish(desk, ALL[0], ALL[2])
    keep = desk.plan(1).keep
    add_plan(desk)
    add_plan(desk, keep=[keep[0], keep[2]])
    add_plan(desk, keep=[])
    add_plan(desk, sfx=[sound(12.35, "deleted.wav")])  # valid, the library can change later
    add_plan(desk, sfx=[sound(50)])
    found = result(desk)
    assert (found.plan, found.failure_rate) == ("edit_plan_v005.json", 0.4)


def test_plans_that_cannot_be_compared_are_named(desk):
    finish(desk, *ALL)
    add_plan(desk, recordings=[desk.new_recording(1, frames=5)])
    (desk.workspace / "plans" / "edit_plan_v003.json").write_text("{", encoding="utf-8")
    evaluation, problems = evaluate_videos([desk.video])
    assert [line.planner for line in evaluation.videos] == ["silence_baseline"]
    assert "my-video: edit_plan_v002.json was made for other recordings and is not compared" in problems
    assert any("edit_plan_v003.json" in problem for problem in problems)


def five_more(desk):
    """Six videos, so the two newest are held out: v5 and my-video."""
    videos = [another(desk, f"v{number}", number) for number in range(1, 6)]
    for video in videos:
        video.ask("get_chunk_index")
        finish(video, *ALL)
    finish(desk, *ALL)
    return videos


def test_only_held_out_videos_count(desk):
    videos = five_more(desk)
    for video in (*videos, desk):
        add_plan(video)
    evaluation, problems = evaluate_videos([video.video for video in (*videos, desk)])
    assert {line.video_id for line in evaluation.videos if line.is_held_out} == {"v5", "my-video"}
    assert [(line.planner, line.videos) for line in evaluation.summary] == [("silence_baseline", ["my-video", "v5"]), ("local_model", ["my-video", "v5"])]
    assert problems == []


def test_planner_that_failed_at_a_video_does_not_look_perfect(desk):
    """Every plan for v5 is invalid. The average must not leave that video out as if nothing happened."""
    videos = five_more(desk)
    add_plan(videos[-1], keep=[])
    add_plan(desk)
    evaluation, _ = evaluate_videos([video.video for video in (*videos, desk)])
    line = next(line for line in evaluation.summary if line.planner == "local_model")
    assert line.failure_rate == 0.5


def test_unfair_comparisons_are_named(desk):
    videos = five_more(desk)
    add_plan(desk)
    add_plan(videos[-1], model="big")
    problems = evaluate_videos([video.video for video in (*videos, desk)])[1]
    assert any("were not run on the same videos" in problem for problem in problems)
    assert any("local_model used more than one model" in problem and "small" in problem and "big" in problem for problem in problems)


def test_same_recordings_under_two_names(desk):
    """Otherwise the model trains on the footage it is tested with, and scores too well."""
    copy = another(desk, "copy")
    index = desk.video.load_index()
    index.model_copy(update={"video_id": "copy"}).save(copy.video.index_path)
    copy.ask("get_chunk_index")
    for video in (desk, copy):
        finish(video, *ALL)
    evaluation, problems = evaluate_videos([desk.video, copy.video])
    is_split = len({line.is_held_out for line in evaluation.videos}) > 1
    assert not is_split or any("copy" in problem for problem in problems)


def test_command_writes_the_table(desk, capsys):
    finish(desk, ALL[0], ALL[2])
    desk.patch(1, CUT_FIRST)
    assert cli.main(["evaluate", "--config", str(desk.config)]) == 0
    out = capsys.readouterr().out
    folder = desk.folder / "work" / "evaluation"
    written = (folder / "results.md").read_text(encoding="utf-8")
    assert written.strip() in out
    assert "| silence_baseline | - | 1 | 0.80 | 0.99 | - | - | - | 1.00 | 0.00 |" in written
    assert "| claude_director | opus | 1 |" in written
    assert json.loads((folder / "results.json").read_text(encoding="utf-8"))["schema_version"] == 1


@pytest.mark.parametrize(("others", "is_too_few"), [(9, True), (10, False)])
def test_few_videos_are_named_in_the_answer(desk, capsys, others, is_too_few):
    """Eleven finished videos are needed for three that are held out."""
    finish(desk, *ALL)
    for number in range(others):
        video = another(desk, f"v{number}", number)
        finish(video, *ALL)
        video.ask("get_chunk_index")
    capsys.readouterr()
    assert cli.main(["evaluate", "--config", str(desk.config)]) == 0
    assert ("too few to judge" in capsys.readouterr().out) == is_too_few


def test_command_says_why_nothing_can_be_compared(desk, capsys):
    finish(desk, *ALL)
    (desk.workspace / "final_cut.json").write_text("{", encoding="utf-8")
    assert cli.main(["evaluate", "--config", str(desk.config)]) == 1
    assert "final_cut.json" in capsys.readouterr().err


def test_empty_table():
    assert len(table([]).splitlines()) == 2
