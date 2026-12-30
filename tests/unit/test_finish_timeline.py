"""roughcut finish on a fake Resolve: a copy with zooms, music and subtitles, and the user's own timeline as it was."""

import random
from copy import copy
from pathlib import Path

import pytest
from fakes import FakeClip, FakeItem, FakeResolve, FakeTimeline
from test_director import LINES, Desk
from test_library import write_beeps
from test_music import play
from test_subtitles import spoken, write

from roughcut import cli
from roughcut.config import load_project
from roughcut.diff.final_cut import make_final_cut
from roughcut.errors import BuildError, ConfigError, PlanError
from roughcut.plan.music import Tune
from roughcut.plan.zooms import View
from roughcut.resolve.finish_timeline import edited_timeline, finish_timeline
from roughcut.resolve.read_timeline import read_pieces
from roughcut.schemas.edit_plan import Zoom

ORIGIN = 216000
TUNES = {name: Tune(Path(f"C:/Lib/Music/{name}.mp3"), 0.0, 100.0, -10.0) for name in ("a", "b")}
PLAIN = {
    "ZoomX": 1.0, "ZoomY": 1.0, "Pan": 0.0, "Tilt": 0.0, "CropLeft": 0.0, "CropRight": 0.0, "CropTop": 0.0, "CropBottom": 0.0,
    "RotationAngle": 0.0, "Pitch": 0.0, "Yaw": 0.0, "FlipX": False, "FlipY": False, "Opacity": 100.0, "CompositeMode": 0,
}  # an untouched clip in Resolve 21.2.2
CORNER = View(2.0, (1.0, 1.0))


class Tool:
    """A Fusion tool that remembers what was set."""

    def __init__(self, kind: str):
        self.kind, self.inputs, self.sources, self.moving = kind, {}, {}, {}

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)
        return Movement(self, name)

    def SetInput(self, name, value):
        self.inputs[name] = value

    def GetInput(self, name):
        return self.inputs.get(name)

    def ConnectInput(self, name, source):
        self.sources[name] = source
        return True


class Movement:
    def __init__(self, tool: Tool, name: str):
        self.tool, self.name = tool, name

    def SetExpression(self, expression):
        self.tool.moving[self.name] = expression


class Composition:
    def __init__(self, *kinds: str):
        self.tools = [Tool(kind) for kind in kinds]

    def AddTool(self, kind):
        self.tools.append(Tool(kind))
        return self.tools[-1]

    def GetToolList(self, _selected, kind):
        return dict(enumerate((tool for tool in self.tools if tool.kind == kind), start=1))


class Item(FakeItem):
    """An item with a picture that can be moved and colored, or with a sound that can fade."""

    def __init__(self, *place, fusion: int = 0, color: str = "user", **what):
        self.properties = PLAIN | what.pop("properties", {})
        self.fusion, self.color, self.fades, self.composition = fusion, color, None, None
        super().__init__(*place, **what)

    def GetProperties(self):
        return dict(self.properties)

    def SetProperties(self, values):
        self.properties |= values
        return True

    def GetFusionCompCount(self):
        return self.fusion

    def AddFusionComp(self):
        self.fusion, self.composition = self.fusion + 1, Composition("MediaIn", "MediaOut")
        return self.composition

    def SetClipEnabled(self, enabled):
        self.enabled = enabled
        return True

    def SetFades(self, fades):
        self.fades = fades["FadeIn"], fades["FadeOut"]
        return True

    def CopyGrades(self, items):
        for item in items:
            item.color = self.color
        return True


class Title(Item):
    """A Text+ title."""

    def __init__(self, timeline, start: int):
        super().__init__(start, start + 300, kind="title")
        self.timeline, self.composition = timeline, Composition("TextPlus", "MediaOut")
        self.inputs = self.composition.tools[0].inputs

    def SetPosition(self, target):
        tracks, length = self.timeline.tracks["video"], self.end - self.start
        for items in tracks.values():
            if self in items:
                items.remove(self)
        tracks[target["trackIndex"]].append(self)
        self.start, self.end = target["startFrame"], target["startFrame"] + length
        return True

    def SetEnd(self, end):
        self.end = end
        return True

    def GetTrackTypeAndIndex(self):
        return ["video", next(number for number, items in self.timeline.tracks["video"].items() if self in items)]

    def GetFusionCompByIndex(self, _number):
        return self.composition


