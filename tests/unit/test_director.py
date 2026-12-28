"""The tools of the director on made-up speech, and once through the real server with generated recordings."""

import asyncio
import json
import sys
import threading

import pytest
import yaml
from fakes import FakeResolve, FakeTranscriber
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from mcp.server.mcpserver.exceptions import ToolError
from talk import say
from test_library import write_sound

from roughcut import cli
from roughcut.config import load_config, load_project
from roughcut.errors import ConfigError, LibraryError, PlanError, ResolveUnavailable, StyleGuideError
from roughcut.ingest.chapters import make_chapters
from roughcut.ingest.segments import make_segments
from roughcut.intervals import subtract
from roughcut.mcp_server import director as director_module
from roughcut.mcp_server.director import LONGEST_ANSWER, Director
from roughcut.mcp_server.server import make_server
from roughcut.plan.spans import plan_pins
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex, Transcript, Word
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.sound_library import SoundLibrary
from roughcut.video import Video

LINES = [*say("First we go left.", 1), *say("Then it explodes.", 12), *say("Game over.", 80)]
CUT_FIRST = {"id": "rec01_seg_0001", "action": "cut", "reason": "off_topic"}


class Desk:
    """A video that was ingested, with the files a user has, and a director for it."""

    def __init__(self, folder, new_recording, name="my-video"):
        self.folder, self.new_recording, self.name = folder, new_recording, name
        self.config = folder / "config.yaml"
        self.project = folder / "projects" / f"{name}.yaml"
        self.project.parent.mkdir(exist_ok=True)
        settings = {"video_id": name, "resolve_project_name": "My Video", "raw_footage_dir": "../raw"}
        self.project.write_text(yaml.safe_dump(settings), encoding="utf-8")
        self.set_padding(150)
        self.workspace = folder / "work" / name
        self.director = Director(self.config, FakeResolve)

    def set_padding(self, milliseconds: int) -> None:
        library = {f"{name}_dir": f"lib/{name}" for name in ("sfx", "music", "png", "green_screen")}
        settings = {"library": library, "workspace_dir": "work", "dead_air": {"padding_ms": milliseconds}}
        self.config.write_text(yaml.safe_dump(settings), encoding="utf-8")

    @property
    def video(self) -> Video:
        return Video(load_config(self.config), load_project(self.project))

    def ingest(self, *recordings: tuple[list[Word], int], recorded: int | None = None) -> None:
        """Words and seconds of each recording."""
        video = self.video
        indexed = []
        for number, (words, seconds) in enumerate(recordings, start=1):
            recording = self.new_recording(number, frames=seconds * 60, path=f"C:/Raw/{self.name}/clip {number}.mkv").model_copy(update={"modified_ns": recorded})
            transcript = Transcript(file_size=0, modified_ns=0, model="tiny", language="en", words=words)
            transcript.save(Transcript.path(video.workspace, recording))
            pauses = subtract([(0.0, float(seconds))], [(word.start, word.end) for word in words])
            indexed.append(RecordingIndex(
                recording=recording, mic_silences=[(start, end) for start, end in pauses if end - start >= 0.7],
                voice_peaks=[], game_events=[], segments=make_segments(words, recording.id),
            ))
        ChunkIndex(video_id=self.name, recordings=indexed, chapters=make_chapters(indexed, video.blocks(indexed))).save(video.index_path)

    def ask(self, tool: str, **arguments) -> str:
        return self.director.call(tool, self.name, **arguments)

    def patch(self, version: int, *edits: dict, markers=(), remove=(), notes=None, model: str = "opus", **more) -> str:
        return self.ask(
            "patch_plan", version=version, model=model, edits=list(edits), markers=list(markers), remove_markers=list(remove), notes=notes, **more,
        )

    def add_sounds(self, **seconds: float) -> None:
        for name, length in seconds.items():
            write_sound(self.folder / "lib" / "sfx" / f"{name}.wav", length)

    def plan(self, version: int) -> EditPlan:
        return EditPlan.load(self.workspace / "plans" / f"edit_plan_v{version:03d}.json")

    def plan_names(self) -> list[str]:
        return sorted(path.name for path in (self.workspace / "plans").iterdir())

    def kept(self, version: int) -> list[tuple[float, float]]:
        return [(round(keep.start, 3), round(keep.end, 3)) for keep in self.plan(version).keep]


@pytest.fixture
def desk(tmp_path, new_recording):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((LINES, 100))
    return desk


