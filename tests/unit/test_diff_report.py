"""compare: how the finished edit differs from its plan."""

from fractions import Fraction

import pytest

from roughcut.diff.report import MAX_CHANGES, MAX_TEXT, compare
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex, Segment
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.final_cut import Clip, FinalCut, Range


@pytest.fixture
def report(new_recording):
    """Compare ranges given as (recording number, start frame, end frame). Recordings have 60 fps by default."""
    def make(planned, kept, segments=(), shown=None, clips=(), repeated=(), rates=("60", "60")):
        recordings = [new_recording(number, frames=60000, rate=rate) for number, rate in enumerate(rates, 1)]

        def ranges(entries):
            return [
                Range(recording=f"rec{number:02d}", start=float(start / Fraction(rates[number - 1])), end=float(end / Fraction(rates[number - 1])))
                for number, start, end in entries
            ]

        plan = EditPlan(
            video_id="v", planner={"name": "test", "model": "m"}, recordings=recordings,
            keep=[entry.model_dump() | {"reason": "test"} for entry in ranges(planned)],
        )
        final = FinalCut(
            video_id="v", timeline="t", recordings=recordings, kept=ranges(kept), shown=ranges(shown or kept),
            repeated=ranges(repeated), mic_only=[], clips=list(clips),
        )
        spoken = [Segment(id=f"rec01_seg_{number:04d}", start=start, end=end, text=text) for number, (start, end, text) in enumerate(segments, 1)]
        index = ChunkIndex(video_id="v", recordings=[
            RecordingIndex(recording=item, mic_silences=[], voice_peaks=[], game_events=[], segments=spoken if item.id == "rec01" else [])
            for item in recordings
        ])
        return compare(plan, "edit_plan_v001.json", final, index)

    return make


def changed(entries) -> list[tuple]:
    return [(entry.recording, round(entry.start * 60), round(entry.end * 60)) for entry in entries]


def test_untouched_edit(report):
    """Times such as 1/3 s are rounded in the plan, which must not show up as a change."""
    same = [(1, 0, 20), (1, 41, 1000), (2, 7, 333)]
    found = report(same, same)
    assert (found.removed, found.restored, found.reordered, found.added) == ([], [], False, {})
    assert (found.precision, found.recall, found.f1) == (1, 1, 1)
    assert found.planned_seconds == found.kept_seconds == round((20 + 959 + 326) / 60, 3)
    assert (found.planner, found.planner_model) == ("test", "m")


def test_removed_and_restored(report):
    found = report([(1, 0, 600), (2, 0, 600)], [(1, 0, 300), (1, 301, 720), (2, 0, 600)])
    assert changed(found.removed) == [("rec01", 300, 301)]
    assert changed(found.restored) == [("rec01", 600, 720)]
    assert found.precision == round(1199 / 1200, 4)
    assert found.recall == round(1199 / 1319, 4)
    assert found.f1 == round(2 * 1199 / 2519, 4)


@pytest.mark.parametrize(("rate", "kept", "removed", "restored"), [
    ("60000/1001", [(2, 0, 599)], 0, 0),
    ("60000/1001", [(2, 0, 601)], 0, 0),
    ("60000/1001", [(2, 0, 598)], 1, 0),
    ("60000/1001", [(2, 0, 602)], 0, 1),
    ("60000/1001", [(2, 1, 600)], 1, 0),
    ("60000/1001", [(2, 0, 300), (2, 301, 600)], 1, 0),
    ("60", [(2, 0, 599)], 1, 0),
    ("30", [(2, 0, 599)], 1, 0),
], ids=["one lost", "one gained", "two lost", "two gained", "first frame", "in the middle", "60 fps", "30 fps fits into 60"])
def test_only_a_rounded_end_is_ignored(report, rate, kept, removed, restored):
    first = (1, 0, 600)
    found = report([first, (2, 0, 600)], [first, *kept], rates=("60", rate))
    assert (found.removed_count, found.restored_count) == (removed, restored)
    if not removed + restored:
        assert (found.precision, found.recall, found.f1) == (1, 1, 1)


def test_nothing_in_common(report):
    found = report([(1, 0, 60)], [(2, 0, 60)])
    assert (found.precision, found.recall, found.f1) == (0, 0, 0)
    assert (found.removed_count, found.restored_count) == (1, 1)


@pytest.mark.parametrize(("shown", "reordered"), [
    ([(1, 0, 60), (1, 120, 180), (2, 0, 60)], False),
    ([(2, 0, 60), (1, 0, 60), (1, 120, 180)], True),
    ([(1, 120, 180), (1, 0, 60), (2, 0, 60)], True),
])
def test_order(report, shown, reordered):
    kept = [(1, 0, 60), (1, 120, 180), (2, 0, 60)]
    assert report(kept, kept, shown=shown).reordered is reordered


def test_report_has_a_fixed_size(report):
    """Hundreds of changes and endless sentences. The longest changes stay, in recording order."""
    lengths = [10 + (7 * number) % 30 for number in range(100)]
    cuts = [(1, 100 * number, 100 * number + length) for number, length in enumerate(lengths)]
    kept = [(1, end, start) for (_, _, end), (_, start, _) in zip(cuts, [*cuts[1:], (1, 10000, 0)])]
    found = report([(1, 0, 10000)], kept, segments=[(0, 200, "word " * 5000)])
    assert (found.removed_count, len(found.removed)) == (100, MAX_CHANGES)
    assert [entry.start for entry in found.removed] == sorted(entry.start for entry in found.removed)
    listed = sorted(end - start for _, start, end in changed(found.removed))
    assert listed == sorted(lengths)[-MAX_CHANGES:]
    assert {len(entry.text) for entry in found.removed} == {MAX_TEXT}
    assert all(entry.text.endswith("...") for entry in found.removed)
    assert len(found.model_dump_json()) < 8000


@pytest.mark.parametrize(("length", "shortened"), [(MAX_TEXT, False), (MAX_TEXT + 1, True)])
def test_text_at_the_limit(report, length, shortened):
    text = report([(1, 0, 600)], [(1, 60, 600)], segments=[(0, 1, "x" * length)]).removed[0].text
    assert (len(text), text.endswith("...")) == (MAX_TEXT, shortened)


def test_words_belong_to_the_change(report):
    segments = [(0, 2, "before"), (2, 4, "first"), (4, 6, "second"), (6, 8, "after")]
    found = report([(1, 0, 600)], [(1, 0, 120), (1, 360, 600)], segments=segments)
    assert [entry.text for entry in found.removed] == ["first second"]


def test_added_clips_count_once(report):
    def clip(kind, name, start, media="video"):
        return Clip(kind=kind, media=media, track=1, name=name, start=start, end=start + 1)

    clips = [
        clip("recording", "clip 1.mkv", 0), clip("unreadable", "Fusion Clip 1", 0),
        clip("green_screen", "boom.mp4", 1), clip("green_screen", "boom.mp4", 1, "audio"),
        clip("green_screen", "boom.mp4", 5), clip("sfx", "pop.wav", 1, "audio"),
    ]
    assert report([(1, 0, 60)], [(1, 0, 60)], clips=clips).added == {"green_screen": 2, "sfx": 1}
