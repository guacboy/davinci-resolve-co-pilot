"""The train command and the history of runs. The model, its tokenizer and the converter are small stand-ins."""

import json
import sqlite3
import sys
from contextlib import closing, nullcontext
from types import SimpleNamespace

import pytest
import yaml
from finished import finish
from test_director import LINES, Desk
from test_training import ALL, another

for package in ("torch", "transformers", "peft", "bitsandbytes", "accelerate", "mlflow"):
    pytest.importorskip(package)

import mlflow  # noqa: E402
import torch  # noqa: E402

from roughcut import cli, training  # noqa: E402
from roughcut.errors import TrainingError  # noqa: E402
from roughcut.schemas.training import TrainingExample  # noqa: E402
from roughcut.training import qlora  # noqa: E402

CONVERTER = """
import sys
from pathlib import Path
given = dict(zip(sys.argv[2::2], sys.argv[3::2]))
assert Path(sys.argv[1], "adapter.txt").is_file() and Path(given["--base"], "config.json").is_file()
Path(given["--outfile"]).write_text("converted")
"""
BROKEN_CONVERTER = CONVERTER + 'sys.exit("cannot map tensor")\n'


@pytest.fixture
def desk(tmp_path, new_recording):
    """A folder with spaces, a base model that is only a settings file, and one finished video."""
    folder = tmp_path / "my videos"
    folder.mkdir()
    desk = Desk(folder, new_recording)
    desk.ingest((LINES, 100), recorded=100)
    desk.add_sounds(boom=1)
    desk.ask("get_chunk_index")
    finish(desk, *ALL)
    (folder / "models" / "tiny base").mkdir(parents=True)
    (folder / "models" / "tiny base" / "config.json").write_text("{}", encoding="utf-8")
    (folder / "tools").mkdir()
    (folder / "tools" / "convert it.py").write_text(CONVERTER, encoding="utf-8")
    return desk


@pytest.fixture
def trained(monkeypatch):
    """Which examples the training got."""
    seen = SimpleNamespace(lessons=[], unseen=[])

    def fake(lessons, unseen, _base, folder, log):
        seen.lessons, seen.unseen = lessons, unseen
        folder.mkdir(parents=True)
        (folder / "adapter.txt").write_text("weights", encoding="utf-8")
        log({"loss": 0.5}, 1)
        return []

    monkeypatch.setattr(qlora, "train", fake)
    return seen


@pytest.fixture
def run(desk, capsys):
    def command(name="train", trainer={"model": "models/tiny base", "converter": "tools/convert it.py"}):
        settings = yaml.safe_load(desk.config.read_text(encoding="utf-8")) | {"trainer": trainer}
        desk.config.write_text(yaml.safe_dump(settings), encoding="utf-8")
        capsys.readouterr()
        code = cli.main([name, "--config", str(desk.config)])
        return code, "".join(capsys.readouterr())

    return command


def more_videos(desk, count):
    """Older finished videos. v1 is the oldest."""
    videos = [another(desk, f"v{number}", number) for number in range(1, count + 1)]
    for video in videos:
        video.ask("get_chunk_index")
        finish(video, *ALL)
    return videos


def judged(desk):
    """The videos that count in the table of the last evaluation."""
    results = json.loads((desk.folder / "work" / "evaluation" / "results.json").read_text(encoding="utf-8"))
    return {video for line in results["summary"] for video in line["videos"]}


def history(desk, experiment):
    mlflow.set_tracking_uri(f"sqlite:///{(desk.folder / 'work' / 'training' / 'mlflow.db').as_posix()}")
    return mlflow.search_runs(experiment_names=[experiment], output_format="list")


