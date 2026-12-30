"""read_timeline against a fake Resolve that reports ranges as measured in docs/m0_findings.md."""

import random
from fractions import Fraction
from math import floor

import pytest
from fakes import FakeClip, FakeItem, FakeResolve, FakeTimeline

from roughcut.diff.final_cut import make_final_cut
from roughcut.errors import BuildError
from roughcut.resolve.read_timeline import read_timeline

CLIP = FakeClip("C:/Raw/one.mkv", "60")
START = 216000


@pytest.fixture
def resolve() -> FakeResolve:
    fake = FakeResolve(rate="60")
    fake.add_timeline("finished")
    return fake


def compound_of(*items: FakeItem) -> FakeTimeline:
    """The content of a compound clip, which counts from 0."""
    inside = FakeTimeline("compound", "60")
    inside.GetStartFrame = lambda: 0
    inside.tracks["video"][1] = list(items)
    return inside


def read(resolve) -> list[tuple]:
    return [
        (piece.kind, float(piece.start), float(piece.end), piece.source_start, piece.source_end, piece.speed)
        for piece in read_timeline(resolve, "My Video").pieces if piece.media == "video"
    ]


def test_reads_the_open_timeline_of_the_right_project(resolve):
    with pytest.raises(BuildError, match="open the project Other"):
        read_timeline(resolve, "Other")
    resolve.add_timeline("second")
    assert read_timeline(resolve, "My Video").name == "second"
    resolve.SetCurrentTimeline(resolve.timelines[0])
    assert read_timeline(resolve, "My Video").name == "finished"
    resolve.current = None
    with pytest.raises(BuildError, match="open the timeline"):
        read_timeline(resolve, "My Video")


def test_disabled_clips_and_tracks_are_left_out_at_every_depth(resolve):
    inside = compound_of(FakeItem(0, 50, 0, 50, clip=CLIP, enabled=False), FakeItem(50, 100, 50, 100, clip=CLIP))
    inside.tracks["video"][2] = [FakeItem(0, 100, 500, 600, clip=CLIP)]
    inside.SetTrackEnable("video", 2, False)
    timeline = resolve.current
    timeline.tracks["video"] = {
        1: [
            FakeItem(START, START + 100, 0, 100, clip=CLIP, compound=inside),
            FakeItem(START + 100, START + 200, 100, 200, clip=CLIP, enabled=False),
            FakeItem(START + 200, START + 300, 0, 100, clip=CLIP, compound=inside, enabled=False),
        ],
        2: [FakeItem(START, START + 60, 700, 760, clip=CLIP)],
    }
    timeline.SetTrackEnable("video", 2, False)
    assert read(resolve) == [("media", 50, 100, 50, 100, 100)]


def test_items_without_footage(resolve):
    """Titles have no media pool item, Fusion clips have one without a file, transitions sit on the same track."""
    resolve.current.tracks["video"][1] = [
        FakeItem(START, START + 30, kind="generator"),
        FakeItem(START + 30, START + 90, 0, 60, clip=FakeClip("", "")),
        FakeItem(START + 80, START + 100, kind="transition"),
    ]
    assert [(kind, start, end) for kind, start, end, *_ in read(resolve)] == [
        ("generated", 0, 30), ("unreadable", 30, 90), ("transition", 80, 100),
    ]


def test_frozen_compound_clip_is_reported_as_unreadable(resolve):
    inside = compound_of(FakeItem(0, 100, 0, 100, clip=CLIP))
    resolve.current.tracks["video"][1] = [FakeItem(START, START + 60, 20, 20, clip=CLIP, compound=inside, speed=0.0)]
    assert [kind for kind, *_ in read(resolve)] == ["unreadable"]


@pytest.mark.parametrize(("channels", "mapping", "expected"), [
    (6, {"1": {"channel_idx": [3, 4]}}, 2),
    (3, {"1": {"channel_idx": [2]}}, 2),
    (6, {"1": {"channel_idx": [1]}, "2": {"channel_idx": [3]}}, None),
    (2, {"1": {"channel_idx": [1, 2]}}, None),
    (0, {}, None),
], ids=["stereo", "mono", "two tracks mixed", "not a recording", "no audio"])
def test_audio_track_comes_from_the_channel_numbers(resolve, channels, mapping, expected):
    item = FakeItem(START, START + 60, 0, 60, clip=CLIP)
    item.GetSourceAudioChannelMapping = lambda: f'{{"embedded_audio_channels": {channels}, "track_mapping": {mapping}}}'.replace("'", '"')
    resolve.current.tracks["audio"][1] = [item]
    assert [piece.audio_track for piece in read_timeline(resolve, "My Video").pieces] == [expected]


