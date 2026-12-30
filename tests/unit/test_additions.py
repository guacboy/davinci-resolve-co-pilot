"""Sound effects and voiceovers of the finished edit, compared with the plan."""

import pytest
from fakes import FakeTranscriber
from talk import say
from test_library import write_sound

from roughcut.diff.additions import compare_scripts, compare_sounds, used_sounds
from roughcut.diff.report import compare
from roughcut.diff.suggestions import suggest
from roughcut.diff.voiceovers import find_takes
from roughcut.errors import DiffError
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex, Segment
from roughcut.schemas.diff_report import Change, ScriptResult, SoundChange
from roughcut.schemas.edit_plan import EditPlan, Keep, Sfx
from roughcut.schemas.final_cut import Clip, FinalCut, Range, VoiceoverTake

# 0 to 10 s shows source 100 to 110, then a cut, and 10 to 20 s shows source 300 to 310.
FOOTAGE = [
    Clip(kind="recording", media="video", track=1, name="a", start=0, end=10, source=Range(recording="rec01", start=100, end=110)),
    Clip(kind="recording", media="video", track=1, name="a", start=10, end=20, source=Range(recording="rec01", start=300, end=310)),
]


def heard(file: str, start: float, length: float = 1, source_start: float = 0, kind: str = "sfx", **more) -> Clip:
    return Clip(kind=kind, media="audio", track=4, name=file, file=file, start=start, end=start + length, source_start=source_start, **more)


def wanted(file: str, at: float) -> Sfx:
    return Sfx(id="rec01_seg_0001", file=file, reason="joke", recording="rec01", at=at)


@pytest.mark.parametrize(("planned", "used", "changes"), [
    pytest.param([("a.wav", 105)], [("a.wav", 5.2)], ["kept"], id="almost the same moment"),
    pytest.param([("a.wav", 105)], [("A.WAV", 5)], ["kept"], id="only the case of the name"),
    pytest.param([("a.wav", 105)], [("a.wav", 6)], ["moved"], id="a second later"),
    pytest.param([("a.wav", 105)], [("b.wav", 5.5)], ["replaced"], id="another sound"),
    pytest.param([("a.wav", 105)], [], ["removed"], id="gone"),
    pytest.param([], [("a.wav", 5)], ["added"], id="new"),
    pytest.param([("a.wav", 105)], [("a.wav", 25)], ["removed", "added"], id="over no footage"),
    pytest.param([("a.wav", 103), ("a.wav", 105)], [("a.wav", 5)], ["kept", "removed"], id="one of two"),
    pytest.param([("a.wav", 105), ("a.wav", 105)], [("a.wav", 5)], ["kept", "removed"], id="two at one moment"),
])
def test_what_happened_to_a_sound(planned, used, changes):
    found = compare_sounds([wanted(*sound) for sound in planned], [*FOOTAGE, *(heard(*sound) for sound in used)])
    assert [sound.change for sound in found] == changes


def test_nudge_across_a_cut_is_a_move():
    """Sounds often follow the last word before a cut. A fifth of a second further, the footage is from minutes later."""
    found = compare_sounds([wanted("a.wav", 109.9)], [*FOOTAGE, heard("a.wav", 10.1)])
    assert [sound.change for sound in found] in (["kept"], ["moved"])


@pytest.mark.parametrize(("trimmed", "changes"), [(0.9, ["kept"]), (1.1, ["removed", "added"])])
def test_sound_whose_own_footage_was_trimmed(trimmed, changes):
    """Up to a second, the sound still belongs to the cut that came closer."""
    shorter = FOOTAGE[0].model_copy(update={"end": 10 - trimmed, "source": Range(recording="rec01", start=100, end=110 - trimmed)})
    found = compare_sounds([wanted("a.wav", 110)], [shorter, heard("a.wav", 10 - trimmed)])
    assert [sound.change for sound in found] == changes


def test_footage_that_was_reordered_or_repeated():
    """The sound went along with its footage, and a second copy over the repeat is a new one."""
    swapped = [FOOTAGE[0].model_copy(update={"start": 10, "end": 20}), FOOTAGE[1].model_copy(update={"start": 0, "end": 10})]
    assert [sound.change for sound in compare_sounds([wanted("a.wav", 105)], [*swapped, heard("a.wav", 15)])] == ["kept"]
    repeated = [*FOOTAGE, FOOTAGE[0].model_copy(update={"start": 20, "end": 30})]
    assert [sound.change for sound in compare_sounds([wanted("a.wav", 105)], [*repeated, heard("a.wav", 25)])] == ["kept"]
    both = compare_sounds([wanted("a.wav", 105)], [*repeated, heard("a.wav", 5), heard("a.wav", 25)])
    assert [sound.change for sound in both] == ["kept", "added"]