class Timeline(FakeTimeline):
    def __init__(self, resolve, name: str, size=("1920", "1080")):
        super().__init__(name, "60")
        self.resolve = resolve
        self.settings |= {"timelineResolutionWidth": size[0], "timelineResolutionHeight": size[1]}
        self.names, self.locked, self.off, self.marks = ["Video 1"], set(), set(), {}
        self.audio = [{"name": "Backup mix", "locked": False, "enabled": True}]
        self.playhead = ORIGIN

    def GetStartTimecode(self):
        return "01:00:00:00"

    def SetCurrentTimecode(self, timecode):
        hours, minutes, seconds, frames = map(int, timecode.split(":"))
        self.playhead = ((hours * 60 + minutes) * 60 + seconds) * 60 + frames
        return True

    def InsertFusionTitleIntoTimeline(self, _name):
        """Like in the Edit page, everything behind the playhead makes room."""
        if self.resolve.page != "edit" or self.locked or any(track["locked"] for track in self.audio):
            return None
        for item in (item for tracks in self.tracks.values() for items in tracks.values() for item in items):
            if item.end > self.playhead:
                item.start, item.end = item.start + 300, item.end + 300
        title = self.resolve.placed(Title(self, self.playhead))
        self.tracks["video"][1].append(title)
        return title

    def DuplicateTimeline(self, name):
        twin = Timeline(self.resolve, name)
        twin.settings = dict(self.settings)
        twin.tracks = {kind: {number: [copy(item) for item in items] for number, items in tracks.items()} for kind, tracks in self.tracks.items()}
        for item in (item for tracks in twin.tracks.values() for items in tracks.values() for item in items):
            item.properties = dict(item.properties)
        twin.names, twin.locked, twin.off, twin.marks = list(self.names), set(self.locked), set(self.off), dict(self.marks)
        twin.audio = [dict(track) for track in self.audio]
        self.resolve.timelines.append(twin)
        return twin

    def GetMarkers(self):
        return {frame: {"customData": key} for frame, key in self.marks.items()}

    def DeleteMarkerByCustomData(self, key):
        self.marks = {frame: mark for frame, mark in self.marks.items() if mark != key}
        return True

    def AddTrack(self, kind, _layout=None):
        if kind == "audio":
            self.audio.append({"name": f"Audio {len(self.audio) + 1}", "locked": False, "enabled": True})
        else:
            self.names.append(f"Video {len(self.names) + 1}")
        return super().AddTrack(kind, _layout)

    def GetTrackName(self, kind, number):
        return self.audio[number - 1]["name"] if kind == "audio" else self.names[number - 1]

    def SetTrackName(self, kind, number, name):
        if kind == "audio":
            self.audio[number - 1]["name"] = name
        else:
            self.names[number - 1] = name
        return True

    def GetIsTrackEnabled(self, kind, number):
        return self.audio[number - 1]["enabled"] if kind == "audio" else number not in self.off

    def SetTrackEnable(self, kind, number, enabled):
        if kind == "audio":
            self.audio[number - 1]["enabled"] = enabled
        else:
            (self.off.discard if enabled else self.off.add)(number)
        return True

    def GetIsTrackLocked(self, kind, number):
        return self.audio[number - 1]["locked"] if kind == "audio" else number in self.locked

    def SetTrackLock(self, kind, number, locked):
        if kind == "audio":
            self.audio[number - 1]["locked"] = locked
        else:
            (self.locked.add if locked else self.locked.discard)(number)
        return True

    def MoveItems(self, items, target, _linked):
        source = next(number for number, held in self.tracks["video"].items() if held and held[0] is items[0])
        if source in self.locked or target["trackIndex"] in self.locked:
            return False
        self.tracks["video"][source] = []
        self.tracks["video"][target["trackIndex"]] = list(items)
        return True

    def state(self) -> tuple:
        video = [[(item.start, item.end, item.source_start, item.properties, item.color) for item in items] for items in self.tracks["video"].values()]
        audio = [[(item.start, item.end, item.properties, item.fades, item.enabled) for item in items] for items in self.tracks["audio"].values()]
        return self.name, video, list(self.names), set(self.locked), set(self.off), dict(self.marks), audio, [dict(track) for track in self.audio]


class Resolve(FakeResolve):
    """Places zooms and music on the track that was asked for."""

    placed = staticmethod(lambda item: item)  # a test can damage the result here
    page = "color"
    fonts = {"Open Sans": {"Regular": "", "ExtraBold": ""}}

    def OpenPage(self, page):
        self.page = page
        return True

    def Fusion(self):
        return self

    @property
    def FontManager(self):
        return self

    def GetFontList(self):
        return self.fonts

    def _append_sound(self, timeline, span):
        if timeline.GetIsTrackLocked("audio", span["trackIndex"]):
            raise AssertionError("the track is locked")
        sound, track = super()._append_sound(timeline, span), timeline.tracks["audio"][span["trackIndex"]]
        track[-1] = made = self.placed(Item(
            sound.start, sound.end, span["startFrame"], span["endFrame"], clip=sound.clip, kind="audio", properties={"AudioVolume": 0.0},
        ))
        track.sort(key=lambda item: item.start)
        return made

    def AppendToTimeline(self, spans):
        if spans[0]["mediaType"] == 2:
            return super().AppendToTimeline(spans)
        made = []
        for span in spans:
            length = round((span["endFrame"] - span["startFrame"]) * 60 / float(span["mediaPoolItem"].GetClipProperty("FPS")))
            item = Item(span["recordFrame"], span["recordFrame"] + length, span["startFrame"], span["endFrame"], clip=span["mediaPoolItem"], color="none")
            made.append(self.placed(item))
            self.current.tracks["video"][span["trackIndex"]].append(made[-1])
        return made


def zoom(number: int, start: float, end: float) -> Zoom:
    return Zoom(id=f"rec01_seg_{number:04d}", size="medium", recording="rec01", start=start, end=end, at=start)


@pytest.fixture
def recording(new_recording):
    return new_recording(1, frames=6000)


@pytest.fixture
def resolve() -> Resolve:
    return Resolve()


@pytest.fixture
def edit(resolve, recording):
    """The user's timeline. Each track is a list of (start, end, source start, options)."""
    def make(*tracks, zooms=(), fps="60", size=("1920", "1080")) -> Timeline:
        timeline = Timeline(resolve, "cut v001", size)
        clip = FakeClip(str(recording.path), fps)
        for number, items in enumerate(tracks, start=1):
            if number > 1:
                timeline.AddTrack("video")
            for start, end, first, *options in items:
                what = {"clip": clip} | (options[0] if options else {})
                last = first + end - start
                source = (last - 1, first - 1) if what.get("speed", 100) < 0 else (first, last)
                timeline.tracks["video"][number].append(Item(ORIGIN + start, ORIGIN + end, *source, **what))
        timeline.marks = {round(item.start * 60): item.key for item in zooms}
        resolve.timelines, resolve.current = [timeline], timeline
        return timeline

    return make


@pytest.fixture
def finish(resolve, recording, tmp_path):
    def run(timeline, *zooms, view=CORNER, music=(), tunes=TUNES, subtitles=()):
        return finish_timeline(resolve, "My Video", timeline, [(item, view) for item in zooms], [recording], tmp_path / "backups", music, tunes, subtitles)

    return run


