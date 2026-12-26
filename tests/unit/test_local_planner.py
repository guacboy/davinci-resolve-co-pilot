"""The planner that asks a model on this computer. The model is always a fake."""

import pytest
import yaml
from talk import say
from test_director import CUT_FIRST, LINES, Desk

from roughcut import cli
from roughcut.errors import LocalModelError
from roughcut.plan.validate import validate_plan
from roughcut.planners import local_planner
from roughcut.planners.task import (
    LONGEST_GUIDE, LONGEST_LIBRARY, LONGEST_PART, MOST_ROWS, answer_schema, fitting_sounds, instructions, video_parts,
)
from roughcut.schemas.sound_library import LibrarySound


class Model:
    """Gives the answers in the order of the questions. An exception is raised instead."""

    answers: list = []

    def __init__(self, *_):
        self.asked = Model.asked = []

    def __enter__(self):
        return self

    def __exit__(self, *_):
        pass

    def ask(self, system, question, schema, max_tokens):
        self.asked.append((system, question, schema))
        answer = Model.answers[len(self.asked) - 1] if len(self.asked) <= len(Model.answers) else {}
        if isinstance(answer, Exception):
            raise answer
        return {"cut": [], "sfx": [], "voiceovers": []} | answer


@pytest.fixture
def desk(tmp_path, new_recording, monkeypatch):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((LINES, 100))
    desk.add_sounds(boom=1)
    settings = yaml.safe_load(desk.config.read_text(encoding="utf-8"))
    settings["local_planner"] = {"server": "server.exe", "model": "small.gguf"}
    desk.config.write_text(yaml.safe_dump(settings), encoding="utf-8")
    monkeypatch.setattr(local_planner, "LocalModel", Model)
    monkeypatch.setattr(local_planner, "AT_ONCE", 1)  # so the answers belong to the right parts
    monkeypatch.setattr(Model, "answers", [])
    return desk


@pytest.fixture
def plan(desk, monkeypatch, capsys):
    """Run the command with these answers. Returns the exit code and the text."""
    def run(*answers):
        monkeypatch.setattr(Model, "answers", list(answers))
        code = cli.main(["plan", str(desk.project), "--config", str(desk.config), "--planner", "local_model"])
        return code, "".join(capsys.readouterr())

    return run


def parts_of(desk):
    video = desk.video
    index = video.load_index()
    return video_parts(index, video.draft(index), video.footage(index), None)


def test_answers_become_a_plan(desk, plan):
    """Row 2 is cut, so its sound and voiceover go with it. Whatever is repeated counts once."""
    boom = {"file": "boom.wav"}
    answer = {
        "cut": [2, 2], "voiceovers": [2, 3, 3],
        "sfx": [boom | {"row": 1, "seconds": 0.5}, boom | {"row": 1, "seconds": 0.5}, boom | {"row": 2, "seconds": 0}, boom | {"row": 3, "seconds": 30}],
    }
    assert plan(answer)[0] == 0
    made, draft = desk.plan(2), desk.plan(1)
    assert desk.kept(2) == [(0.85, 2.65), (79.85, 80.85)]
    assert [(sound.id, round(sound.at, 2)) for sound in made.sfx] == [("rec01_seg_0001", 1.35), ("rec01_seg_0003", 80.8)]
    assert [item.id for item in made.voiceovers] == ["rec01_seg_0003"]
    assert (made.planner.name, made.planner.model, made.draft, draft.planner.name) == ("local_model", "small", "edit_plan_v001.json", "silence_baseline")
    assert validate_plan(made, made.recordings, {"boom.wav"}) == []


def test_keeping_everything_is_the_draft(desk, plan):
    assert plan({})[0] == 0
    assert desk.kept(2) == desk.kept(1)


def test_everything_cut_is_reported(plan):
    code, out = plan({"cut": [1, 2, 3], "voiceovers": [1], "sfx": [{"row": 1, "seconds": 0, "file": "boom.wav"}]})
    assert code == 0
    assert "warning: keep: nothing is kept" in out


def test_invented_file_is_reported(plan):
    code, out = plan({"sfx": [{"row": 1, "seconds": 0, "file": "bom.wav"}]})
    assert code == 0
    assert "warning: rec01_seg_0001: sfx file not found: bom.wav, similar names: boom.wav" in out


@pytest.mark.parametrize("answer", [
    pytest.param(LocalModelError("the local model gave no usable answer"), id="broken or cut off"),
    pytest.param({"cut": None}, id="null"),
    pytest.param({"cut": ["1"]}, id="text instead of a number"),
    pytest.param({"cut": [99]}, id="no such row"),
    pytest.param({"cut": [0]}, id="row zero"),
    pytest.param({"sfx": [{"row": 1, "seconds": -1, "file": "boom.wav"}]}, id="negative seconds"),
])
def test_unusable_answer_leaves_the_plans_alone(desk, plan, answer):
    """The schema should prevent most of these. A server that ignores it must not end in a traceback or a wrong plan."""
    plan({"cut": [1]})
    before = desk.plan_names()
    code, out = plan(answer)
    assert (code, "error: " in out) == (1, True)
    assert desk.plan_names() == before