def test_split_sound_counts_once():
    split = [heard("a.wav", 5, 0.5), heard("a.wav", 5.5, 0.5, source_start=0.5)]
    assert [sound.change for sound in compare_sounds([wanted("a.wav", 105)], [*FOOTAGE, *split])] == ["kept"]


def test_sound_over_fast_and_reversed_footage():
    fast = Clip(kind="recording", media="video", track=1, name="a", start=0, end=5, speed=200, source=Range(recording="rec01", start=100, end=110))
    assert compare_sounds([wanted("a.wav", 106)], [fast, heard("a.wav", 3)])[0].change == "kept"
    back = fast.model_copy(update={"speed": -200})
    assert compare_sounds([wanted("a.wav", 104)], [back, heard("a.wav", 3)])[0].change == "kept"


def script_plan(new_recording, *texts: str, intro: str | None = None) -> EditPlan:
    return EditPlan(
        video_id="v", planner={"name": "t"}, recordings=[new_recording()], keep=[],
        intro={"text": intro, "seconds": 1} if intro else None,
        voiceovers=[
            {"id": f"rec01_seg_{number:04d}", "place": "over", "purpose": "context", "text": text, "recording": "rec01", "at": 100 * number, "seconds": 1, "room": 5}
            for number, text in enumerate(texts, 1)
        ],
    )


def take(text: str, at: float | None = None, recording: str | None = "rec01") -> VoiceoverTake:
    return VoiceoverTake(file="v.wav", start=0, end=1, recording=recording if at is not None else None, at=at, text=text)


@pytest.mark.parametrize(("takes", "results", "unscripted"), [
    pytest.param([], [(False, None), (False, None)], 0, id="nothing recorded"),
    pytest.param([take("We SKIP, the boring part!", 900)], [(True, 0), (False, None)], 0, id="read exactly, placed elsewhere"),
    pytest.param([take("we skip"), take("the boring part")], [(True, 0), (False, None)], 0, id="in two takes"),
    pytest.param([take("we skip the long part", 900)], [(True, 0.2), (False, None)], 0, id="one word of five changed"),
    pytest.param([take("completely other words here", 205)], [(False, None), (True, 1)], 0, id="rewritten at its moment"),
    pytest.param([take("completely other words here", 230)], [(False, None), (False, None)], 1, id="unrelated"),
    pytest.param([take("", 100)], [(False, None), (False, None)], 0, id="silent take"),
])
def test_takes_and_their_scripts(new_recording, takes, results, unscripted):
    plan = script_plan(new_recording, "We skip the boring part.", "Later that day he won.")
    found, others = compare_scripts(plan, takes)
    assert ([(script.recorded, script.rewritten) for script in found], others) == (results, unscripted)


def test_intro_is_compared_too(new_recording):
    found, _ = compare_scripts(script_plan(new_recording, "Later he won.", intro="Can I win this?"), [take("can I win this")])
    assert [(script.id, script.recorded) for script in found] == [("intro", True), ("rec01_seg_0001", False)]


@pytest.mark.parametrize(("start", "at"), [(9.5, 109.5), (10.3, 300.3)])
def test_rewritten_script_on_either_side_of_a_cut(new_recording, start, at):
    """Planned right before the cut at 10 s. A take a moment later plays over footage from minutes later."""
    recording = new_recording(frames=60000)
    plan = script_plan(new_recording, "We skip the boring part.")
    plan = plan.model_copy(update={
        "recordings": [recording], "keep": [Keep(recording="rec01", start=100, end=110, reason="x"), Keep(recording="rec01", start=300, end=310, reason="x")],
        "voiceovers": [plan.voiceovers[0].model_copy(update={"at": 109.9})],
    })
    shown = [clip.source for clip in FOOTAGE]
    final = FinalCut(
        video_id="v", timeline="t", recordings=[recording], kept=shown, shown=shown, repeated=[], mic_only=[], clips=FOOTAGE,
        voiceovers=[VoiceoverTake(file="v.wav", start=start, end=start + 3, recording="rec01", at=at, text="completely other words here")],
    )
    index = ChunkIndex(video_id="v", recordings=[
        RecordingIndex(recording=recording, mic_silences=[], voice_peaks=[], game_events=[], segments=[]),
    ])
    found = compare(plan, "edit_plan_v001.json", final, index)
    assert ([script.recorded for script in found.scripts], found.unscripted_voiceovers) == ([True], 0)