def on_track(timeline, name: str) -> list[tuple[int, int, int]]:
    items = timeline.tracks["video"][timeline.names.index(name) + 1]
    return [(item.start - ORIGIN, item.end - ORIGIN, item.source_start) for item in items]


TITLE = {"clip": None, "kind": "title"}


def test_copy_gets_the_zooms_and_the_original_stays(resolve, edit, finish, tmp_path):
    wanted = [zoom(1, 1, 3), zoom(2, 6, 7)]
    original = edit([(0, 300, 0), (300, 900, 300)], [], [(100, 200, 0, TITLE)], zooms=wanted)
    original.marks[5] = "rec01_seg_0009"
    original.names[1:] = ["Memes", "Titles"]
    original.locked, original.off = {3}, {2}
    before = original.state()
    result = finish(original, *wanted)
    made = resolve.current
    assert (result.timeline, result.zooms, result.skipped, made.name) == ("cut v001 finished", 2, [], "cut v001 finished")
    assert original.state() == before
    assert made.names == ["Video 1", "Zooms", "Memes", "Titles"]
    assert (made.locked, made.off, made.marks) == ({4}, {3}, {5: "rec01_seg_0009"})
    assert on_track(made, "Zooms") == [(60, 180, 60), (360, 420, 360)]
    assert on_track(made, "Titles") == [(100, 200, 0)]
    first = made.tracks["video"][2][0]
    assert first.color == "user"
    assert {name: first.properties[name] for name in ("ZoomX", "ZoomY", "Pan", "Tilt")} == {"ZoomX": 2.0, "ZoomY": 2.0, "Pan": -960.0, "Tilt": 540.0}
    assert len(list((tmp_path / "backups").glob("*.drp"))) == 1


def test_zooms_do_not_change_the_labels(resolve, edit, finish, recording):
    wanted = [zoom(1, 1, 3), zoom(2, 4, 7)]
    original = edit([(0, 300, 0), (300, 900, 330)], zooms=wanted)
    finish(original, *wanted)
    labels = [make_final_cut(read_pieces(timeline), "my-video", [recording], {}) for timeline in (original, resolve.current)]
    assert [(final.kept, final.shown, final.repeated, final.mic_only) for final in labels][1:] == [
        (labels[0].kept, labels[0].shown, labels[0].repeated, labels[0].mic_only),
    ]


@pytest.mark.parametrize(("changes", "reason"), [
    ({"speed": 200.0}, "changed the speed"),
    ({"fusion": 1}, "Fusion effect"),
    ({"properties": {"ZoomX": 1.2, "ZoomY": 1.2}}, "already zoomed"),
    ({"properties": {"Pan": -40.0}}, "already zoomed"),
    ({"properties": {"CropLeft": 200.0}}, "already zoomed"),
    ({"properties": {"RotationAngle": 5.0}}, "already"),
    ({"properties": {"FlipX": True}}, "already"),
    ({"properties": {"FlipY": True}}, "already"),
    ({"properties": {"Pitch": 0.2}}, "already"),
    ({"properties": {"Yaw": -0.2}}, "already"),
    ({"properties": {"Opacity": 40.0}}, "already"),
    ({"properties": {"CompositeMode": 4}}, "already"),
])
def test_footage_the_user_changed_is_left_alone(resolve, edit, finish, changes, reason):
    original = edit([(0, 300, 0, changes)], zooms=[zoom(1, 1, 3)])
    before = original.state()
    result = finish(original, zoom(1, 1, 3))
    assert (result.timeline, result.zooms) == (None, 0)
    assert [(item.key, reason in why) for item, why in result.skipped] == [("rec01_seg_0001@1.000", True)]
    assert (resolve.timelines, resolve.current, original.state()) == ([original], original, before)


@pytest.mark.parametrize(("tracks", "is_gone"), [
    pytest.param([[(0, 300, 3000)]], True, id="deleted"),
    pytest.param([[(0, 300, 0, {"speed": -100.0})]], False, id="reversed"),
    pytest.param([[(0, 300, 60, {"speed": 0.0})]], False, id="freeze frame"),
    pytest.param([[(0, 300, 0)], [(0, 300, 3000)]], False, id="covered by other footage"),
])
def test_only_deleted_footage_is_called_gone(edit, finish, tracks, is_gone):
    result = finish(edit(*tracks), zoom(1, 1, 3))
    assert result.timeline is None
    assert ("not on the timeline any more" in result.skipped[0][1]) == is_gone


def test_too_little_footage_left(edit, finish):
    assert "less than half a second" in finish(edit([(0, 80, 0)]), zoom(1, 1, 3)).skipped[0][1]


@pytest.mark.parametrize("move", ["title", "picture"])
def test_overlay_below_other_footage_does_not_hide_the_zoom(resolve, edit, finish, move):
    """A small picture on a middle track lies in front of the footage, it does not replace it."""
    what = TITLE if move == "title" else {"clip": FakeClip("C:/lib/png/face.png", "60")}
    original = edit([(0, 600, 0)], [(100, 130, 0, what)], [(500, 600, 3000)])
    finish(original, zoom(1, 1, 3))
    assert on_track(resolve.current, "Zooms") == [(60, 180, 60)]


def test_inner_zoom_that_is_too_short_leaves_no_hole(resolve, edit, finish):
    """Only 0.4 s of the inner zoom are left after the trim, so the zoom around it goes on."""
    outer, inner = zoom(1, 1, 9), zoom(2, 3, 5)
    result = finish(edit([(0, 204, 0)], zooms=[outer, inner]), outer, inner)
    assert [item.id for item, _ in result.skipped] == [inner.id]
    assert on_track(resolve.current, "Zooms") == [(60, 204, 60)]