def test_adapter_is_made_from_the_older_videos(desk, trained, run):
    more_videos(desk, 2)
    code, out = run()
    assert code == 0, out
    assert ({item.video_id for item in trained.lessons}, {item.video_id for item in trained.unseen}) == ({"v1", "v2"}, {"my-video"})
    [adapter] = (desk.folder / "work" / "training" / "adapters").iterdir()
    assert adapter.name.startswith("tiny base ") and adapter.suffix == ".gguf" and adapter.read_text() == "converted"
    assert f"trained: {adapter}" in out
    [past] = history(desk, "training")
    assert (past.info.status, past.data.metrics["loss"], past.data.params["videos"], past.data.params["held_out_videos"]) == ("FINISHED", 0.5, "2", "1")


@pytest.mark.parametrize("others", ["none", "unfinished", "damaged"])
def test_one_usable_video_is_not_enough(desk, trained, run, others):
    if others != "none":
        other = another(desk, "other")
        if others == "damaged":
            finish(other, *ALL)
            (other.workspace / "final_cut.json").write_text("{", encoding="utf-8")
    code, out = run()
    assert (code, "at least two finished videos" in out, trained.lessons) == (1, True, [])


def test_no_finished_video(desk, trained, run):
    (desk.workspace / "final_cut.json").unlink()
    code, out = run()
    assert (code, "no video has a finished edit yet" in out, trained.lessons) == (1, True, [])


@pytest.mark.parametrize(("missing", "message"), [
    ("models/tiny base/config.json", "trainer.model has no config.json"), ("tools/convert it.py", "trainer.converter does not exist"),
])
def test_missing_files_are_named_before_training(desk, trained, run, missing, message):
    more_videos(desk, 1)
    (desk.folder / missing).unlink()
    code, out = run()
    assert (code, message in out, trained.lessons) == (1, True, [])


def test_missing_settings_and_package(desk, run, monkeypatch):
    monkeypatch.delitem(sys.modules, "roughcut.training.run", raising=False)
    monkeypatch.delitem(sys.modules, "roughcut.training.qlora")
    monkeypatch.delattr(training, "qlora")
    monkeypatch.setitem(sys.modules, "bitsandbytes", None)
    code, out = run()
    assert (code, "bitsandbytes is missing. README.md says how to install" in out) == (1, True)
    code, out = run(trainer=None)
    assert (code, "config.yaml has no trainer" in out) == (1, True)


def test_evaluation_never_scores_a_video_that_was_trained_on(desk, trained, run):
    """The oldest of six videos lost its transcript. Training skips it, the evaluation does not need it."""
    oldest, *_ = more_videos(desk, 5)
    next((oldest.workspace / "transcripts").iterdir()).write_text("{", encoding="utf-8")
    assert run()[0] == 0
    assert run("evaluate")[0] == 0
    assert judged(desk) & {item.video_id for item in trained.lessons} == set()


@pytest.mark.parametrize("change", ["removed", "damaged"])
def test_nothing_is_held_out_when_the_newest_video_is_gone(desk, trained, run, change):
    more_videos(desk, 2)
    assert run()[0] == 0
    if change == "removed":
        (desk.workspace / "final_cut.json").unlink()
    else:
        (desk.workspace / "final_cut.json").write_text("{", encoding="utf-8")
    code, out = run("evaluate")
    assert (code, judged(desk), "held out videos: 0" in out) == (0, set(), True), out
    assert "v2: a model was trained on it, so it is not counted in the table" in out and "v1: a model" not in out


def test_videos_of_all_runs_are_left_out(desk, run):
    """Six videos, so v5 and my-video are held out. A folder without the file is from a run that was stopped."""
    more_videos(desk, 5)
    for name, videos in {"first": ["v1", "gone"], "second": ["v2", "v5"], "stopped": None}.items():
        folder = desk.folder / "work" / "training" / "runs" / name
        folder.mkdir(parents=True)
        if videos:
            (folder / "trained_videos.json").write_text(json.dumps({"schema_version": 1, "videos": videos}), encoding="utf-8")
    code, out = run("evaluate")
    assert (code, judged(desk), out.count("a model was trained on it")) == (0, {"my-video"}, 1), out


