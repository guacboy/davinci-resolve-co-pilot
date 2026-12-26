"""Stand-ins for Resolve and the speech model. Resolve behaves as measured in docs/m0_findings.md."""

import json
import os
from pathlib import Path


class FakeTranscriber:
    def __init__(self, model: str = "tiny", language: str = "en", words=()):
        self.model_name = model
        self.language = language
        self.heard = list(words)
        self.calls = 0

    def words(self, samples, silences):
        self.calls += 1
        return self.heard


class FakeItem:
    """A timeline item. The source range is what Resolve reports, which is last frame first for reversed clips."""

    def __init__(
        self, start: int, end: int, source_start: int = 0, source_end: int = 0, *, clip=None, speed: float = 100.0,
        compound=None, audio_track: int | None = None, kind: str = "video", enabled: bool = True,
    ):
        self.start, self.end = start, end
        self.source_start, self.source_end = source_start, source_end
        self.clip, self.compound = clip, compound
        self.speed, self.audio_track = speed, audio_track
        self.kind, self.enabled = kind, enabled

    def GetName(self):
        return os.path.basename(self.clip.GetClipProperty("File Path")) if self.clip else self.kind

    def GetType(self):
        return self.kind

    def GetClipEnabled(self):
        return self.enabled

    def GetMediaPoolItem(self):
        return self.clip

    def GetCompoundClip(self):
        return self.compound

    def GetSpeed(self):
        return {"Percentage": self.speed}

    def GetProperties(self):
        return {"ZoomX": 1.0}

    def GetFusionCompCount(self):
        return 0

    def GetSourceAudioChannelMapping(self):
        if not self.audio_track:
            return ""
        channels = [2 * self.audio_track - 1, 2 * self.audio_track]
        return json.dumps({"embedded_audio_channels": 6, "track_mapping": {"1": {"channel_idx": channels, "type": "Stereo"}}})

    def GetStart(self):
        return self.start

    def GetEnd(self):
        return self.end

    def GetDuration(self):
        return self.end - self.start

    def GetSourceStartFrame(self):
        return self.source_start

    def GetSourceEndFrame(self):
        return self.source_end


class FakeClip:
    def __init__(self, path: str, fps: str):
        self.properties = {"File Path": path, "FPS": fps}

    def GetClipProperty(self, name):
        return self.properties[name]


class FakeFolder:
    def __init__(self, clips=(), folders=()):
        self.clips, self.folders = list(clips), list(folders)

    def GetClipList(self):
        return self.clips

    def GetSubFolderList(self):
        return self.folders


class FakeTimeline:
    def __init__(self, name: str, rate: str, refused_rates=()):
        self.name = name
        self.settings = {"timelineFrameRate": rate}
        self.refused_rates = refused_rates
        self.tracks = {"video": {1: []}, "audio": {1: []}}
        self.track_names: dict[int, str] = {}
        self.disabled: set[tuple[str, int]] = set()
        self.markers: dict[int, tuple[str, str, str]] = {}

    def GetName(self):
        return self.name

    def AddMarker(self, frame, color, name, note, _duration, _custom_data):
        """Refuses a second marker on a frame. Accepts one past the end without a word, like Resolve."""
        if frame in self.markers:
            return False
        self.markers[frame] = (color, name, note)
        return True

    def GetStartFrame(self):
        return 3600 * round(float(self.settings["timelineFrameRate"]))

    def GetEndFrame(self):
        ends = [item.GetEnd() for tracks in self.tracks.values() for items in tracks.values() for item in items]
        return max(ends, default=self.GetStartFrame())

    def GetIsTrackEnabled(self, kind, number):
        return (kind, number) not in self.disabled

    def GetSettings(self):
        return dict(self.settings)

    def SetSettings(self, values):
        rate = values.get("timelineFrameRate")
        if rate and (self.tracks["video"][1] or rate in self.refused_rates):
            return False
        self.settings |= values
        return True

    def GetTrackCount(self, kind):
        return len(self.tracks[kind])

    def GetItemListInTrack(self, kind, number):
        return self.tracks[kind].get(number)

    def AddTrack(self, kind, _layout):
        self.tracks[kind][len(self.tracks[kind]) + 1] = []
        return True

    def SetTrackName(self, _kind, number, name):
        self.track_names[number] = name
        return True

    def SetTrackEnable(self, kind, number, enabled):
        (self.disabled.discard if enabled else self.disabled.add)((kind, number))
        return True