def test_zoom_replaced_by_another_zoom_gets_the_right_reason(resolve, edit, finish):
    """Medium on a block and large on all of its words: the block only starts a little earlier."""
    block, words = zoom(1, 1, 3), zoom(2, 1.15, 3)
    result = finish(edit([(0, 600, 0)], zooms=[block, words]), block, words)
    assert on_track(resolve.current, "Zooms") == [(60, 180, 60)]
    assert [item.id for item, _ in result.skipped] == [block.id]
    assert "clips cover" not in result.skipped[0][1] and "zoom" in result.skipped[0][1]


@pytest.mark.parametrize(("pieces", "zooms", "placed", "refused"), [
    pytest.param([(0, 204, 0)], [(1, 9), (2, 8), (3, 5)], [(60, 120, 60), (120, 204, 120)], [3], id="three deep, innermost too short"),
    pytest.param([(0, 300, 0)], [(1, 9), (2, 6), (2.35, 5)], [(60, 141, 60), (141, 300, 141)], [2], id="three deep, middle too short"),
    pytest.param([(0, 111, 0), (111, 600, 156)], [(1, 3), (1.4, 2.6)], [(60, 111, 60), (111, 135, 156)], [2], id="outer is short on both sides"),
    pytest.param([(0, 174, 0)], [(1, 3), (2.5, 5)], [(60, 174, 60)], [2], id="overlapping, second too short"),
    pytest.param([(0, 84, 0)], [(1, 3), (1.2, 3)], [], [1, 2], id="both too short"),
    pytest.param([(0, 180, 0), (180, 300, 180, {"speed": 200.0}), (300, 600, 420)], [(1, 9), (3, 5)], [(60, 180, 60), (300, 420, 420)], [2], id="inner one on a faster clip"),
])
def test_zooms_inside_each_other(resolve, edit, finish, pieces, zooms, placed, refused):
    wanted = [zoom(number, *times) for number, times in enumerate(zooms, start=1)]
    result = finish(edit(pieces, zooms=wanted), *wanted)
    assert [int(item.id[-4:]) for item, _ in result.skipped] == refused
    assert (on_track(resolve.current, "Zooms") if result.timeline else []) == placed


def test_random_edits_leave_no_hole_in_a_zoom(resolve, edit, finish):
    """Every zoom is either listed or carried out, and a frame that a carried out zoom asks for is always zoomed."""
    dice = random.Random(11)
    for _ in range(150):
        pieces, position, source = [], 0, 0
        for _ in range(dice.randint(1, 6)):
            length = dice.randint(20, 400)
            pieces.append((position, position + length, source))
            position, source = position + length, source + length + dice.choice([0, 0, 30, 200])
        starts = sorted(dice.sample(range(0, 120), dice.randint(1, 5)))
        wanted = [zoom(number, start / 10, start / 10 + dice.randint(5, 60) / 10) for number, start in enumerate(starts, start=1)]
        original = edit(pieces, zooms=wanted)
        result = finish(original, *wanted)
        listed = {item.key for item, _ in result.skipped}
        assert result.zooms + len(listed) == len(wanted)
        zoomed = set()
        for start, end, _ in on_track(resolve.current, "Zooms") if result.timeline else []:
            assert zoomed.isdisjoint(range(start, end))
            zoomed.update(range(start, end))
        for item in wanted:
            for start, end, first in pieces if item.key not in listed else ():
                left, right = max(start, start + round(item.start * 60) - first), min(end, start + round(item.end * 60) - first)
                if right - left >= 18:  # less than that past a cut is left out on purpose
                    assert zoomed.issuperset(range(left, right)), (pieces, wanted)


def test_shape_only_matters_for_recordings_with_zooms(resolve, edit, recording, new_recording, tmp_path):
    vertical = new_recording(2).model_copy(update={"width": 1080, "height": 1920})
    result = finish_timeline(resolve, "My Video", edit([(0, 600, 0)]), [(zoom(1, 1, 3), CORNER)], [recording, vertical], tmp_path)
    assert result.zooms == 1


def broken_append(resolve):
    resolve.AppendToTimeline = lambda spans: []


def shifted_result(resolve):
    def shift(item):
        item.start += 1
        return item

    resolve.placed = shift


def ignored_zoom(resolve):
    def freeze(item):
        item.SetProperties = lambda values: False
        return item

    resolve.placed = freeze


def stop_by_the_user(resolve):
    def stop(_item):
        raise KeyboardInterrupt

    resolve.placed = stop


@pytest.mark.parametrize(("damage", "error"), [
    (broken_append, BuildError), (shifted_result, BuildError), (ignored_zoom, BuildError), (stop_by_the_user, KeyboardInterrupt),
])
def test_failure_removes_the_copy_and_reopens_the_original(resolve, edit, finish, damage, error):
    original = edit([(0, 600, 0)], [(100, 200, 0, TITLE)])
    before = original.state()
    damage(resolve)
    with pytest.raises(error):
        finish(original, zoom(1, 1, 3))
    assert (resolve.timelines, resolve.current, original.state()) == ([original], original, before)


def test_vertical_timeline_is_refused_before_anything_happens(resolve, edit, finish):
    original = edit([(0, 600, 0)], size=("1080", "1920"))
    with pytest.raises(BuildError, match="another shape"):
        finish(original, zoom(1, 1, 3))
    assert (resolve.timelines, resolve.log) == ([original], [])


def test_twice_from_the_original_and_not_from_the_result(resolve, edit, finish):
    original = edit([(0, 600, 0)], zooms=[zoom(1, 1, 3)])
    finish(original, zoom(1, 1, 3))
    with pytest.raises(BuildError, match="already has a track with zooms"):
        edited_timeline(resolve, "My Video")
    resolve.current = original
    assert finish(edited_timeline(resolve, "My Video"), zoom(1, 1, 3)).timeline == "cut v001 finished (2)"


@pytest.fixture
def desk(tmp_path, new_recording, resolve, monkeypatch):
    desk = Desk(tmp_path, new_recording)
    desk.ingest((LINES, 100))
    desk.ask("get_chunk_index")
    monkeypatch.setattr(cli, "connect", lambda: resolve)
    # The recordings of this desk have no files behind them.
    monkeypatch.setattr("roughcut.video.probe_recording", lambda path, name: next(
        item.recording for item in desk.video.load_index().recordings if item.recording.id == name
    ))
    return desk


