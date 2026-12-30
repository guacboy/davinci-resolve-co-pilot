"""Write subtitles as Text+ titles on their own video track."""

from collections.abc import Sequence

from roughcut.errors import BuildError
from roughcut.plan.subtitles import WIDEST_LINE, PlacedSubtitle, line_width
from roughcut.resolve.animate import pop_in
from roughcut.resolve.tracks import SUBTITLE_TRACK

FONT, STYLE = "Open Sans", "Extrabold"
# From the style guide: white with a thick black outline and a black shadow. Centered in the bottom half, close to where the viewer looks.
LOOK = {
    "Font": FONT, "Style": STYLE, "Size": 0.08, "Center": [0.5, 0.25],
    "Red1": 1, "Green1": 1, "Blue1": 1,
    "Enabled2": 1, "Thickness2": 0.1, "Red2": 0, "Green2": 0, "Blue2": 0,
    "Enabled3": 1, "Red3": 0, "Green3": 0, "Blue3": 0,
}
FAR_AWAY = "23:59:59:00"  # behind every clip. A title that is inserted between clips would push them apart.


def check_font(resolve) -> None:
    """Resolve would silently use another font."""
    fonts = resolve.Fusion().FontManager.GetFontList() or {}
    if STYLE.lower() not in {style.lower() for style in fonts.get(FONT, {})}:
        raise BuildError(f"the subtitles need the font {FONT} {STYLE}. Install it and restart Resolve")


def add_subtitles(resolve, timeline, lines: Sequence[PlacedSubtitle]) -> None:
    """The timeline has to be the open one. The new track is above all others."""
    # Resolve only inserts titles while a page with a timeline is open and no track is locked.
    if not resolve.OpenPage("edit"):
        raise BuildError("Resolve did not open the edit page")
    tracks = [(media, track) for media in ("video", "audio") for track in range(1, timeline.GetTrackCount(media) + 1)]
    locked = [place for place in tracks if timeline.GetIsTrackLocked(*place)]
    for place in locked:
        timeline.SetTrackLock(*place, False)
    if not timeline.AddTrack("video"):
        raise BuildError("Resolve did not add a track for the subtitles")
    timeline_rate = float(timeline.GetSettings()["timelineFrameRate"])
    top, origin = timeline.GetTrackCount("video"), timeline.GetStartFrame()
    timeline.SetTrackName("video", top, SUBTITLE_TRACK)
    for line in lines:
        end = timeline.GetEndFrame()
        title = timeline.InsertFusionTitleIntoTimeline("Text+") if timeline.SetCurrentTimecode(FAR_AWAY) else None
        if not title or title.GetStart() < end:
            raise BuildError("Resolve did not add a title for the subtitles behind the last clip")
        title.SetPosition({"trackIndex": top, "startFrame": origin + line.start})
        title.SetEnd(origin + line.end)
        if (title.GetStart(), title.GetEnd(), title.GetTrackTypeAndIndex()[1]) != (origin + line.start, origin + line.end, top):
            raise BuildError(f"the subtitle {line.text!r} is not where it should be")
        composition = title.GetFusionCompByIndex(1)
        text = next(iter(composition.GetToolList(False, "TextPlus").values()))
        # Lines of older plans can be too wide, and Resolve would cut them off at the edges.
        size = LOOK["Size"] * WIDEST_LINE / max(WIDEST_LINE, line_width(line.text))
        for name, value in (LOOK | {"StyledText": line.text, "Size": size}).items():
            text.SetInput(name, value)
        if (text.GetInput("StyledText"), text.GetInput("Style")) != (line.text, STYLE):
            raise BuildError(f"Resolve did not write the subtitle {line.text!r}")
        pop_in(composition, text, LOOK["Center"], timeline_rate)
    for place in locked:
        timeline.SetTrackLock(*place, True)
    timeline.SetCurrentTimecode(timeline.GetStartTimecode())