@pytest.mark.parametrize("content", ["", "{", '{"schema_version": 1}', '{"schema_version": 2, "videos": []}'])
def test_damaged_list_of_trained_videos_stops_the_evaluation(desk, run, content):
    path = desk.folder / "work" / "training" / "runs" / "first" / "trained_videos.json"
    path.parent.mkdir(parents=True)
    path.write_text(content, encoding="utf-8")
    code, out = run("evaluate")
    assert (code, "trained_videos.json" in out, "| silence_baseline |" in out) == (1, True, False), out


def test_failed_conversion_still_counts_as_trained(desk, trained, run):
    more_videos(desk, 1)
    (desk.folder / "tools" / "convert it.py").write_text(BROKEN_CONVERTER, encoding="utf-8")
    assert run()[0] == 1
    [path] = (desk.folder / "work" / "training" / "runs").glob("*/trained_videos.json")
    assert json.loads(path.read_text(encoding="utf-8"))["videos"] == ["v1"]


def test_failed_conversion_keeps_the_trained_model(desk, trained, run):
    more_videos(desk, 1)
    (desk.folder / "tools" / "convert it.py").write_text(BROKEN_CONVERTER, encoding="utf-8")
    code, out = run()
    [result] = (desk.folder / "work" / "training" / "runs").iterdir()
    assert (code, str(result) in out, "cannot map tensor" in out, (result / "adapter.txt").is_file()) == (1, True, True, True)
    assert list((desk.folder / "work" / "training" / "adapters").iterdir()) == []
    assert [past.info.status for past in history(desk, "training")] == ["FAILED"]


def test_evaluation_without_mlflow(desk, run, monkeypatch):
    monkeypatch.delitem(sys.modules, "roughcut.training.tracking", raising=False)
    monkeypatch.setitem(sys.modules, "mlflow", None)
    code, out = run("evaluate")
    assert (code, "not added to the history, because mlflow is missing" in out, "| silence_baseline |" in out) == (0, True, True)


def test_evaluation_is_added_to_the_history(desk, run):
    assert run("evaluate")[0] == run("evaluate")[0] == 0
    past = history(desk, "evaluation")
    assert [(item.data.params["planner"], item.data.params["videos"], item.data.metrics["keep_f1"]) for item in past] == [("silence_baseline", "my-video", 1.0)] * 2
    assert "sfx_f1" not in past[0].data.metrics  # there was nothing to measure


REFUSE = "CREATE TRIGGER refuse BEFORE {} BEGIN SELECT RAISE(ABORT, 'refused'); END"


def change_history(desk, command):
    with closing(sqlite3.connect(desk.folder / "work" / "training" / "mlflow.db")) as connection:
        connection.execute(command)


@pytest.fixture
def broken_history(desk, run):
    """Damaged fails while it is opened. Refusing opens, and fails at the first new run, like one that another program is writing to."""
    def make(problem):
        database = desk.folder / "work" / "training" / "mlflow.db"
        if problem == "damaged":
            database.parent.mkdir(parents=True)
            database.write_bytes(b"this is no database" * 100)
        else:
            assert run("evaluate")[0] == 0  # makes a good one
            change_history(desk, REFUSE.format("INSERT ON runs"))

    return make


UNUSABLE = ["damaged", "refusing"]


@pytest.mark.parametrize("problem", UNUSABLE)
def test_unusable_history_does_not_stop_the_evaluation(desk, run, broken_history, problem):
    broken_history(problem)
    code, out = run("evaluate")
    assert (code, "| silence_baseline |" in out, "held out videos: 1" in out, "not added to the history" in out) == (0, True, True, True), out


@pytest.mark.parametrize("problem", UNUSABLE)
def test_unusable_history_stops_before_training(desk, trained, run, broken_history, problem):
    more_videos(desk, 1)
    broken_history(problem)
    code, out = run()
    assert (code, "mlflow.db" in out, trained.lessons) == (1, True, []), out