def open_edit(resolve, desk, version: int, *items, keys: int | None = None) -> Timeline:
    """A timeline built from this plan, with the markers of the first zooms."""
    plan = desk.plan(version)
    timeline = Timeline(resolve, f"my-video edit_plan_v{version:03d}")
    clip = FakeClip(str(plan.recordings[0].path), "60")
    timeline.tracks["video"][1] = [Item(ORIGIN + start, ORIGIN + end, first, first + end - start, **({"clip": clip} | more)) for start, end, first, more in items]
    timeline.marks = {number: item.key for number, item in enumerate(plan.zooms[:keys])}
    resolve.timelines, resolve.current = [timeline], timeline
    return timeline


def set_webcam(desk, value: str) -> None:
    desk.project.write_text(f"{desk.project.read_text(encoding='utf-8')}webcam: {value}\n", encoding="utf-8")


ZOOMS = [{"id": "rec01_seg_0001", "size": "medium"}, {"id": "rec01_seg_0002", "size": "detail", "box": [40, 40, 60, 60]}]


def test_command_leaves_out_zooms_without_a_marker(desk, resolve, capsys):
    desk.patch(1, zooms=ZOOMS)
    set_webcam(desk, "[75, 75, 100, 100]")
    open_edit(resolve, desk, 2, (0, 900, 0, {}), keys=1)
    cli.finish(desk.video)
    said = capsys.readouterr().out
    assert "1 zooms are left out, because their markers are gone" in said and "with 1 zooms" in said
    assert len(resolve.current.tracks["video"][2]) == 1


def test_command_when_every_marker_is_gone(desk, resolve):
    desk.patch(1, zooms=ZOOMS)
    timeline = open_edit(resolve, desk, 2, (0, 900, 0, {}), keys=0)
    cli.finish(desk.video)
    assert (resolve.timelines, resolve.log) == ([timeline], [])


def test_command_with_an_old_plan(desk, resolve):
    """Its zoom is only an idea, without exact instructions."""
    desk.patch(1, markers=[{"id": "rec01_seg_0001", "kind": "zoom", "note": "his face"}])
    timeline = open_edit(resolve, desk, 2, (0, 900, 0, {}))
    timeline.marks = {60: "rec01_seg_0001"}
    with pytest.raises(PlanError, match="no zooms, music or subtitles with exact instructions"):
        cli.finish(desk.video)
    assert (resolve.timelines, resolve.log) == ([timeline], [])


def test_command_asks_for_the_webcam_only_when_it_is_needed(desk, resolve, monkeypatch):
    desk.patch(1, zooms=ZOOMS)
    timeline = open_edit(resolve, desk, 2, (0, 900, 0, {}))
    monkeypatch.setattr("roughcut.media.webcam.find_webcam", lambda recordings: None)
    with pytest.raises(ConfigError, match="webcam was not found"):
        cli.finish(desk.video)
    assert (resolve.timelines, resolve.log) == ([timeline], [])
    timeline.marks = {0: desk.plan(2).zooms[1].key}
    cli.finish(desk.video)
    assert len(resolve.current.tracks["video"][2]) == 1


def test_command_only_says_the_marker_is_still_there_when_it_is(desk, resolve, capsys):
    """The clip was split and one half made faster, so only a part of the zoom is carried out."""
    desk.patch(1, zooms=[{"id": "rec01_seg_0002", "size": "detail", "box": [40, 40, 60, 60]}])
    open_edit(resolve, desk, 2, (0, 750, 0, {}), (750, 900, 750, {"speed": 150.0}))
    cli.finish(desk.video)
    said = capsys.readouterr().out
    assert "with 1 zooms" in said and "a part of it was left out" in said
    listed = said.partition("markers are still there")[2]
    assert ("rec01_seg_0002" in listed) == bool(resolve.current.marks)
    assert "you changed the speed there" in said


def test_command_with_a_webcam_that_is_already_large(desk, resolve, capsys):
    desk.patch(1, zooms=ZOOMS[:1])
    set_webcam(desk, "[0, 0, 60, 60]")
    timeline = open_edit(resolve, desk, 2, (0, 900, 0, {}))
    cli.finish(desk.video)
    assert "the webcam already has that size" in capsys.readouterr().out
    assert (resolve.timelines, resolve.current) == ([timeline], timeline)
    assert load_project(desk.project).webcam == [0, 0, 60, 60]


def with_music_track(timeline, *items: tuple[int, int], **settings) -> Timeline:
    """The tracks of a rough cut, with what the user has put on the music track."""
    for name in ("Mic", "Game", "SFX", "Music"):
        timeline.AddTrack("audio", "stereo")
        timeline.SetTrackName("audio", timeline.GetTrackCount("audio"), name)
    timeline.audio[-1] |= settings
    clip = FakeClip("C:/Lib/Music/own.mp3", "60")
    timeline.tracks["audio"][5] = [Item(ORIGIN + start, ORIGIN + end, 0, end - start, clip=clip, kind="audio") for start, end in items]
    return timeline


def heard(timeline, track: int = 5) -> list[tuple]:
    """Start, end, first source frame, gain and fades."""
    return [
        (item.start - ORIGIN, item.end - ORIGIN, item.source_start, item.properties.get("AudioVolume"), item.fades)
        for item in timeline.tracks["audio"][track]
    ]


LONG = [(0, 6000, 0)]


