"""What the director sees of the footage: pictures of the recordings, and the cut as a text to read."""

import asyncio
import json
import sys
from base64 import b64decode
from pathlib import Path

import cv2
import numpy as np
import pytest
from mcp.client.session import ClientSession
from mcp.client.stdio import StdioServerParameters, stdio_client
from talk import say
from test_director import CUT_FIRST, Desk

from roughcut.errors import PlanError, RecordingError
from roughcut.mcp_server import director as director_module
from roughcut.media import frames
from roughcut.media.frames import HEIGHT, LABEL_HEIGHT, WIDTH, Moment, Sheet, make_sheet
from roughcut.schemas.chunk_index import Transcript

SECOND, THIRD = "rec01_seg_0002", "rec01_seg_0003"
CLOSE = [*say("First we go left.", 1), *say("Then it explodes.", 3.4), *say("Game over.", 20)]  # a short pause, then a long one


def cut(*names: str) -> list[dict]:
    return [CUT_FIRST | {"id": name} for name in names]


@pytest.fixture
def desk(tmp_path, new_recording):
    """Two recordings, of 30 and 10 seconds."""
    desk = Desk(tmp_path, new_recording)
    desk.ingest((CLOSE, 30), (say("Hi there.", 1), 10))
    desk.ask("get_chunk_index")
    return desk


@pytest.fixture
def look(desk, monkeypatch):
    """The text of get_frames and the moments it would show, without reading a recording."""
    asked = []

    def fake(moments, text):
        asked.append(moments)
        return Sheet(text, b"", 100)

    monkeypatch.setattr(director_module, "make_sheet", fake)

    def ask(id, to=None):
        text = desk.ask("get_frames", id=id, to=to).text
        return text, [(round(moment.at, 2), moment.label.split()[1]) for moment in asked[-1]]

    return ask


@pytest.fixture(scope="module")
def film(make_obs_file, tmp_path_factory):
    """Four seconds that get brighter every second, in any size."""
    folder = tmp_path_factory.mktemp("film")

    def make(size="640x360"):
        path = folder / f"{size}.mkv"
        return path if path.exists() else make_obs_file(path, seconds=4, tracks=0, size=size, video_filter="geq=lum='50+50*floor(T)':cb=128:cr=128")

    return make


def tiles(jpeg: bytes) -> list[np.ndarray]:
    """The gray frames of a sheet, without their labels."""
    picture = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_GRAYSCALE)
    height = HEIGHT + LABEL_HEIGHT
    return [picture[top:top + HEIGHT, left:left + WIDTH] for top in range(0, picture.shape[0], height) for left in range(0, picture.shape[1], WIDTH)]