def test_first_look_makes_the_draft(desk):
    answer = desk.ask("get_chunk_index")
    assert "plan version 1 by silence_baseline: keeps 0:00:04 in 3 pieces" in answer
    assert 'ch01 rec01 0:00:00-0:01:40 kept 0:00:04 V0 G0 "First we go left.' in answer
    assert desk.plan_names() == ["edit_plan_v001.json"]


def test_chunk_lists_sentences_and_only_the_gaps_that_matter(desk):
    keep_gap = {"id": "rec01_gap_0001", "action": "keep", "reason": "joke"}
    desk.patch(1, CUT_FIRST, keep_gap, markers=[{"id": "rec01_seg_0002", "kind": "meme", "note": "boom"}])
    rows = [line.split() for line in desk.ask("get_chunk", chapter_id="ch01").splitlines() if line.startswith(("seg", "gap"))]
    assert [(row[0], "CUT" in row, "M" in row) for row in rows] == [
        ("seg_0001", True, False), ("gap_0001", False, False), ("seg_0002", False, True), ("seg_0003", False, False),
    ]


def test_versions_follow_each_other_in_a_new_chat(desk):
    assert desk.patch(1, CUT_FIRST).startswith("saved version 2")
    desk.director = Director(desk.config, FakeResolve)
    assert desk.patch(2, CUT_FIRST | {"id": "rec01_seg_0003"}).startswith("saved version 3")
    newest = desk.plan(3)
    assert (newest.draft, newest.parent, newest.planner.model) == ("edit_plan_v001.json", "edit_plan_v002.json", "opus")
    assert desk.kept(3) == [(11.85, 13.25)]
    desk.patch(3, {"id": "ch01", "action": "draft"})
    assert desk.kept(4) == desk.kept(1)


def test_old_version_is_refused(desk):
    desk.patch(1, CUT_FIRST)
    before = desk.plan(2)
    with pytest.raises(PlanError, match="version 1 is not the newest plan, that is version 2"):
        desk.patch(1, CUT_FIRST)
    assert desk.plan(2) == before
    assert len(desk.plan_names()) == 2


def test_patch_without_a_change_makes_no_version(desk):
    desk.patch(1, CUT_FIRST, notes=["hello"])
    assert "nothing changed" in desk.patch(2, CUT_FIRST, notes=["hello"])
    assert "nothing changed" in desk.patch(2, CUT_FIRST | {"id": "rec09_seg_0001"})
    assert len(desk.plan_names()) == 2


def test_problems_are_named_and_the_rest_is_saved(desk):
    answer = desk.patch(
        1, CUT_FIRST, CUT_FIRST | {"id": "rec01_seg_0009"}, notes=["x"] * 11, remove=["rec01_seg_0003"],
        markers=[{"id": "rec01_seg_0001", "kind": "meme", "note": "gone"}],
    )
    assert answer.startswith("saved version 2")
    for problem in ("rec01_seg_0009 does not exist", "at most 10 notes", "rec01_seg_0003: has no marker", "has a meme marker, but is cut"):
        assert problem in answer
    assert desk.plan(2).notes == []


def test_markers_are_replaced_and_removed(desk):
    def marker(kind, note):
        return {"id": "rec01_seg_0002", "kind": kind, "note": note}

    desk.patch(1, markers=[marker("meme", "cat"), marker("zoom", "in"), marker("meme", "dog")])
    assert [(item.kind, item.note) for item in desk.plan(2).markers] == [("meme", "dog"), ("zoom", "in")]
    desk.patch(2, remove=["rec01_seg_0002"], markers=[marker("music", "calm")])
    assert [(item.kind, item.note) for item in desk.plan(3).markers] == [("music", "calm")]


def test_change_of_the_model_is_warned_about(desk):
    desk.patch(1, CUT_FIRST)
    assert "warning: version 2 was made by opus" in desk.patch(2, notes=["x"], model="sonnet")
    with pytest.raises(PlanError, match="model is empty"):
        desk.patch(3, notes=["y"], model=" ")


def test_words_that_changed_since_the_plan(desk):
    desk.patch(1, CUT_FIRST)
    desk.ingest((LINES[1:], 100))
    with pytest.raises(PlanError, match="transcribed again"):
        desk.ask("get_chunk_index")