def test_copy_gets_the_music_and_the_original_stays(resolve, edit, finish):
    wanted = [play("a", 10, 30), play("b", 30, 60, level=-20.0, stop="cut")]
    original = with_music_track(edit(LONG, zooms=[zoom(1, 1, 3), *wanted]), (4000, 4200), locked=True)
    before = original.state()
    result = finish(original, zoom(1, 1, 3), music=wanted)
    made = resolve.current
    assert (result.timeline, result.zooms, result.music, result.skipped, result.partial) == ("cut v001 finished", 1, 2, [], [])
    assert original.state() == before
    assert heard(made) == [(600, 1800, 0, -15.0, (10, 10)), (1800, 3600, 0, -10.0, (10, 3)), (4000, 4200, 0, None, None)]
    assert made.audio[4] == {"name": "Music", "locked": True, "enabled": True}
    assert (made.marks, made.names) == ({}, ["Video 1", "Zooms"])


def test_music_without_a_track_for_it(resolve, edit, finish):
    result = finish(edit(LONG), music=[play("a", 10, 30)])
    made = resolve.current
    assert (result.zooms, result.music, made.names) == (0, 1, ["Video 1"])
    assert ([track["name"] for track in made.audio], len(heard(made, 2))) == (["Backup mix", "Music"], 1)


def test_nothing_to_place_leaves_no_copy(resolve, edit, finish):
    original = with_music_track(edit(LONG), (0, 6000))
    result = finish(original, music=[play("a", 10, 30), play("gone", 40, 60)])
    assert (result.timeline, result.music, len(result.skipped)) == (None, 0, 2)
    assert (resolve.timelines, resolve.current) == ([original], original)


@pytest.mark.parametrize(("pieces", "placed"), [
    pytest.param([(0, 3000, 0, {"speed": 200.0})], [(300, 900)], id="twice as fast"),
    pytest.param([(0, 6000, 0, {"speed": 50.0})], [(1200, 3600)], id="half as fast"),
    pytest.param([(0, 6000, 0, {"speed": -100.0})], [], id="reversed"),
    pytest.param([(0, 6000, 0, {"kind": "video", "enabled": False})], [], id="disabled"),
])
def test_music_under_footage_with_another_speed(resolve, edit, finish, pieces, placed):
    finish(with_music_track(edit(pieces)), music=[play("a", 10, 30)])
    assert [part[:2] for part in heard(resolve.current)] == placed


def test_music_plays_under_covered_footage_and_under_sound_alone(resolve, edit, finish, recording):
    """A meme covers the first part, and of the second only the sound is left."""
    original = with_music_track(edit([(0, 1200, 0)], [(600, 1200, 0, {"clip": FakeClip("C:/meme.mp4", "60")})]))
    original.tracks["audio"][2] = [Item(ORIGIN + 1200, ORIGIN + 1800, 1200, 1800, clip=FakeClip(str(recording.path), "60"), kind="audio")]
    finish(original, music=[play("a", 10, 30)])
    assert [part[:2] for part in heard(resolve.current)] == [(600, 1800)]


@pytest.mark.parametrize("rate", ["60", "24", "30", "59.94"])
def test_joined_pieces_have_no_hole_at_any_project_rate(resolve, edit, finish, rate):
    """Sounds count frames at the rate of the project. A hole of one frame can be heard as a click."""
    resolve.fps = {"a.mp3": rate}
    finish(with_music_track(edit(LONG)), music=[play("a", 10, 30.05), play("a", 30.05, 50.05), play("a", 50.05, 60)])
    placed = heard(resolve.current)
    assert (placed[0][0], placed[-1][1]) == (600, pytest.approx(3600, abs=3))
    for before, after in zip(placed, placed[1:]):
        assert before[1] == after[0]


def test_three_joined_pieces_are_one_clip_with_three_markers(resolve, edit, finish):
    """The last one stops abruptly. The next piece of the same file has another level, so it is a clip of its own."""
    wanted = [play("a", 10, 20), play("a", 20, 30), play("a", 30, 40, stop="cut"), play("a", 40, 50, level=-20.0)]
    result = finish(with_music_track(edit(LONG, zooms=wanted)), music=wanted)
    assert heard(resolve.current) == [(600, 2400, 0, -15.0, (10, 3)), (2400, 3000, 1800, -10.0, (10, 10))]
    assert (result.music, resolve.current.marks) == (4, {})


@pytest.mark.parametrize("own", [[], [(4000, 4200), (4500, 4600)]])
def test_music_track_that_was_turned_off(resolve, edit, finish, own):
    """The new music can be heard, and what the user has silenced stays silent."""
    original = with_music_track(edit(LONG), *own, enabled=False, locked=True)
    before = original.state()
    finish(original, music=[play("a", 10, 30)])
    made = resolve.current
    assert made.audio[4] == {"name": "Music", "locked": True, "enabled": True}
    assert [item.enabled for item in made.tracks["audio"][5]] == [True, *(False for _ in own)]
    assert original.state() == before


def test_own_clips_that_cannot_be_turned_off(resolve, edit, finish):
    original = with_music_track(edit(LONG), (4000, 4200), enabled=False)
    original.tracks["audio"][5][0].SetClipEnabled = lambda enabled: False
    with pytest.raises(BuildError, match="your own clips"):
        finish(original, music=[play("a", 10, 30)])
    assert (resolve.timelines, resolve.current) == ([original], original)


def test_second_track_named_music_is_left_alone(resolve, edit, finish):
    original = with_music_track(edit(LONG))
    original.AddTrack("audio", "stereo")
    original.SetTrackName("audio", 6, "Music")
    finish(original, music=[play("a", 10, 30)])
    assert (len(heard(resolve.current)), heard(resolve.current, 6)) == (1, [])


def test_music_under_footage_in_a_compound_clip(resolve, edit, finish, recording):
    """The compound clip shows the recording from 5 s on."""
    inside = Timeline(resolve, "inside")
    inside.tracks["video"][1] = [Item(ORIGIN, ORIGIN + 6000, 300, 6300, clip=FakeClip(str(recording.path), "60"))]
    original = with_music_track(edit([]))
    original.tracks["video"][1] = [Item(ORIGIN, ORIGIN + 6000, 0, 6000, clip=FakeClip("", "60"), compound=inside)]
    finish(original, music=[play("a", 10, 30)])
    assert [part[:2] for part in heard(resolve.current)] == [(300, 1500)]


