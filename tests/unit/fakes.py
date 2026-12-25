"""Stand-ins for Resolve and the speech model. Resolve behaves as measured in docs/m0_findings.md."""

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
    def __init__(self, start: int, end: int, source_start: int, source_end: int):
        self.start, self.end = start, end
        self.source_start, self.source_end = source_start, source_end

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
        self.disabled: set[int] = set()

    def GetName(self):
        return self.name

    def GetStartFrame(self):
        return 3600 * round(float(self.settings["timelineFrameRate"]))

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

    def SetTrackEnable(self, _kind, number, enabled):
        (self.disabled.discard if enabled else self.disabled.add)(number)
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
        clips = [FakeClip(path, self.fps.get(os.path.basename(path), "60")) for path in paths]
        self.root.clips += clips
        return clips

    def AppendToTimeline(self, spans):
        timeline = self.current
        position = timeline.GetStartFrame()
        timeline.tracks["audio"] = {number: [] for number in (1, 2, 3)}
        for span in spans:
            first, last = span["startFrame"], span["endFrame"]
            source_rate = float(span["mediaPoolItem"].GetClipProperty("FPS"))
            length = round((last - first) * float(timeline.settings["timelineFrameRate"]) / source_rate)
            for track in (timeline.tracks["video"][1], *timeline.tracks["audio"].values()):
                track.append(FakeItem(position, position + length, first, last))
            position += length
        self.after_append(timeline)
        return list(timeline.tracks["video"][1])
