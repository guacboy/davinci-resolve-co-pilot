"""Where chapters start, scene changes, and marker frames on the timeline."""

import pytest
from talk import say

from roughcut.ingest.chapters import make_chapters
from roughcut.ingest.scenes import find_scene_changes
from roughcut.media.probe import probe_recording
from roughcut.plan.blocks import make_blocks
from roughcut.plan.spans import marker_frames, plan_spans
from roughcut.plan.validate import validate_plan
from roughcut.schemas.chunk_index import RecordingIndex
from roughcut.schemas.edit_plan import EditPlan


@pytest.mark.parametrize(("pauses", "scene_changes", "starts"), [
    ({200: 8, 300: 5}, [], [0, 200]),
    ({200: 8, 300: 5}, [301.0], [0, 300]),
], ids=["longest pause", "scene change"])
def test_chapters_start_at_the_best_pause(new_recording, pauses, scene_changes, starts):
    """Talking without a stop, except for two pauses. A chapter starts near the first word after one."""
    words = [word for word in say("word " * 1500, 0) if not any(start - length <= word.start < start for start, length in pauses.items())]
    item = RecordingIndex(
        recording=new_recording(frames=500 * 60), mic_silences=[], voice_peaks=[], game_events=[], segments=[], scene_changes=scene_changes,
    )
    chapters = make_chapters([item], {"rec01": make_blocks("rec01", 500.0, [word for word in words if word.end < 500], 0.15)})
    assert [chapter.start for chapter in chapters] == pytest.approx(starts, abs=9)


def test_scene_changes_of_a_recording(make_obs_file, tmp_path):
    """A full picture every second, as in a stream. The picture turns white after 30 s."""
    path = make_obs_file(tmp_path / "a.mkv", seconds=60, rate="10", video_filter="negate=enable='gte(t,30)',eq=brightness=0.4:enable='gte(t,30)'", output=("-g", "10"))
    assert find_scene_changes(probe_recording(path, "rec01")) == pytest.approx([30], abs=4)


def test_marker_frames_follow_the_cuts(new_recording):
    """Two markers in one place take neighboring frames. The third sits in the second recording."""
    recordings = [new_recording(1), new_recording(2)]
    marker = {"id": "rec01_seg_0001", "kind": "meme", "note": "x", "recording": "rec01", "at": 3.5}
    plan = EditPlan(
        video_id="v", planner={"name": "test"}, recordings=recordings,
        keep=[{"recording": name, "start": start, "end": start + 1.0, "reason": "x"} for name, start in (("rec01", 0.0), ("rec01", 3.0), ("rec02", 5.0))],
        markers=[marker, marker | {"kind": "zoom"}, marker | {"id": "rec02_seg_0001", "recording": "rec02", "at": 5.0}],
    )
    assert validate_plan(plan, recordings) == []
    assert marker_frames(plan.markers, plan_spans(plan, recordings)) == [90, 91, 120]
    at_the_end = plan.model_copy(update={"markers": [item.model_copy(update={"recording": "rec02", "at": 5.99}) for item in plan.markers]})
    assert marker_frames(at_the_end.markers, plan_spans(plan, recordings)) == [179, 178, 177]  # Resolve hides markers past the end
    cut = plan.model_copy(update={"keep": plan.keep[:1]})
    assert validate_plan(cut, recordings) == [
        "rec01_seg_0001: has a meme marker, but is cut", "rec01_seg_0001: has a zoom marker, but is cut", "rec02_seg_0001: has a meme marker, but is cut",
    ]