@pytest.mark.parametrize(("refused", "status", "metrics"), [
    ("INSERT ON metrics", "FINISHED", {}), ("UPDATE ON runs", "RUNNING", {"loss": 0.5}),
])
def test_history_refused_during_training_only_warns(desk, trained, run, refused, status, metrics):
    more_videos(desk, 1)
    assert run("evaluate")[0] == 0  # makes the history
    change_history(desk, REFUSE.format(refused))
    code, out = run()
    assert (code, "trained: " in out, out.count("warning: the history is incomplete")) == (0, True, 1), out
    change_history(desk, "DROP TRIGGER refuse")
    [past] = history(desk, "training")
    assert (past.info.status, past.data.metrics) == (status, metrics)
    assert run("evaluate")[0] == 0
    assert [item.info.status for item in history(desk, "evaluation")] == ["FINISHED"] * 2


def test_refused_parameters_do_not_block_the_next_run(desk, trained, run):
    more_videos(desk, 1)
    assert run("evaluate")[0] == 0
    change_history(desk, REFUSE.format("INSERT ON params"))
    code, out = run()
    assert (code, "mlflow.db" in out, trained.lessons) == (1, True, []), out
    change_history(desk, "DROP TRIGGER refuse")
    assert run()[0] == 0
    assert sorted(item.info.status for item in history(desk, "training")) == ["FAILED", "FINISHED"]


def test_training_error_wins_over_a_refused_history(desk, trained, run):
    more_videos(desk, 1)
    assert run("evaluate")[0] == 0
    change_history(desk, REFUSE.format("UPDATE ON runs"))
    (desk.folder / "tools" / "convert it.py").write_text(BROKEN_CONVERTER, encoding="utf-8")
    code, out = run()
    assert (code, "cannot map tensor" in out, "the history is incomplete" in out, "cannot be used" in out) == (1, True, True, False), out


class Tokenizer:
    """One token for each word."""

    def apply_chat_template(self, messages, **options):
        assert options == {"tokenize": False, "add_generation_prompt": True, "enable_thinking": False}
        return " ".join(message["content"] for message in messages)

    def __call__(self, text, add_special_tokens):
        assert not add_special_tokens
        return SimpleNamespace(input_ids=[len(word) for word in text.split()])

    def save_pretrained(self, folder):
        pass


def example(words: int) -> TrainingExample:
    """With one word of instructions and two in the answer."""
    return TrainingExample(
        video_id="v", recorded_ns=0, chapter="ch01", style_guide_version=None, system="s", question="w " * (words - 3), answer='{"cut": []}',
    )


@pytest.fixture
def without_card(monkeypatch):
    """Everything around the model, on any computer."""
    got = []
    monkeypatch.setattr(torch.cuda, "is_available", lambda: True)
    monkeypatch.setattr(qlora, "AutoTokenizer", SimpleNamespace(from_pretrained=lambda *_args, **_options: Tokenizer()))
    monkeypatch.setattr(qlora, "_graphics_memory", nullcontext)
    monkeypatch.setattr(qlora, "_load", lambda _base: "model")
    monkeypatch.setattr(qlora, "_train", lambda _model, lessons, checks, *_: got.append((len(lessons), len(checks))))
    return got


def test_long_examples_are_left_out(without_card, tmp_path):
    limit = qlora.LONGEST_EXAMPLE
    problems = qlora.train([example(limit), example(limit + 1), example(5)], [example(limit + 1)], tmp_path, tmp_path, print)
    assert without_card == [(2, 0)]
    assert len(problems) == 1 and problems[0].startswith("1 example")


def test_every_example_is_too_long(without_card, tmp_path):
    with pytest.raises(TrainingError, match="every example is longer than 6144 tokens"):
        qlora.train([example(qlora.LONGEST_EXAMPLE + 1)], [], tmp_path, tmp_path, print)
    assert without_card == []


def test_no_graphics_card(monkeypatch, tmp_path):
    monkeypatch.setattr(torch.cuda, "is_available", lambda: False)
    with pytest.raises(TrainingError, match="NVIDIA graphics card"):
        qlora.train([example(5)], [], tmp_path, tmp_path, print)