class FakeResolve:
    """Resolve, its project manager, the open project and the media pool in one object."""

    def __init__(self, name: str | None = "My Video", rate: str = "24"):
        self.name, self.rate = name, rate
        self.timelines: list[FakeTimeline] = []
        self.current: FakeTimeline | None = None
        self.root = FakeFolder()
        self.refused_rates: tuple[str, ...] = ()
        self.fps: dict[str, str] = {}  # by file name, 60 when missing
        self.sound_seconds: dict[str, float] = {}  # by file name, 1 when missing
        self.after_append = lambda timeline: None  # a test can damage the result here
        self.log: list[str] = []

    def add_timeline(self, name: str) -> FakeTimeline:
        self.current = FakeTimeline(name, self.rate, self.refused_rates)
        self.timelines.append(self.current)
        return self.current

    # Resolve and project manager
    def GetProjectManager(self):
        return self

    def GetCurrentProject(self):
        return self if self.name else None

    def ExportProject(self, _name, path, _with_stills):
        self.log.append("backup")
        Path(path).write_bytes(b"drp")
        return True

    # Project
    def GetName(self):
        return self.name

    def GetMediaPool(self):
        return self

    def GetCurrentTimeline(self):
        return self.current

    def SetCurrentTimeline(self, timeline):
        self.current = timeline
        return True

    def GetTimelineCount(self):
        return len(self.timelines)

    def GetTimelineByIndex(self, index):
        return self.timelines[index - 1]

    # Media pool
    def GetRootFolder(self):
        return self.root

    def CreateEmptyTimeline(self, name):
        self.log.append("create")
        return self.add_timeline(name)

    def DeleteTimelines(self, timelines):
        self.timelines = [timeline for timeline in self.timelines if timeline not in timelines]
        return True

    def ImportMedia(self, paths):
        self.log.append("import")
        if any(path.endswith(".ogg") for path in paths):
            return []
        clips = [FakeClip(path, self.fps.get(os.path.basename(path), "60")) for path in paths]
        self.root.clips += clips
        return clips

    def AppendToTimeline(self, spans):
        timeline = self.current
        if spans[0].get("mediaType") == 2:
            return [self._append_sound(timeline, span) for span in spans]
        position = timeline.GetStartFrame()
        timeline.tracks["audio"] = {number: [] for number in (1, 2, 3)}
        for span in spans:
            first, last = span["startFrame"], span["endFrame"]
            source_rate = float(span["mediaPoolItem"].GetClipProperty("FPS"))
            length = round((last - first) * float(timeline.settings["timelineFrameRate"]) / source_rate)
            for number, track in ((None, timeline.tracks["video"][1]), *timeline.tracks["audio"].items()):
                track.append(FakeItem(position, position + length, first, last, clip=span["mediaPoolItem"], audio_track=number))
            position += length
        self.after_append(timeline)
        return list(timeline.tracks["video"][1])

    def _append_sound(self, timeline, span):
        """The range counts at the rate of the clip. A sound cuts off an earlier one that still plays on its track."""
        clip, rate = span["mediaPoolItem"], float(timeline.settings["timelineFrameRate"])
        whole = self.sound_seconds.get(os.path.basename(clip.GetClipProperty("File Path")), 1)
        seconds = (span["endFrame"] - span["startFrame"]) / float(clip.GetClipProperty("FPS")) if "endFrame" in span else whole
        start, track = span["recordFrame"], timeline.tracks["audio"][span["trackIndex"]]
        for item in track:
            if item.start < start < item.end:
                item.end = start
        track.append(FakeItem(start, start + round(seconds * rate), clip=clip, kind="audio"))
        return track[-1]