def test_stretched_word_that_was_corrected_since_the_plan(desk):
    stretched = [*LINES[:3], LINES[3].model_copy(update={"end": 4.0}), *LINES[4:]]
    desk.ingest((stretched, 100))
    desk.patch(1, CUT_FIRST)
    desk.ingest((LINES, 100))
    with pytest.raises(PlanError, match="transcribed again since the newest plan, run the plan command for a new draft"):
        desk.patch(2, CUT_FIRST)
    assert desk.plan_names() == ["edit_plan_v001.json", "edit_plan_v002.json"]


def test_keeping_a_sentence_leaves_a_loud_short_pause_out(desk):
    desk.ingest(([*say("Left.", 1), *say("Right.", 2.8)], 10))
    index = desk.video.load_index()
    loud = index.recordings[0].model_copy(update={"game_events": [(1.5, 2.5)]})
    index.model_copy(update={"recordings": [loud]}).save(desk.video.index_path)
    desk.patch(1, CUT_FIRST | {"action": "keep"}, CUT_FIRST | {"id": "rec01_seg_0002", "action": "keep"})
    assert desk.kept(1) == desk.kept(2) == [(0.85, 1.45), (2.65, 3.25)]


def test_recordings_that_changed_since_the_plan(desk):
    desk.patch(1, CUT_FIRST)
    desk.ingest((LINES, 100), (LINES, 100))
    with pytest.raises(PlanError, match="made for other recordings"):
        desk.patch(2, notes=["x"])


def test_deleted_draft_is_refused(desk):
    desk.patch(1, CUT_FIRST)
    (desk.workspace / "plans" / "edit_plan_v001.json").unlink()
    with pytest.raises(PlanError, match="edit_plan_v001.json: cannot be read"):
        desk.patch(2, notes=["x"])
    assert desk.plan_names() == ["edit_plan_v002.json"]


def test_interrupted_save_does_not_matter(desk):
    desk.patch(1, CUT_FIRST)
    (desk.workspace / "plans" / "edit_plan_v003.json.partial").write_text("{", encoding="utf-8")
    assert desk.patch(2, notes=["x"]).startswith("saved version 3")


@pytest.mark.parametrize(("gap_seconds", "edit"), [
    (10.0, {"id": "rec01_gap_0001", "action": "trim", "reason": "pause", "start": 5, "end": 4.75}),
    (30.3, {"id": "rec01_gap_0001_2", "action": "keep", "reason": "joke"}),
], ids=["trimmed gap gets shorter", "long gap has fewer parts"])
def test_padding_changed_after_a_patch(desk, gap_seconds, edit):
    """Padding moves the edges of gaps. Either the edit survives, or the plan is refused with a readable reason."""
    desk.set_padding(100)
    desk.ingest(([*say("Wait here.", 1), *say("Go now.", 1.7 + gap_seconds)], 60))
    desk.patch(1, edit, markers=[{"id": edit["id"], "kind": "meme", "note": "wait"}])
    desk.set_padding(200)
    try:
        desk.patch(2, notes=["x"])
    except PlanError as error:
        assert "padding" in str(error)
    else:
        assert [item.id for item in desk.plan(3).edits] == [edit["id"]]


@pytest.mark.parametrize(("line", "next_start", "entry"), [
    ("No way.", 2.4, {"action": "trim", "text": "No"}), ("No.", 2.25, {"action": "keep"}),
], ids=["trimmed", "kept"])
def test_very_short_answer_is_never_lost_silently(desk, line, next_start, entry):
    """"No" lasts 0.15 s between two sentences that are cut. It has to stay, or the answer has to name it."""
    desk.ingest(([*say("Do we go?", 1), *say(line, 2.1, length=0.15, step=0.15), *say("We do not.", next_start)], 10))
    answer = desk.patch(1, CUT_FIRST, {"id": "rec01_seg_0002", "reason": "joke"} | entry, CUT_FIRST | {"id": "rec01_seg_0003"})
    assert any(start <= 2.1 and end >= 2.25 for start, end in desk.kept(2)) or "rec01_seg_0002" in answer