def test_missing_settings_leave_the_plans_alone(desk, plan):
    """Otherwise the plan of the director is no longer the newest one."""
    desk.ask("get_chunk_index")
    desk.patch(1, CUT_FIRST)
    before = desk.plan_names()
    desk.set_padding(150)  # writes the settings without a local planner
    code, out = plan({})
    assert (code, "config.yaml has no local_planner" in out) == (1, True)
    assert desk.plan_names() == before


def test_rows_say_what_the_draft_keeps(desk):
    """Dead air is no row, and a part without speech says so."""
    parts = parts_of(desk)
    assert [part.question.splitlines() for part in parts] == [["1 1.5 First we go left.", "2 1.1 Then it explodes.", "3 0.7 Game over."]]
    video = desk.video
    index = video.load_index()
    loud = index.recordings[0].model_copy(update={"game_events": [(12.0, 13.0), (40.0, 41.0)], "voice_peaks": [(80.0, 80.5)]})
    index = index.model_copy(update={"recordings": [loud]})
    rows = video_parts(index, video.draft(index), video.footage(index), None)[0].question.splitlines()
    assert [row.partition(" ")[2] for row in rows][0] == "1.5 First we go left."
    assert any(row.endswith("G (no speech)") for row in rows)
    assert [row[-len("G Then it explodes."):] for row in rows if "explodes" in row] == ["G Then it explodes."]
    assert [row[-len("V Game over."):] for row in rows if "over" in row] == ["V Game over."]


def test_long_chapters_come_in_pieces(desk):
    """Every sentence is asked about once, and the next piece begins with what was said before it."""
    desk.ingest(([word for number in range(130) for word in say(f"Number {number}.", 1 + 2 * number)], 300))
    parts = parts_of(desk)
    assert [len(part.blocks) for part in parts] == [MOST_ROWS, MOST_ROWS, 10]
    assert [block.id for part in parts for block in part.blocks] == [f"rec01_seg_{number:04d}" for number in range(1, 131)]
    assert parts[0].question.startswith("1 ")
    assert parts[1].question.splitlines()[0].startswith("said just before: ") and "Number 59." in parts[1].question.splitlines()[0]
    assert parts[1].question.splitlines()[1] == "1 0.7 Number 60."


def test_answers_belong_to_their_own_piece(desk, plan):
    desk.ingest(([word for number in range(130) for word in say(f"Number {number}.", 1 + 2 * number)], 300))
    assert plan({"cut": [1]}, {"cut": [2]}, {"cut": [10]})[0] == 0
    assert [edit.id for edit in desk.plan(2).edits] == ["rec01_seg_0001", "rec01_seg_0062", "rec01_seg_0130"]


def test_pieces_are_limited_by_their_text(desk):
    long = "x" * 1000
    desk.ingest(([word for number in range(20) for word in say(f"{long}.", 1 + 2 * number)], 60))
    assert all(sum(len(block.text) for block in part.blocks) <= LONGEST_PART for part in parts_of(desk))


def sounds(count: int, name: str = "x" * 50) -> list[LibrarySound]:
    return [LibrarySound(name=f"{number:04d} {name}.wav", duration=1.0, file_size=1, modified_ns=1) for number in range(count)]


def test_what_the_model_is_told_has_a_limit():
    library = fitting_sounds(sounds(500))
    assert library == sounds(500)[:len(library)] and 100 < len(library) < 500
    guide = "\n".join(f"rule {number}" for number in range(2000))
    text = instructions(guide, library)
    assert LONGEST_LIBRARY < len(text) < LONGEST_LIBRARY + LONGEST_GUIDE + 2000
    rules = [line for line in text.splitlines() if line.startswith("rule ")]
    assert rules == [f"rule {number}" for number in range(len(rules))]  # no rule is cut in half
    assert "x" * LONGEST_GUIDE in instructions("x" * 50000, []) and len(instructions("x" * 50000, [])) < LONGEST_GUIDE + 2000


def test_schema_only_allows_what_exists(desk):
    part = parts_of(desk)[0]
    schema = answer_schema(part, sounds(2, "a"))["properties"]
    assert schema["cut"]["items"] == schema["voiceovers"]["items"] == schema["sfx"]["items"]["properties"]["row"] == {"enum": [1, 2, 3]}
    assert schema["sfx"]["items"]["properties"]["file"] == {"enum": ["0000 a.wav", "0001 a.wav"]}
    assert "sfx" not in answer_schema(part, [])["properties"]


def test_director_continues_the_plan(desk, plan):
    """The plan only marks places for a voiceover. Their placeholder text must not make the next version invalid."""
    desk.ingest(([*say("First we go left now.", 1), *say("Wow.", 3), *say("And then we go right.", 3.5), *say("Game over.", 80)], 100))
    plan({"cut": [1], "voiceovers": [2], "sfx": [{"row": 4, "seconds": 0.2, "file": "boom.wav"}]})
    assert validate_plan(desk.plan(2), desk.plan(2).recordings, {"boom.wav"}) == []
    answer = desk.patch(2, {"id": "rec01_seg_0004", "action": "cut", "reason": "off_topic"}, remove_sfx=["rec01_seg_0004"])
    made = desk.plan(3)
    assert (made.planner.name, made.planner.model, made.draft, made.parent) == ("claude_director", "opus", "edit_plan_v001.json", "edit_plan_v002.json")
    assert [edit.id for edit in made.edits] == ["rec01_seg_0001", "rec01_seg_0004"]
    assert "fix only these" not in answer