def test_full_graphics_memory_says_what_to_close(monkeypatch):
    limits = []
    monkeypatch.setattr(torch.cuda, "mem_get_info", lambda: (4 * 2**30, 16 * 2**30))
    monkeypatch.setattr(torch.cuda, "set_per_process_memory_fraction", limits.append)
    monkeypatch.setattr(torch.cuda, "reset_peak_memory_stats", lambda: None)
    monkeypatch.setattr(torch.cuda, "empty_cache", lambda: None)
    with pytest.raises(TrainingError, match=r"4\.0 of 16\.0 GB were free\. Close Resolve"), qlora._graphics_memory():
        raise torch.cuda.OutOfMemoryError("CUDA out of memory")
    assert limits == [0.25]


class Model(torch.nn.Module):
    def __init__(self):
        super().__init__()
        self.weight = torch.nn.Parameter(torch.ones(1))
        self.saved = []

    def save_pretrained(self, _folder):
        self.saved.append(self.weight.item())


@pytest.fixture
def lessons(monkeypatch, tmp_path):
    """Train a model with one weight. The function gets the weight and the number of the lesson, from 1."""
    monkeypatch.setattr(qlora.bitsandbytes.optim, "PagedAdamW8bit", torch.optim.AdamW)
    monkeypatch.setattr(torch.cuda, "max_memory_reserved", lambda: 0)

    def train(loss, count, checks=()):
        model, heard, logged = Model(), [], []

        def one(given, tokens):
            if tokens == "check":
                return given.weight.sum() * 0
            heard.append(tokens)
            return loss(given.weight.sum(), len(heard))

        monkeypatch.setattr(qlora, "_loss", one)
        try:
            qlora._train(model, list(range(count)), list(checks), tmp_path, lambda numbers, step: logged.append((step, *numbers)))
        except TrainingError as error:
            return model, heard, logged, str(error)
        return model, heard, logged, None

    return train


def test_every_round_uses_all_examples_and_is_saved(lessons):
    model, heard, logged, problem = lessons(lambda weight, _: (weight - 5) ** 2, 9, ["check"])
    assert problem is None
    assert [sorted(heard[start:start + 9]) for start in (0, 9, 18)] == [list(range(9))] * 3
    assert len(model.saved) == 3 and 1 < model.saved[0] < model.saved[1] < model.saved[2]
    assert [entry for entry in logged if "held_out_loss" in entry] == [(step, "held_out_loss") for step in (0, 2, 4, 6)]


def test_unstable_loss_stops_and_keeps_the_last_good_round(lessons):
    model, heard, _, problem = lessons(lambda weight, number: weight * (float("nan") if number == 10 else 1), 9)
    assert "unstable" in problem and len(heard) == 9 + 8  # the first round, then the group with the bad one
    assert len(model.saved) == 1 and torch.isfinite(torch.tensor(model.saved)).all()


def test_unstable_last_step_is_never_saved(lessons):
    """The loss is still a number here, only the change of the weights is not."""
    model, _, _, problem = lessons(lambda weight, number: (weight * 0).sqrt() if number == 6 else weight, 2)
    assert torch.isfinite(torch.tensor(model.saved)).all(), f"saved the weights {model.saved}"
    assert problem and "unstable" in problem


def test_only_the_answer_counts(monkeypatch):
    make = torch.tensor
    monkeypatch.setattr(torch, "tensor", lambda data, device=None: make(data))
    torch.manual_seed(1)
    logits = torch.randn(1, 6, 10)

    def model(input_ids, use_cache, logits_to_keep):
        assert input_ids.tolist() == [[4, 5, 6, 7, 8, 9]]
        return SimpleNamespace(logits=logits[:, -logits_to_keep:])

    chances = torch.log_softmax(logits[0], dim=1)
    expected = -(chances[3, 8] + chances[4, 9]) / 2  # position 3 predicts the token after it
    assert qlora._loss(model, qlora.Tokens([4, 5, 6, 7, 8, 9], 2)).item() == pytest.approx(expected.item())