def test_simultaneous_patches_in_one_server(desk):
    desk.ask("get_chunk_index")
    answers = []

    def send(number: int) -> None:
        try:
            answers.append(desk.patch(1, CUT_FIRST, notes=[str(number)]))
        except PlanError as error:
            answers.append(str(error))

    threads = [threading.Thread(target=send, args=(number,)) for number in range(5)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(answer.split()[0] for answer in answers) == ["saved"] + ["version"] * 4
    assert len(desk.plan_names()) == 2


def test_two_servers_never_replace_a_saved_version(desk, monkeypatch):
    """A second server or the plan command saves version 2 just before this one does."""
    desk.ask("get_chunk_index")
    other = Director(desk.config, FakeResolve)
    save = EditPlan.save

    def save_later(plan, path, **options):
        monkeypatch.setattr(EditPlan, "save", save)
        other.call("patch_plan", "my-video", version=1, model="opus", edits=[], markers=[], remove_markers=[], notes=["other"])
        plan.save(path, **options)

    monkeypatch.setattr(EditPlan, "save", save_later)
    try:
        desk.patch(1, notes=["mine"])
    except (PlanError, OSError):
        pass  # refusing the later one is fine
    assert desk.plan(2).notes == ["other"]


def test_long_chapters_come_in_parts_without_a_hole(desk):
    words = [
        Word(start=number * 0.35, end=number * 0.35 + 0.3, text="wordwordword" + "." * (number % 4 == 3)) for number in range(2400)
    ]
    desk.ingest((words, 850))
    listed, answers = [], []
    for chapter in ChunkIndex.load(desk.workspace / "chunk_index.json").chapters:
        following = None
        while not answers or following or answers[-1][0] != chapter.id:
            answer = desk.ask("get_chunk", chapter_id=chapter.id, start_at=following)
            answers.append((chapter.id, len(answer)))
            lines = answer.splitlines()
            listed += [line.split()[0] for line in lines if line.startswith("seg_")]
            following = lines[-1].split()[-1] if lines[-1].startswith("more:") else None
    assert listed == [f"seg_{number:04d}" for number in range(1, 601)]
    assert max(length for _, length in answers) <= LONGEST_ANSWER + 100


def test_footage_without_speech(desk):
    desk.ingest(([], 1), ([], 60))
    assert "ch01 rec01 0:00:00-0:00:01 kept 0:00:00 V0 G0 no speech" in desk.ask("get_chunk_index")
    assert "2 silent gaps (0:01:00)" in desk.ask("get_chunk", chapter_id="ch02")
    assert desk.patch(1, {"id": "rec02_gap_0000_1", "action": "keep", "reason": "story"}).startswith("saved version 2: keeps 0:00:30")


@pytest.mark.parametrize("name", ["../my-video", "C:/Windows", "CON", "", "MY-VIDEO"])
def test_unknown_video(desk, name):
    (desk.project.parent / "broken.yaml").write_text("video_id: [", encoding="utf-8")
    before = sorted(desk.folder.rglob("*"))
    with pytest.raises(ConfigError, match=r"(?s)Known videos: my-video.*broken.yaml"):
        desk.director.call("get_chunk_index", name)
    assert sorted(desk.folder.rglob("*")) == before


def test_two_settings_files_with_one_video_id(desk):
    (desk.project.parent / "copy.yaml").write_bytes(desk.project.read_bytes())
    with pytest.raises(ConfigError, match="2 files in the projects folder use the video_id my-video"):
        desk.ask("get_chunk_index")


def test_broken_settings_of_another_video_do_not_matter(desk):
    (desk.project.parent / "a.yaml").write_text("video_id: [", encoding="utf-8")
    assert "plan version 1" in desk.ask("get_chunk_index")


def test_damaged_style_policy_does_not_hide_a_saved_version(desk):
    """An error means that nothing was saved, so the director would send the patch again."""
    path = desk.folder / "work" / "references" / "style_policy.json"
    path.parent.mkdir()
    path.write_text("{}", encoding="utf-8")
    try:
        assert desk.patch(1, CUT_FIRST).startswith("saved version 2")
    except PlanError:
        assert "edit_plan_v002.json" not in desk.plan_names()


def test_damaged_log_does_not_hide_a_finished_build(desk, monkeypatch):
    """The program can be stopped while it writes a line. The timeline exists by then."""
    monkeypatch.setattr(director_module, "build_rough_cut", lambda *_: "built the timeline")
    desk.ask("get_chunk_index")
    with (desk.workspace / "director_log.jsonl").open("a", encoding="utf-8") as file:
        file.write('{"tokens')
    assert desk.ask("build_timeline").startswith("built the timeline")


def test_log_counts_every_call(desk):
    answer = desk.ask("get_chunk_index")
    with pytest.raises(PlanError):
        desk.ask("get_chunk", chapter_id="ch99")
    log = [json.loads(line) for line in (desk.workspace / "director_log.jsonl").read_text(encoding="utf-8").splitlines()]
    assert [entry["tool"] for entry in log] == ["get_chunk_index", "get_chunk"]
    assert log[0]["characters_out"] == len(answer)


def test_tools_of_the_server(desk):
    tools = {tool.name: tool.annotations.read_only_hint for tool in asyncio.run(make_server(desk.director).list_tools())}
    assert {name for name, only_reads in tools.items() if not only_reads} == {"patch_plan", "build_timeline", "sync_style_guide"}
    assert {name for name, only_reads in tools.items() if only_reads} == {
        "get_chunk_index", "get_chunk", "get_sfx_library", "get_style_policy", "get_reference_profile", "get_last_diff_report",
        "validate_plan", "get_style_guide_version", "get_frames", "get_still", "read_cut", "get_music_library",
    }


@pytest.mark.parametrize(("tool", "arguments"), [
    ("get_chunk", {}),
    ("get_chunk", {"chapter_id": 3}),
    ("get_chunk", {"chapter_id": "ch01", "start_at": "x"}),
    ("patch_plan", {"version": 1}),
    ("patch_plan", {"version": 1, "model": "opus", "edits": {"id": "x"}}),
    ("patch_plan", {"version": "new", "model": "opus"}),
])
def test_wrong_arguments_change_nothing(desk, tool, arguments):
    with pytest.raises(ToolError):
        asyncio.run(make_server(desk.director).call_tool(tool, {"video_id": "my-video"} | arguments))
    assert "plan version 1" in desk.ask("get_chunk_index")


@pytest.fixture
def filmed(desk, make_obs_file, monkeypatch):
    """The same video with real files: two recordings with speech at 1 and 4 s."""
    raw = desk.folder / "raw"
    raw.mkdir()
    for name in ("a.mkv", "b.mkv"):
        make_obs_file(raw / name, seconds=6, mic="0.2*sin(2*PI*440*t)*(between(t,1,1.7)+between(t,4,4.7))")
    words = [*say("Look here.", 1), *say("Nice shot.", 4)]
    monkeypatch.setattr(cli, "Transcriber", lambda model, language: FakeTranscriber(model, language, words))
    assert cli.main(["ingest", str(desk.project), "--config", str(desk.config)]) == 0
    return desk


def test_build_places_the_edits_and_markers(filmed):
    resolve = FakeResolve()
    filmed.director = Director(filmed.config, lambda: resolve)
    filmed.patch(1, CUT_FIRST, markers=[
        {"id": "rec01_seg_0002", "kind": "meme", "note": "cat"}, {"id": "rec01_seg_0002", "kind": "zoom", "note": "in"},
        {"id": "rec02_seg_0002", "kind": "question", "note": "keep?"},
    ])
    assert "version 2 is valid" in filmed.ask("validate_plan")
    assert "with 3 cuts and 3 markers" in filmed.ask("build_timeline")
    placed = [(item.source_start, item.source_end) for item in resolve.current.tracks["video"][1]]
    assert placed == [(231, 291), (51, 111), (231, 291)]
    assert resolve.current.markers == {0: ("Blue", "meme", "cat"), 1: ("Pink", "zoom", "in"), 120: ("Blue", "question", "keep?")}
    filmed.ask("build_timeline")
    assert len({timeline.name for timeline in resolve.timelines}) == 2


def test_closed_resolve_keeps_the_markers(filmed):
    def refuse():
        raise ResolveUnavailable("Resolve is not reachable")

    filmed.director = Director(filmed.config, refuse)
    filmed.patch(1, markers=[{"id": "rec02_seg_0001", "kind": "music", "note": "calm"}])
    assert "edit_plan_v002.otio instead" in filmed.ask("build_timeline")
    markers = json.loads((filmed.workspace / "edit_plan_v002.otio").read_text(encoding="utf-8"))["tracks"]["markers"]
    assert [(marker["color"], marker["marked_range"]["start_time"]["value"]) for marker in markers] == [("PURPLE", 120)]


def boom(name: str = "rec01_seg_0002", **more) -> dict:
    return {"id": name, "file": "boom.wav", "reason": "joke"} | more


def script(name: str, text: str = "We skip this.", place: str = "over") -> dict:
    return {"id": name, "place": place, "purpose": "skip_bridge", "text": text}


KEEP_GAP = {"id": "rec01_gap_0002_1", "action": "keep", "reason": "bridge"}


def test_sounds_and_scripts_are_saved_and_shown(desk):
    desk.add_sounds(boom=1)
    intro = {"text": "Can I win?", "cold_open": ["rec01_seg_0003"]}
    assert desk.patch(1, KEEP_GAP, sfx=[boom(after="explodes")], voiceovers=[script(KEEP_GAP["id"])], intro=intro).startswith("saved version 2")
    assert "fix only these" not in desk.ask("get_chunk", chapter_id="ch01")
    plan = desk.plan(2)
    assert [(sound.file, sound.at) for sound in plan.sfx] == [("boom.wav", 13.1)]
    assert (plan.intro.text, plan.voiceovers[0].text, plan.voiceovers[0].at) == ("Can I win?", "We skip this.", 13.25)
    chunk = desk.ask("get_chunk", chapter_id="ch01")
    assert "{sfx boom.wav}" in chunk and "{voiceover over: We skip this.}" in chunk
    assert "1 sound effects, 0 zooms, 1 voiceovers, an intro" in desk.ask("get_chunk_index")


def test_only_the_wrong_sounds_and_scripts_are_named(desk):
    desk.add_sounds(boom=1)
    answer = desk.patch(1, sfx=[boom(), boom(file="bom.wav")], voiceovers=[script("rec01_seg_0002", "")], intro={"text": "!"})
    assert answer.startswith("saved version 2")
    assert "sfx file not found: bom.wav, similar names: boom.wav" in answer
    assert "rec01_seg_0002: text" in answer and "intro: text is empty" in answer
    assert (len(desk.plan(2).sfx), desk.plan(2).voiceovers, desk.plan(2).intro) == (1, [], None)


def test_wrong_intro_keeps_the_old_one_and_an_empty_object_removes_it(desk):
    desk.patch(1, intro={"text": "Can I win?"})
    assert "nothing changed" in desk.patch(2, intro={"text": ""})
    assert "nothing changed" in desk.patch(2, intro=None)
    assert "saved version 3" in desk.patch(2, intro={})
    assert desk.plan(3).intro is None


@pytest.mark.parametrize("intro", ["", [], False, 0])
def test_only_an_empty_object_removes_the_intro(desk, intro):
    """Models fill in unused arguments with empty text, and the script would be gone without a word."""
    desk.patch(1, intro={"text": "Can I win?"})
    desk.patch(2, CUT_FIRST, intro=intro)
    assert desk.plan(3).intro.text == "Can I win?"


def test_sounds_are_replaced_in_one_patch_and_never_doubled(desk):
    desk.add_sounds(boom=1, wow=1)
    desk.patch(1, sfx=[boom(), boom()])
    assert len(desk.plan(2).sfx) == 1
    assert "nothing changed" in desk.patch(2, sfx=[boom()])
    desk.patch(2, sfx=[boom(file="wow.wav")], remove_sfx=["rec01_seg_0002"])
    assert [sound.file for sound in desk.plan(3).sfx] == ["wow.wav"]
    answer = desk.patch(3, remove_sfx=["rec01_seg_0001"], remove_voiceovers=["rec01_seg_0001"])
    assert "rec01_seg_0001: has no sound effect to remove" in answer and "rec01_seg_0001: has no voiceover to remove" in answer


def test_one_moment_written_in_two_ways_is_one_sound(desk):
    """Two copies at one frame would only be louder."""
    desk.add_sounds(boom=1)
    desk.patch(1, sfx=[boom(after="explodes")])
    desk.patch(2, CUT_FIRST, sfx=[boom(after="Explodes.")])
    assert len(desk.plan(3).sfx) == 1


def test_later_cut_under_a_sound_and_a_script_is_reported(desk):
    desk.add_sounds(boom=1)
    desk.patch(1, KEEP_GAP, sfx=[boom()], voiceovers=[script(KEEP_GAP["id"])])
    answer = desk.patch(2, {"id": "rec01_seg_0002", "to": KEEP_GAP["id"], "action": "cut", "reason": "boring"})
    assert "rec01_seg_0002: the moment for boom.wav is cut" in answer
    assert "rec01_gap_0002_1: has a voiceover, but is cut" in answer
    answer = desk.patch(3, remove_sfx=["rec01_seg_0002"], remove_voiceovers=[KEEP_GAP["id"]])
    assert "fix only these" not in answer


def test_sound_library_is_searched_and_comes_in_parts(desk):
    desk.add_sounds(**{f"laugh {number:03d} {'x' * 60}": 0.1 for number in range(250)}, boom=1)
    assert desk.ask("get_sfx_library", search="BOOM").splitlines()[1:] == ["boom.wav | 1.0"]
    names, start = [], None
    while True:
        lines = desk.ask("get_sfx_library", search="laugh", start_at=start).splitlines()
        names += [line.partition(" | ")[0] for line in lines[1:] if " | " in line]
        if not lines[-1].startswith("more: "):
            break
        start = lines[-1].partition("start_at ")[2]
    assert len(names) == len(set(names)) == 250


def test_suggested_tags_are_marked_as_a_guess(desk):
    desk.add_sounds(a=1, b=1, c=1)
    desk.ask("get_sfx_library")
    path = desk.workspace.parent / "library" / "sfx_library.json"
    sounds = SoundLibrary.load(path).sounds
    tags = [None, "air horn", ""]
    SoundLibrary(sounds=[
        sound.model_copy(update={"suggestion": "sad trombone", "tag": tag}) for sound, tag in zip(sounds, tags, strict=True)
    ]).save(path)
    assert desk.ask("get_sfx_library").splitlines()[1:] == ["a.wav | 1.0 | sad trombone?", "b.wav | 1.0 | air horn", "c.wav | 1.0"]
    assert desk.ask("get_sfx_library", search="Trombone sad").splitlines()[1:] == ["a.wav | 1.0 | sad trombone?"]


def test_missing_library_only_matters_for_sounds(desk):
    assert desk.patch(1, CUT_FIRST).startswith("saved version 2")
    with pytest.raises(LibraryError, match="does not exist"):
        desk.patch(2, CUT_FIRST | {"id": "rec01_seg_0003"}, sfx=[boom()])
    assert len(desk.plan_names()) == 2


def test_style_guide_version_is_in_every_new_plan(desk):
    director = desk.director
    assert "no copy" in director.call_shared("get_style_guide_version")
    assert "first version" in director.call_shared("sync_style_guide", text="# Taste\nKeep jokes.\n")
    desk.patch(1, CUT_FIRST)
    version = desk.plan(2).style_guide_version
    assert version and version in director.call_shared("get_style_guide_version")
    snapshot = desk.folder / "work" / "style_guide" / "style_guide_snapshot.md"
    snapshot.write_text("damaged", encoding="utf-8")
    assert desk.patch(2, CUT_FIRST | {"id": "rec01_seg_0003"}).startswith("saved version 3")
    assert desk.plan(3).style_guide_version is None
    with pytest.raises(StyleGuideError, match="damaged"):
        director.call_shared("get_style_guide_version")


def test_build_places_sounds_and_scripts(filmed):
    resolve = FakeResolve()
    resolve.sound_seconds = {"long.wav": 5}
    filmed.director = Director(filmed.config, lambda: resolve)
    filmed.add_sounds(boom=1, long=5)
    filmed.patch(
        1, sfx=[boom("rec01_seg_0001"), boom("rec01_seg_0001", seconds=0.5), boom("rec02_seg_0002", file="long.wav")],
        voiceovers=[script("rec02_seg_0002", "Bye.", "after")], intro={"text": "Can I win?"},
    )
    answer = filmed.ask("build_timeline")
    assert "4 cuts, 3 sound effects and 2 markers" in answer
    timeline = resolve.current
    assert [timeline.track_names[number] for number in range(4, 7)] == ["SFX", "SFX 2", "Music"]
    start, end = timeline.GetStartFrame(), timeline.GetItemListInTrack("video", 1)[-1].end
    first, second, music = (timeline.tracks["audio"][number] for number in (4, 5, 6))
    assert [(item.start - start, item.end - start) for item in second] == [(30, 90)]
    assert (first[0].start - start, first[0].end - start, first[1].end, music) == (0, 60, end, [])
    assert {marker[1]: (frame, marker[0]) for frame, marker in timeline.markers.items()}["intro"] == (0, "Red")
    page = filmed.workspace / "voiceover_scripts.md"
    assert "Can I win?" in page.read_text(encoding="utf-8") and str(page) in answer
    filmed.patch(2, intro={}, remove_voiceovers=["rec02_seg_0002"])
    assert "scripts to record" not in filmed.ask("build_timeline")
    assert "This plan has no scripts." in page.read_text(encoding="utf-8")


def test_sound_deleted_after_the_patch_stops_the_build(filmed):
    resolve = FakeResolve()
    filmed.director = Director(filmed.config, lambda: resolve)
    filmed.add_sounds(boom=1, other=1)
    filmed.patch(1, sfx=[boom()])
    (filmed.folder / "lib" / "sfx" / "boom.wav").unlink()
    with pytest.raises(PlanError, match="sfx file not found: boom.wav"):
        filmed.ask("build_timeline")
    assert resolve.timelines == []


def test_closed_resolve_keeps_the_sounds(filmed):
    def refuse():
        raise ResolveUnavailable("Resolve is not reachable")

    filmed.director = Director(filmed.config, refuse)
    filmed.add_sounds(boom=1)
    filmed.patch(1, sfx=[boom("rec01_seg_0001"), boom("rec02_seg_0001")])
    filmed.ask("build_timeline")
    tracks = json.loads((filmed.workspace / "edit_plan_v002.otio").read_text(encoding="utf-8"))["tracks"]["children"]
    assert [track["name"] for track in tracks[4:]] == ["SFX", "Music"]
    position, starts = 0, []
    for item in tracks[4]["children"]:
        length = item["source_range"]["duration"]["value"]
        if item["OTIO_SCHEMA"] == "Clip.2":
            starts.append((position, length, item["media_references"]["DEFAULT_MEDIA"]["target_url"].endswith("boom.wav")))
        position += length
    assert starts == [(0, 60, True), (120, 60, True)]


def test_whole_round_through_the_real_server(filmed):
    """Anything a library prints would break the protocol, and so would a program that reads from its pipe."""
    calls = [
        ("get_chunk_index", {}), ("get_chunk", {"chapter_id": "ch09"}),
        ("patch_plan", {"version": 1, "model": "opus", "edits": [CUT_FIRST, 5]}), ("validate_plan", {}), ("get_style_policy", {}),
    ]

    async def talk() -> list[tuple[bool, str]]:
        command = StdioServerParameters(command=sys.executable, args=["-m", "roughcut.mcp_server", "--config", str(filmed.config)])
        async with stdio_client(command) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            results = [await session.call_tool(tool, {"video_id": "my-video"} | arguments) for tool, arguments in calls]
            return [(result.is_error, result.content[0].text) for result in results]

    answers = asyncio.run(asyncio.wait_for(talk(), 40))
    assert [failed for failed, _ in answers] == [False, True, False, False, False]
    assert answers[2][1].startswith("saved version 2")
    assert "edits[1]" in answers[2][1]
    assert answers[3][1].startswith("version 2 is valid")


def song(**more) -> dict:
    return {"id": "rec01_seg_0002", "kind": "music", "note": "calm start", "file": "calm/song.wav"} | more


def test_music_markers(desk):
    write_sound(desk.folder / "lib" / "music" / "calm" / "song.wav", 2)
    listed = desk.ask("get_music_library", search="CALM")
    assert "1 of 1 pieces of music" in listed and listed.splitlines()[-1] == "calm/song.wav | 2.0"
    answer = desk.patch(1, markers=[song(), song(kind="meme"), song(file="calm/sing.wav"), song(id="rec01_seg_0003", file=""), song(id="rec01_seg_0001", kind="sfx", file=None)])
    assert "file only works with kind music" in answer
    assert "music file not found: calm/sing.wav, similar names: calm/song.wav" in answer
    pins = {pin.id: (pin.kind, pin.note) for pin in plan_pins(desk.plan(2))}
    assert pins == {"rec01_seg_0002": ("music", "calm/song.wav: calm start"), "rec01_seg_0001": ("sfx", "calm start")}
    (desk.folder / "lib" / "music" / "calm" / "song.wav").unlink()
    assert desk.patch(2, CUT_FIRST, remove=["rec01_seg_0001"]).startswith("saved version 3")
    assert desk.plan(3).markers[0].file == "calm/song.wav"


def test_missing_music_folder_only_matters_for_files(desk):
    assert desk.patch(1, markers=[song(file=None)]).startswith("saved version 2")
    with pytest.raises(LibraryError, match="music does not exist"):
        desk.patch(2, markers=[song()])
    assert len(desk.plan_names()) == 2


def test_plan_from_before_the_new_fields(desk):
    desk.add_sounds(boom=1)
    desk.patch(1, {"id": "rec01_seg_0001", "action": "trim", "reason": "x", "text": "First we"}, markers=[song(file=None)], sfx=[boom()])
    path = desk.workspace / "plans" / "edit_plan_v002.json"
    content = json.loads(path.read_text(encoding="utf-8"))
    del content["edits"][0]["silences"], content["markers"][0]["file"], content["sfx"][0]["part"]
    before = desk.plan(2)
    path.write_text(json.dumps(content), encoding="utf-8")
    assert desk.plan(2) == before
    assert "nothing changed" in desk.patch(2, sfx=[boom()])