def place(position: int, content_length: int, chance: random.Random, **what) -> tuple[FakeItem, tuple[int, int, int]]:
    """Put a trimmed piece of some content on a timeline, with a random speed and direction."""
    speed = chance.choice([speed for speed in (1, 2, 3, -1, -2) if abs(speed) <= content_length])
    duration = chance.randint(1, content_length // abs(speed))
    low = chance.randint(0, content_length - duration * abs(speed))
    high = low + duration * abs(speed)
    reported = (low, high) if speed > 0 else (high - 1, low - 1)
    item = FakeItem(position, position + duration, *reported, clip=CLIP, speed=100.0 * speed, **what)
    return item, (low, high, speed)


def random_content(chance: random.Random, depth: int) -> tuple[list[FakeItem], list]:
    """Items in a row, plus what is needed to look up the source frame shown at any moment."""
    items, lookup, position = [], [], 0
    for _ in range(chance.randint(1, 3)):
        if depth and chance.random() < 0.7:
            inner_items, inner = random_content(chance, depth - 1)
            item, placed = place(position, inner_items[-1].end, chance, compound=compound_of(*inner_items))
        else:
            inner = None
            item, placed = place(position, 5000, chance)
        items.append(item)
        lookup.append((item.start, item.end, *placed, inner))
        position = item.end
    return items, lookup


def shown_at(lookup: list, moment: Fraction) -> Fraction:
    """The source position on screen, found by walking through the compound clips."""
    start, _, low, high, speed, inner = next(entry for entry in lookup if entry[0] <= moment < entry[1])
    inside = low + (moment - start) * speed if speed > 0 else high + (moment - start) * speed
    return shown_at(inner, inside) if inner else inside


@pytest.mark.parametrize("seed", range(60))
def test_nested_compound_clips_match_what_is_on_screen(resolve, seed):
    """Trimmed, sped-up and reversed compound clips up to three deep, checked moment by moment."""
    items, lookup = random_content(random.Random(seed), depth=3)
    resolve.current.GetStartFrame = lambda: 0
    resolve.current.tracks["video"][1] = items
    pieces = read_timeline(resolve, "My Video").pieces
    fastest = max(abs(piece.speed) for piece in pieces) / 100
    for step in range(1, 16 * items[-1].end, 2 * max(1, items[-1].end // 100) + 1):
        moment = Fraction(step, 16) + Fraction(1, 997)  # never exactly on an edge
        if moment >= items[-1].end:
            break
        at_moment = [piece for piece in pieces if piece.start <= moment < piece.end]
        assert len(at_moment) <= 1
        frame = shown_at(lookup, moment)
        near = [
            piece for piece in pieces
            if piece.start - 1 <= moment <= piece.end + 1 and piece.source_start - fastest <= frame <= piece.source_end + fastest
        ]
        assert near, f"frame {float(frame):.2f} is on screen at {float(moment):.2f} but not in the labels"
    for piece in pieces:
        middle = shown_at(lookup, (piece.start + piece.end) / 2 + Fraction(1, 997))
        assert abs(middle - Fraction(piece.source_start + piece.source_end, 2)) <= fastest + 1


@pytest.mark.parametrize(("rate", "speed"), [("59.94", 100), ("30", 100), ("60", 110)], ids=["59.94 fps", "30 fps", "110% speed"])
def test_splits_inside_and_outside_a_compound_clip_are_no_cuts(resolve, new_recording, rate, speed):
    """Footage is split, grouped, and the group is split again. Nothing is removed, so it plays without a cut."""
    exact = {"59.94": "60000/1001"}.get(rate, rate)
    recording = new_recording(1, frames=1200, rate=exact)
    clip = FakeClip(str(recording.path), rate)
    step = Fraction(exact) / 60 * speed / 100

    def item(start, end, **what):
        first = floor(start * step)
        return FakeItem(start, end, first, first + floor((end - start) * step + Fraction(1, 2)), clip=clip, speed=float(speed), **what)

    wrong = []
    for inner in range(1, 60):
        inside = compound_of(item(0, inner), item(inner, 200))
        for outer in (inner + 1, inner + 7, inner + 50):
            resolve.current.tracks["video"][1] = [
                FakeItem(START + first, START + last, first, last, clip=CLIP, compound=inside) for first, last in ((0, outer), (outer, 200))
            ]
            final = make_final_cut(read_timeline(resolve, "My Video"), "my-video", [recording], {})
            if len(final.shown) != 1 or final.repeated:
                wrong.append((inner, outer))
    assert wrong == []
