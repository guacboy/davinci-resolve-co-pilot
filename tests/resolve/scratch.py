"""Names shared by the tests that need a running Resolve."""

import os

import cv2
import numpy as np
import pytest

SCRATCH = "ROUGHCUT_TEST_SCRATCH"
PLACEHOLDER = "ROUGHCUT_TEST_PLACEHOLDER"  # Resolve closes a project only when it can open another
live = pytest.mark.skipif(os.environ.get("ROUGHCUT_RESOLVE_TESTS") != "1", reason="set ROUGHCUT_RESOLVE_TESTS=1")


def items(timeline, track: int, kind: str = "video") -> list[tuple]:
    origin = timeline.GetStartFrame()
    return [(item.GetType(), item.GetName(), item.GetStart() - origin, item.GetEnd() - origin) for item in timeline.GetItemListInTrack(kind, track) or []]


def places(timeline, track: int, kind: str = "video") -> list[tuple[int, int]]:
    return [place[2:] for place in items(timeline, track, kind)]


def everything(timeline) -> list:
    return [(kind, track, items(timeline, track, kind)) for kind in ("video", "audio") for track in range(1, timeline.GetTrackCount(kind) + 1)]


def track_named(timeline, name: str, kind: str = "video") -> int:
    return next(track for track in range(1, timeline.GetTrackCount(kind) + 1) if timeline.GetTrackName(kind, track) == name)


def timecode(frame: int, rate: int = 60, is_drop: bool = False) -> str:
    """Of a frame from the start of a timeline, which is at one hour. Drop frame works up to ten minutes."""
    if is_drop:
        frame += 4 * ((frame - 4) // 3596)
    seconds, rest = divmod(frame, rate)
    return f"01:{seconds // 60:02d}:{seconds % 60:02d}{';' if is_drop else ':'}{rest:02d}"


def rendered(project, timeline, code: str, path) -> np.ndarray:
    """The picture that Resolve shows at a timecode, in gray."""
    assert project.SetCurrentTimeline(timeline)
    assert timeline.SetCurrentTimecode(code)
    assert project.ExportCurrentFrameAsStill(str(path))
    return cv2.imdecode(np.frombuffer(path.read_bytes(), np.uint8), cv2.IMREAD_GRAYSCALE)


def white_area(picture: np.ndarray, until: float = 100) -> list[float]:
    """Edges of what is white, in percent. Only the picture left of until counts. Empty when nothing is white."""
    height, width = picture.shape
    rows, columns = np.where(picture[:, :round(width * until / 100)] > 200)
    if not len(rows):
        return []
    return [columns.min() * 100 / width, rows.min() * 100 / height, (columns.max() + 1) * 100 / width, (rows.max() + 1) * 100 / height]