def ignored_volume(resolve):
    def freeze(item):
        item.SetProperties = lambda values: False
        return item

    resolve.placed = freeze


def refused_fades(resolve):
    def refuse(item):
        item.SetFades = lambda fades: False
        return item

    resolve.placed = refuse


@pytest.mark.parametrize("damage", [broken_append, shifted_result, ignored_volume, refused_fades])
def test_failure_while_placing_music_removes_the_copy(resolve, edit, finish, damage):
    original = with_music_track(edit(LONG), (4000, 4200), locked=True)
    before = original.state()
    damage(resolve)
    with pytest.raises(BuildError):
        finish(original, music=[play("a", 10, 30)])
    assert (resolve.timelines, resolve.current, original.state()) == ([original], original, before)


def test_command_with_music_only(desk, resolve, capsys):
    """No webcam is needed. A quiet file is raised, a deleted one is named and keeps its marker."""
    folder = desk.folder / "lib" / "music"
    folder.mkdir(parents=True)
    for name in ("calm.wav", "gone.wav", "turned down.wav"):
        write_beeps(folder / name, (20, 0.05))
    desk.patch(1, music=[
        {"id": f"rec01_seg_000{number}", "to": "rec01_seg_0003", "file": file, "seconds": later}
        for number, file, later in ((1, "calm.wav", 0), (2, "gone.wav", 0), (2, "turned down.wav", 5))
    ])
    (folder / "gone.wav").unlink()
    timeline = with_music_track(open_edit(resolve, desk, 2, (0, 5400, 0, {})))
    timeline.marks = {number: item.key for number, item in enumerate(desk.plan(2).music[:2])}
    cli.finish(desk.video)
    said = capsys.readouterr().out
    assert "1 pieces of music are left out, because their markers are gone" in said and "0 zooms, 1 pieces of music and 0 subtitles" in said
    assert "gone.wav on rec01_seg_0002" in said.partition("markers are still there")[2]
    assert list(resolve.current.marks.values()) == [desk.plan(2).music[1].key]
    assert heard(resolve.current)[0][3] == pytest.approx(1.0, abs=0.3)


def written(timeline) -> list[tuple[int, int, str]]:
    """What is on the top video track."""
    items = timeline.tracks["video"][len(timeline.names)]
    return [(item.start - ORIGIN, item.end - ORIGIN, item.inputs["StyledText"]) for item in items]


def test_copy_gets_the_subtitles_and_the_original_stays(resolve, edit, finish):
    """Together with a zoom and music, and with locked tracks and a title of the user."""
    lines, tune = [write(spoken(1, 2), spoken(2, 2)), write(spoken(50))], play("a", 10, 30)
    original = with_music_track(edit(LONG, [(100, 200, 0, TITLE)], zooms=[zoom(1, 1, 3), tune, *lines]), locked=True)
    original.locked = {1, 2}
    before = original.state()
    result = finish(original, zoom(1, 1, 3), music=[tune], subtitles=lines)
    made = resolve.current
    assert (result.zooms, result.music, result.subtitles, result.skipped, result.partial) == (1, 1, 2, [], [])
    assert original.state() == before
    assert made.names == ["Video 1", "Zooms", "Video 2", "Subtitles"]
    assert written(made) == [(60, 120, "0"), (120, 180, "1"), (3000, 3120, "0")]
    assert (on_track(made, "Video 1"), on_track(made, "Video 2")) == ([(0, 6000, 0)], [(100, 200, 0)])
    assert (made.locked, made.audio[4]["locked"], made.marks, made.playhead) == ({1, 3}, True, {}, ORIGIN)


def test_subtitles_do_not_change_the_labels(resolve, edit, finish, recording):
    original = edit([(0, 300, 0), (300, 900, 330)])
    finish(original, subtitles=[write(spoken(1))])
    labels = [make_final_cut(read_pieces(timeline), "my-video", [recording], {}) for timeline in (original, resolve.current)]
    assert (labels[0].kept, labels[0].shown) == (labels[1].kept, labels[1].shown)


@pytest.mark.parametrize(("settings", "placed"), [
    pytest.param({}, [(120, 240, "0")], id="mic 1 s later than the picture"),
    pytest.param({"enabled": False}, [(60, 180, "0")], id="mic track turned off"),
    pytest.param({"kind": "sfx"}, [(60, 180, "0")], id="no mic"),
])
def test_subtitles_follow_the_mic(resolve, edit, finish, recording, settings, placed):
    original = with_music_track(edit([(0, 600, 0)]))
    if "enabled" in settings:
        original.audio[1]["enabled"] = False
    number = None if "kind" in settings else 2
    original.tracks["audio"][2] = [Item(ORIGIN + 60, ORIGIN + 660, 0, 600, clip=FakeClip(str(recording.path), "60"), kind="audio", audio_track=number)]
    finish(original, subtitles=[write(spoken(1))])
    assert written(resolve.current) == placed


@pytest.mark.parametrize("turn", [90, 100, 130])
def test_sound_cut_at_another_moment_than_the_picture(resolve, edit, finish, recording, turn):
    """Without a mic track, the picture and the mix both count. 10 frames of silence are removed, the mix changes over at turn."""
    clip = FakeClip(str(recording.path), "60")
    original = edit([(0, 100, 0), (100, 600, 110)])
    original.tracks["audio"][1] = [
        Item(ORIGIN + start, ORIGIN + end, first, first + end - start, clip=clip, kind="audio", audio_track=1)
        for start, end, first in ((0, turn, 0), (turn, 600, turn + 10))
    ]
    result = finish(original, subtitles=[write([(1, 1.4), (2.4, 3)])])
    assert result.skipped == []
    assert written(resolve.current) == [(60, 170, "0")]


