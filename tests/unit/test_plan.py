"""Plan schema, validator, frame spans and stored versions."""

import json

import pytest

from roughcut.errors import PlanError
from roughcut.plan.spans import plan_spans
from roughcut.plan.store import latest_version, save_new_version
from roughcut.plan.validate import validate_plan
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex
from roughcut.schemas.edit_plan import EditPlan


def plan_values(*keep: tuple[str, float, float]) -> dict:
    return {
        "schema_version": 1, "video_id": "v", "planner": {"name": "test"},
        "keep": [{"recording": name, "start": start, "end": end, "reason": "test"} for name, start, end in keep],
    }


def new_plan(*keep: tuple[str, float, float]) -> EditPlan:
    return EditPlan.model_validate(plan_values(*keep))


FRAME = 1 / 60


@pytest.mark.parametrize("keep", [
    pytest.param([("rec01", 0, 10)], id="whole recording"),
    pytest.param([("rec01", 0, 5), ("rec01", 5, 10)], id="touching ranges"),
    pytest.param([("rec01", 0, 1), ("rec02", 0, 1)], id="next recording starts over"),
    pytest.param([("rec02", 4, 5)], id="first recording unused"),
    pytest.param([("rec01", 9.99, 10.001)], id="rounds to the last frame"),
    pytest.param([("rec01", 3, 3 + FRAME)], id="exactly one frame"),
])
def test_valid_plans(new_recording, keep):
    assert validate_plan(new_plan(*keep), [new_recording(1), new_recording(2)]) == []


@pytest.mark.parametrize(("keep", "problems"), [
    pytest.param([], ["keep: nothing is kept"], id="empty plan"),
    pytest.param([("rec09", 0, 1)], ["keep[0]: unknown recording rec09"], id="unknown recording"),
    pytest.param([("rec01", 2, 2)], ["keep[0]: is shorter than one frame"], id="zero length"),
    pytest.param([("rec01", 2, 2.004)], ["keep[0]: is shorter than one frame"], id="under one frame"),
    pytest.param([("rec01", 5, 2)], ["keep[0]: is shorter than one frame"], id="reversed"),
    pytest.param([("rec01", -0.001, 2)], ["keep[0]: starts before the recording"], id="negative start"),
    pytest.param([("rec01", 0, 10 + FRAME)], ["keep[0]: ends at 10.0167 s"], id="one frame past the end"),
    pytest.param([("rec01", 20, 30)], ["keep[0]: ends at 30 s"], id="entirely past the end"),
    pytest.param([("rec01", 0, 1e300)], ["keep[0]: ends at 1e+300 s"], id="absurd end"),
    pytest.param([("rec01", 0, 5), ("rec01", 5 - FRAME, 8)], ["keep[1]: overlaps"], id="one frame of overlap"),
    pytest.param([("rec01", 5, 6), ("rec01", 1, 2)], ["keep[1]: overlaps or comes before"], id="backwards"),
    pytest.param([("rec02", 0, 1), ("rec01", 0, 1)], ["keep[1]: rec01 comes after a later recording"], id="recordings swapped"),
    pytest.param(
        [("rec09", 0, 1), ("rec01", 0, 5), ("rec01", 4, 4), ("rec01", 6, 99), ("rec01", 4, 6)],
        ["keep[0]: unknown", "keep[2]: is shorter", "keep[3]: ends at 99 s", "keep[4]: overlaps"],
        id="several problems, compared with the last good entry",
    ),
])
def test_invalid_plans(new_recording, keep, problems):
    found = validate_plan(new_plan(*keep), [new_recording(1), new_recording(2)])
    assert len(found) == len(problems)
    for problem, expected in zip(found, problems):
        assert problem.startswith(expected)


def test_spans_use_the_rate_of_each_recording(new_recording):
    recordings = [new_recording(1), new_recording(2, rate="30"), new_recording(3, frames=700000, rate="60000/1001")]
    spans = plan_spans(new_plan(("rec01", 1, 2), ("rec02", 1, 2), ("rec03", 10800, 10801)), recordings)
    assert [(span.recording.id, span.start_frame, span.end_frame) for span in spans] == [
        ("rec01", 60, 120), ("rec02", 30, 60), ("rec03", 647353, 647413),
    ]


BASE = json.dumps(plan_values(("rec01", 0, 1)))


@pytest.mark.parametrize(("old", "new"), [
    pytest.param('"end": 1', '"end": NaN', id="NaN"),
    pytest.param('"end": 1', '"end": Infinity', id="infinity"),
    pytest.param('"end": 1', '"end": 1e999', id="overflows to infinity"),
    pytest.param(', "end": 1', "", id="missing end"),
    pytest.param('"end": 1', '"end": 1, "speed": 2', id="unknown field"),
    pytest.param('"end": 1', '"end": "1"', id="text instead of a number"),
    pytest.param('"end": 1', '"end": true', id="true instead of a number"),
    pytest.param('"reason": "test"', '"reason": "Too Long Or Spaced"', id="free text reason"),
    pytest.param('"schema_version": 1', '"schema_version": 0', id="older schema"),
    pytest.param('"schema_version": 1', '"schema_version": 2', id="newer schema"),
    pytest.param('"schema_version": 1, ', "", id="missing schema version"),
    pytest.param("}]}", "", id="output cut off"),
])
def test_schema_refuses_bad_plans(tmp_path, old, new):
    assert old in BASE
    path = tmp_path / "plan.json"
    path.write_text(BASE.replace(old, new), encoding="utf-8")
    with pytest.raises(PlanError, match="plan.json"):
        EditPlan.load(path)


def test_files_survive_a_round_trip(tmp_path, new_recording):
    item = RecordingIndex(
        recording=new_recording(rate="60000/1001", path="D:/Raw/caf\u00e9.mkv"),
        mic_silences=[(0, 1.5)], voice_peaks=[], game_events=[(2, 3)], segments=[],
    )
    for record in (new_plan(("rec01", 0.1, 1 / 3)), ChunkIndex(video_id="v", recordings=[item])):
        record.save(tmp_path / "new folder" / "record.json")
        assert type(record).load(tmp_path / "new folder" / "record.json") == record
    assert [path.name for path in (tmp_path / "new folder").iterdir()] == ["record.json"]


@pytest.mark.parametrize(("existing", "latest", "following"), [
    ([], None, "edit_plan_v001.json"),
    (["edit_plan_v001.json", "edit_plan_v007.json"], "edit_plan_v007.json", "edit_plan_v008.json"),
    (["edit_plan_v998.json", "edit_plan_v999.json"], "edit_plan_v999.json", "edit_plan_v1000.json"),
    (["edit_plan_v999.json", "edit_plan_v1000.json"], "edit_plan_v1000.json", "edit_plan_v1001.json"),
    (["edit_plan_v002.json", "edit_plan_v009.json.partial", "edit_plan_v5.json", "edit_plan_vfinal.json", "notes.txt"],
     "edit_plan_v002.json", "edit_plan_v003.json"),
])
def test_versions(tmp_path, existing, latest, following):
    for name in existing:
        (tmp_path / name).write_text("old", encoding="utf-8")
    if latest:
        assert latest_version(tmp_path).name == latest
    else:
        with pytest.raises(PlanError, match="run the plan command first"):
            latest_version(tmp_path)
    assert save_new_version(new_plan(("rec01", 0, 1)), tmp_path) == tmp_path / following
    assert all((tmp_path / name).read_text(encoding="utf-8") == "old" for name in existing)