def test_pictures_are_in_order(film):
    """Five frames fill two rows. The last one is just before the end of the recording."""
    sheet = make_sheet([Moment(film(), at, "x") for at in (3.5, 0.5, 2.5, 1.5, 3.97)], "text")
    levels = [tile[HEIGHT // 2, WIDTH // 2] for tile in tiles(sheet.jpeg)]
    expected = [(50 + 50 * second - 16) * 255 / 219 for second in (3, 0, 2, 1, 3)] + [0] * 3
    assert levels == pytest.approx(expected, abs=4)
    assert (sheet.text, sheet.tokens) == ("text", 4 * WIDTH * 2 * (HEIGHT + LABEL_HEIGHT) // 750)


@pytest.mark.parametrize(("size", "width", "height"), [("180x320", 124, 220), ("320x240", 293, 220), ("640x160", 390, 98), ("640x360", 390, 219)])
def test_picture_is_never_stretched(film, size, width, height):
    [tile, *_] = tiles(make_sheet([Moment(film(size), 3.5, "x")], "").jpeg)
    seen = tile > 100
    assert (seen.any(axis=0).sum(), seen.any(axis=1).sum()) == (pytest.approx(width, abs=2), pytest.approx(height, abs=2))
    assert seen[HEIGHT // 2, WIDTH // 2]


def test_one_unreadable_frame_does_not_hide_the_others(film):
    [good, late, *_] = tiles(make_sheet([Moment(film(), 0.5, "x"), Moment(film(), 9, "x")], "").jpeg)
    assert good.mean() > 30 and late.mean() < 1


@pytest.mark.parametrize("content", [None, b"", b"no video" * 100])
def test_unreadable_recording_is_named(tmp_path, content):
    path = tmp_path / "clip [1].mkv"
    if content is not None:
        path.write_bytes(content)
    with pytest.raises(RecordingError, match=r"no picture could be read from clip \[1\]\.mkv"):
        make_sheet([Moment(path, 0, "x"), Moment(path, 1, "x")], "")


@pytest.mark.parametrize(("spread", "quality"), [(0, 75), (150, 50), (255, 25)])
def test_large_picture_is_saved_with_less_quality(monkeypatch, spread, quality):
    """Colored static around gray. Claude Desktop refuses answers over 1 MB, and base64 adds a third."""
    static = np.random.default_rng(1).integers(128 - spread // 2, 129 + spread // 2, (HEIGHT, WIDTH, 3)).clip(0, 255).astype(np.uint8)
    monkeypatch.setattr(frames, "_read", lambda _moment: static)
    used, encode = [], cv2.imencode
    monkeypatch.setattr(cv2, "imencode", lambda kind, picture, options: (used.append(options[1]), encode(kind, picture, options))[1])
    sheet = make_sheet([Moment(Path("x"), 0, "x")] * 20, "")
    assert (used[-1], len(sheet.jpeg) * 4 / 3 < 1_000_000) == (quality, True), len(sheet.jpeg)


def test_chapter_shows_only_what_is_kept(look, desk):
    text, moments = look("ch01")
    assert text.startswith("ch01, what plan version 1 keeps of it: 4 frames")
    assert [name for _, name in moments] == ["seg_0001", "seg_0001", "seg_0002", "seg_0003"]
    assert all(any(start <= at <= end for start, end in desk.kept(1)) for at, _ in moments)
    desk.patch(1, *cut(SECOND))
    assert "seg_0002" not in [name for _, name in look("ch01")[1]]


def test_chapter_that_is_cut_is_shown_as_a_whole(look, desk):
    desk.patch(1, *cut("rec01_seg_0001", SECOND, THIRD, "rec02_seg_0001"))  # nothing is left of the video
    text, moments = look("ch01")
    assert "ch01, all of it is cut: 20 frames, one every 1.5 s" in text
    assert [at for at, _ in moments] == [0.75 + 1.5 * number for number in range(20)]
    text, moments = look("ch02")
    assert (len(moments), moments[-1], "time in rec02" in text) == (10, (9.5, "gap_0001"), True)


def test_ranges_of_blocks(look):
    text, moments = look("rec01_seg_0001", SECOND)
    assert "rec01_seg_0001 to rec01_seg_0002, what plan version 1 keeps" in text
    assert {name for _, name in moments} == {"seg_0001", "seg_0002"}
    text, moments = look("rec01_gap_0002")
    assert "all of it is cut" in text and {name for _, name in moments} == {"gap_0002"}
    assert look(SECOND, SECOND)[1] == look(SECOND)[1]


def test_shared_pause_has_the_name_that_was_asked_for(look, desk):
    """The pause between the first two sentences goes with either one, so both show it when they are cut."""
    desk.patch(1, *cut("rec01_seg_0001", SECOND))
    assert {name for _, name in look(SECOND)[1]} == {"seg_0002"}
    assert {name for _, name in look("rec01_seg_0001")[1]} == {"seg_0001"}
    assert {name for _, name in look("rec01_seg_0001", SECOND)[1]} == {"seg_0001", "seg_0002"}


def test_block_shorter_than_a_second_gets_one_frame(look, desk):
    desk.ingest((say("Hi.", 1), 10))
    desk.set_padding(20)
    (desk.workspace / "plans" / "edit_plan_v001.json").unlink()
    assert look("rec01_seg_0001")[1] == [(1.15, "seg_0001")]


@pytest.mark.parametrize(("id", "to", "message"), [
    ("ch09", None, "ch09 does not exist"),
    ("ch01", SECOND, "a chapter cannot be combined with to"),
    ("rec01_seg_0001", "ch02", "ch02 does not exist"),
    ("seg_0002", None, "like rec01_seg_0002"),
    ("rec01_seg_0001", "rec02_seg_0001", "in the same recording"),
    (THIRD, "rec01_seg_0001", "does not come after"),
    pytest.param(SECOND, "rec01_seg_0001", "does not come after", id="neighbors that share a short pause"),
])
def test_wrong_ranges_are_refused(look, id, to, message):
    with pytest.raises(PlanError, match=message):
        look(id, to)


def lines(desk, **more) -> list[str]:
    """The answer of read_cut without its header."""
    return desk.ask("read_cut", **more).splitlines()[3:]


def test_cut_reads_in_order(desk):
    assert lines(desk) == [
        "0:00:00 rec01_seg_0001 First we go left.", "0:00:02 rec01_seg_0002 Then it explodes.", "0:00:03 rec01_seg_0003 Game over.",
        "[next recording, 0 sentences cut] 0:00:04 rec02_seg_0001 Hi there.",
    ]
    desk.patch(1, *cut(SECOND))
    assert lines(desk)[1] == "[1 sentences cut] 0:00:02 rec01_seg_0003 Game over."
    desk.patch(2, *cut("rec01_seg_0001", THIRD))
    assert lines(desk) == ["[3 sentences cut] 0:00:00 rec02_seg_0001 Hi there."]


def test_sentences_cut_at_the_end_are_mentioned(desk):
    """The story can lose its ending, which no later line would show."""
    desk.patch(1, *cut(THIRD, "rec02_seg_0001"))
    assert "2 sentences cut" in lines(desk)[-1]


def test_cut_ending_can_be_asked_for_alone(desk):
    with pytest.raises(PlanError, match="start_at: end is not in this list"):
        lines(desk, start_at="end")
    desk.patch(1, *cut("rec02_seg_0001"))
    assert lines(desk, start_at="end") == ["[1 sentences cut]"]


@pytest.mark.parametrize(("edits", "voiceover", "row"), [
    ([], {"id": SECOND}, "0:00:02 rec01_seg_0002 Then it explodes. {voiceover over: We skip this.}"),
    ([{"id": SECOND, "action": "trim", "reason": "pacing", "end": 0.4}], {"id": SECOND}, "0:00:02 rec01_seg_0002 Then it (trimmed) {voiceover over: We skip this.}"),
    pytest.param([*cut(SECOND), {"id": "rec01_gap_0002", "action": "keep", "reason": "voiceover"}], {"id": SECOND, "to": "rec01_gap_0002"}, "{voiceover over: We skip this.}", id="starts at a cut sentence and plays over the gap after it"),
])
def test_voiceover_is_shown_where_it_plays(desk, edits, voiceover, row):
    answer = desk.patch(1, *edits, voiceovers=[voiceover | {"place": "over", "purpose": "skip_bridge", "text": "We skip this."}])
    assert answer.startswith("saved version 2") and "fix only these" not in answer, answer
    shown = lines(desk)
    assert len([line for line in shown if line.endswith(row)]) == 1, shown


def speak(id: str, text: str, place: str = "over", **more) -> dict:
    return {"id": id, "place": place, "purpose": "skip_bridge", "text": text} | more


KEEP_GAP = {"id": "rec01_gap_0002", "action": "keep", "reason": "voiceover"}


@pytest.mark.parametrize("place", ["over", "after"])
def test_voiceover_without_footage_is_reported_and_not_shown(desk, place):
    answer = desk.patch(1, *cut(SECOND), voiceovers=[speak(SECOND, "Gone.", place)])
    assert "rec01_seg_0002: has a voiceover, but is cut" in answer
    assert "Gone." not in "".join(lines(desk))


def test_two_voiceovers_wait_for_the_same_line(desk):
    gap = "rec01_gap_0002"
    desk.patch(1, *cut("rec01_seg_0001", SECOND), KEEP_GAP, voiceovers=[speak(SECOND, "Two.", to=gap), speak("rec01_seg_0001", "One.", to=gap)])
    first, second, *_ = lines(desk)
    assert first.startswith("[2 sentences cut] 0:00:00 rec01_gap_0002") and first.endswith("{voiceover over: One.} {voiceover over: Two.}")
    assert second == "0:00:15 rec01_seg_0003 Game over."


@pytest.mark.parametrize(("edits", "row"), [
    ([], "[next recording, 0 sentences cut] 0:00:05 rec02_seg_0001 Hi there. {voiceover over: Bye.}"),
    (cut("rec02_seg_0001"), "[1 sentences cut] {voiceover over: Bye.}"),
])
def test_voiceover_over_a_sliver_is_never_lost(desk, edits, row):
    """0.3 s of the last gap stays, too little for a line of its own."""
    gap = next(block for block in desk.video.blocks(desk.video.load_index().recordings)["rec01"] if block.id == "rec01_gap_0003")
    sliver = {"id": gap.id, "action": "trim", "reason": "pacing", "end": round(gap.end - gap.start - 0.3, 3)}
    desk.patch(1, *edits, sliver, voiceovers=[speak(gap.id, "Bye.")])
    assert desk.plan(2).voiceovers[0].room > 0
    assert lines(desk)[-1] == row


def test_plan_that_keeps_nothing(desk):
    desk.patch(1, *cut("rec01_seg_0001", SECOND, THIRD, "rec02_seg_0001"))
    answer = desk.ask("read_cut")
    assert "plan version 2: keeps nothing" in answer and lines(desk) == ["[4 sentences cut]"]


@pytest.mark.parametrize(("trim", "row"), [
    ({"start": 0.4}, "0:00:00 rec01_seg_0001 we go left. (trimmed)"),
    ({"end": 0.8}, "0:00:00 rec01_seg_0001 First we (trimmed)"),
    ({"text": "we go"}, "0:00:00 rec01_seg_0001 we go (trimmed)"),
])
def test_trimmed_words_are_gone(desk, trim, row):
    desk.patch(1, {"id": "rec01_seg_0001", "action": "trim", "reason": "pacing"} | trim)
    assert lines(desk)[0] == row


def test_silent_parts_that_stay(desk):
    desk.patch(1, {"id": "rec01_gap_0002", "action": "keep", "reason": "joke"})
    [row] = [line for line in lines(desk) if "gap" in line]
    assert row.startswith("0:00:03 rec01_gap_0002 (no speech, 15.") and row.endswith(" s)")


def test_recording_without_words(desk, look):
    desk.ingest(([], 20))
    (desk.workspace / "plans" / "edit_plan_v001.json").unlink()
    assert desk.ask("read_cut").startswith("plan version 1: keeps nothing")
    assert look("ch01")[1][0] == (0.5, "gap_0000")


def test_long_cut_comes_in_parts(desk):
    desk.ingest(([item for number in range(600) for item in say(f"This is sentence number {number}.", 1 + number * 3)], 1900))
    (desk.workspace / "plans" / "edit_plan_v001.json").unlink()
    found, start_at = [], None
    while start_at != "end":
        *rows, last = lines(desk, start_at=start_at)
        more = last.startswith("more: ")
        found += rows if more else [*rows, last]
        start_at = last.split()[-1] if more else "end"
    assert [row.split()[1] for row in found] == [f"rec01_seg_{number:04d}" for number in range(1, 601)]
    with pytest.raises(PlanError, match="start_at: rec09_seg_0001 is not in this list"):
        desk.ask("read_cut", start_at="rec09_seg_0001")


def test_only_a_changed_cut_asks_for_another_look(desk):
    hint = "check it with read_cut"
    assert hint in desk.patch(1, *cut(SECOND))
    assert hint not in desk.patch(2, markers=[{"id": THIRD, "kind": "meme", "note": "boom"}])
    assert hint not in desk.patch(3, notes=["hello"])


def test_pictures_count_in_the_log(look, desk):
    look("ch01")
    entry = json.loads((desk.workspace / "director_log.jsonl").read_text(encoding="utf-8").splitlines()[-1])
    assert (entry["tool"], entry["tokens"]) == ("get_frames", (entry["characters_in"] + entry["characters_out"]) // 4 + 100)


def test_picture_through_the_real_server(desk, film):
    """ffmpeg runs inside the server here, where it could read from or write to the pipe of the protocol."""
    desk.ingest((say("Hi there.", 1), 4))
    index = desk.video.load_index()
    recording = index.recordings[0].recording.model_copy(update={"path": film()})
    Transcript.load(Transcript.path(desk.workspace, index.recordings[0].recording)).save(Transcript.path(desk.workspace, recording))
    index.model_copy(update={"recordings": [index.recordings[0].model_copy(update={"recording": recording})]}).save(desk.video.index_path)
    (desk.workspace / "plans" / "edit_plan_v001.json").unlink()

    async def talk():
        command = StdioServerParameters(command=sys.executable, args=["-m", "roughcut.mcp_server", "--config", str(desk.config)])
        async with stdio_client(command) as (read, write), ClientSession(read, write) as session:
            await session.initialize()
            asked = [("get_frames", {"id": "rec01_seg_0001"}), ("get_frames", {"id": "ch09"}), ("read_cut", {})]
            return [await session.call_tool(tool, {"video_id": "my-video"} | arguments) for tool, arguments in asked]

    pictures, wrong, text = asyncio.run(asyncio.wait_for(talk(), 40))
    assert [part.type for part in pictures.content] == ["text", "image"], pictures.content[0].text
    assert pictures.content[1].mime_type == "image/jpeg"
    assert tiles(b64decode(pictures.content[1].data))[0].mean() > 30
    assert (wrong.is_error, text.is_error) == (True, False)