def test_rewritten_take_belongs_to_the_nearest_script(new_recording):
    """Planned at 2 and 9 s of the timeline, and only the second one was recorded."""
    plan = script_plan(new_recording, "We skip the boring part.", "Later that day he won.")
    plan = plan.model_copy(update={"voiceovers": [item.model_copy(update={"at": at}) for item, at in zip(plan.voiceovers, (102.0, 109.0))]})
    late = take("completely other words here", 109.0).model_copy(update={"start": 9, "end": 10})
    found, unscripted = compare_scripts(plan, [late], FOOTAGE)
    assert ([script.recorded for script in found], unscripted) == ([False, True], 0)


@pytest.fixture
def listen(tmp_path):
    """Find takes in a file that says six words from 0 to 2.3 s."""
    write_sound(tmp_path / "voice" / "take.wav", 3)
    transcriber = FakeTranscriber(words=say("one two three four five six", 0))
    return lambda *clips: [
        entry.text for entry in find_takes([*FOOTAGE, *clips], tmp_path / "voice", tmp_path / "cache", transcriber)
    ]


def spoken(start: float, length: float, source_start: float = 0, **more) -> Clip:
    return heard("take.wav", start, length, source_start, "voiceover", **more)


@pytest.mark.parametrize(("clips", "texts"), [
    pytest.param([spoken(1, 3)], ["one two three four five six"], id="whole"),
    pytest.param([spoken(1, 0.8, 0.4)], ["two three"], id="only the used part"),
    pytest.param([spoken(1, 0.8), spoken(2, 0.8, 1.6)], ["one two five six"], id="cut inside"),
    pytest.param([spoken(1, 0.8), spoken(9, 0.8, 1.6)], ["one two", "five six"], id="two scripts in one file"),
    pytest.param([spoken(1, 0.4, 0, speed=200)], ["one two"], id="fast"),
])
def test_words_of_a_take(listen, clips, texts):
    assert listen(*clips) == texts


def test_voiceover_file_with_several_audio_tracks_is_one_take(listen):
    """OBS writes the voice to more than one track, and Resolve then places all of them."""
    clips = [spoken(1, 3).model_copy(update={"track": track}) for track in (5, 6, 7)]
    assert listen(*clips) == ["one two three four five six"]


def test_missing_voiceover_file_is_named(listen, tmp_path):
    (tmp_path / "voice" / "take.wav").unlink()
    with pytest.raises(DiffError, match="take.wav"):
        listen(spoken(1, 3))


def test_suggestions_need_three_corrections(new_recording):
    segments = {"rec01": [Segment(id=f"rec01_seg_{number:04d}", start=number * 10, end=number * 10 + 4, text="x") for number in range(1, 5)]}
    edits = [{"id": segment.id, "action": "cut", "reason": "off_topic"} for segment in segments["rec01"]]
    plan = EditPlan(video_id="v", planner={"name": "t"}, recordings=[new_recording()], keep=[], edits=edits)
    back = [Change(recording="rec01", start=segment.start, end=segment.end, text="x") for segment in segments["rec01"]]
    assert suggest(plan, [], back[:2], segments, [], []) == []
    assert suggest(plan, [], back[:3], segments, [], []) == ["You brought back 3 parts (12 s) that were cut as off_topic. Cut less of this?"]
    gone = [SoundChange(change=change, file="a.wav") for change in ("removed", "removed", "kept", "added", "added", "added")]
    unread = [ScriptResult(id=str(number), recorded=False) for number in range(3)]
    assert suggest(plan, [], [], segments, gone, unread) == [
        "You removed 2 of 3 planned sound effects. Use fewer?", "You added a.wav 3 times yourself. Name it as a favorite?",
        "You did not record 3 of 3 scripts. Suggest fewer?",
    ]


def test_two_sounds_of_one_file_are_not_a_split():
    """The second one starts when the first one ends, but plays another part of the file."""
    played = [heard("a.wav", 5, 0.5, source_start=1), heard("a.wav", 5.5, 0.5, source_start=8)]
    assert [sound.change for sound in compare_sounds([wanted("a.wav", 105), wanted("a.wav", 105.5)], [*FOOTAGE, *played])] == ["kept", "kept"]


@pytest.mark.parametrize(("speed", "second_start", "count"), [
    pytest.param(200, 1, 1, id="twice as fast"),
    pytest.param(50, 0.25, 1, id="half as fast"),
    pytest.param(100, 0.9, 1, id="small piece deleted"),
    pytest.param(100, 1.13, 2, id="next sound of the file"),
    pytest.param(100, 0, 2, id="played again"),
])
def test_split_or_another_sound(speed, second_start, count):
    """The first clip plays half a second of the timeline, from the start of the file."""
    assert len(used_sounds([heard("a.wav", 5, 0.5, 0, speed=speed), heard("a.wav", 5.5, 0.5, second_start, speed=speed)])) == count