@pytest.mark.parametrize(("tracks", "placed"), [
    pytest.param({1: [(0, 600, 0)], 2: [(30, 600, 0)], 3: [(0, 600, 0)]}, [(90, 210, "0")], id="mic before mix"),
    pytest.param({1: [(30, 600, 0)], 3: [(0, 600, 0)]}, [(90, 210, "0")], id="mix before game and picture"),
    pytest.param({3: [(0, 600, 0)]}, [(60, 180, "0")], id="game and picture"),
    pytest.param({1: [(0, 600, 0)], 2: [(300, 600, 300)]}, [], id="mic only later"),
    pytest.param({1: [(300, 600, 300)]}, [], id="mix deleted there"),
    pytest.param({2: [(0, 90, 0)], 3: [(90, 600, 90)]}, [], id="mic ends inside the line"),
])
def test_subtitles_follow_one_source(resolve, edit, finish, recording, tracks, placed):
    """The embedded tracks are 1 mix, 2 mic and 3 game. A line that cannot be heard in the source is listed."""
    original, clip = with_music_track(edit([(0, 600, 0)])), FakeClip(str(recording.path), "60")
    for number, items in tracks.items():
        original.tracks["audio"][number] = [
            Item(ORIGIN + start, ORIGIN + end, first, first + end - start, clip=clip, kind="audio", audio_track=number) for start, end, first in items
        ]
    result = finish(original, subtitles=[write(spoken(1))])
    assert (written(resolve.current) if result.timeline else [], len(result.skipped)) == (placed, 0 if placed else 1)


def test_one_recording_without_a_mic_track(resolve, edit, recording, new_recording, tmp_path):
    """The other one still follows its mic, which is 1 s later than the picture."""
    second = new_recording(2, frames=6000)
    clips = [FakeClip(str(item.path), "60") for item in (recording, second)]
    original = with_music_track(edit([(0, 600, 0), (600, 1200, 0, {"clip": clips[1]})]))
    original.tracks["audio"][2] = [Item(ORIGIN + 60, ORIGIN + 600, 0, 540, clip=clips[0], kind="audio", audio_track=2)]
    wanted = [write(spoken(1)), write(spoken(1), recording="rec02")]
    result = finish_timeline(resolve, "My Video", original, [], [recording, second], tmp_path, subtitles=wanted)
    assert (written(resolve.current), result.skipped) == ([(120, 240, "0"), (660, 780, "0")], [])


def test_own_track_named_subtitles_is_left_alone(resolve, edit, finish):
    original = edit(LONG, [(100, 200, 0, TITLE)])
    original.names[1] = "Subtitles"
    finish(original, subtitles=[write(spoken(1))])
    assert resolve.current.names == ["Video 1", "Subtitles", "Subtitles"]
    assert (on_track(resolve.current, "Subtitles"), written(resolve.current)) == ([(100, 200, 0)], [(60, 180, "0")])


@pytest.mark.parametrize("fonts", [None, {}, {"Open Sans": {"Regular": "", "Bold": ""}}])
def test_missing_font_only_stops_subtitles(resolve, edit, finish, fonts):
    resolve.fonts = fonts
    original = edit(LONG)
    with pytest.raises(BuildError, match="need the font Open Sans"):
        finish(original, subtitles=[write(spoken(1))])
    assert (resolve.timelines, resolve.log) == ([original], [])
    assert finish(original, zoom(1, 1, 3)).zooms == 1


def no_edit_page(resolve):
    resolve.OpenPage = lambda page: False


def refused_title(resolve):
    resolve.placed = lambda title: None


def title_that_stays(resolve):
    def freeze(title):
        title.SetPosition = lambda target: False
        return title

    resolve.placed = freeze


def ignored_text(resolve):
    def freeze(title):
        title.composition.tools[0].SetInput = lambda name, value: None
        return title

    resolve.placed = freeze


@pytest.mark.parametrize("damage", [no_edit_page, refused_title, title_that_stays, ignored_text, stop_by_the_user])
def test_failure_while_writing_subtitles_removes_the_copy(resolve, edit, finish, damage):
    original = with_music_track(edit(LONG), locked=True)
    before = original.state()
    damage(resolve)
    with pytest.raises((BuildError, KeyboardInterrupt)):
        finish(original, subtitles=[write(spoken(1))])
    assert (resolve.timelines, resolve.current, original.state()) == ([original], original, before)


@pytest.mark.parametrize("answer", [False, True])
def test_playhead_that_does_not_move_never_pushes_the_footage(resolve, edit, finish, monkeypatch, answer):
    """A title that is inserted in the middle of the footage moves everything behind it."""
    monkeypatch.setattr(Timeline, "SetCurrentTimecode", lambda self, timecode: answer)
    original = edit(LONG)
    with pytest.raises(BuildError):
        finish(original, subtitles=[write(spoken(1))])
    assert (resolve.timelines, resolve.current) == ([original], original)


def test_command_with_subtitles_only(desk, resolve, capsys):
    """No webcam is needed. One marker is gone, and one line was cut and keeps its marker."""
    desk.patch(1, subtitles=[{"id": f"rec01_seg_000{number}"} for number in (1, 2, 3)])
    timeline = open_edit(resolve, desk, 2, (0, 600, 0, {}), (600, 1200, 4500, {}))
    keys = [item.key for item in desk.plan(2).subtitles]
    timeline.marks = dict(enumerate(keys[:2]))
    cli.finish(desk.video)
    said = capsys.readouterr().out
    assert "1 subtitles are left out, because their markers are gone" in said and "0 pieces of music and 1 subtitles" in said
    assert 'subtitle "then it explodes" on rec01_seg_0002' in said.partition("markers are still there")[2]
    assert (written(resolve.current), list(resolve.current.marks.values())) == ([(60, 150, "first we go left")], [keys[1]])
