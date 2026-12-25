"""Milestone 0: answer the risky Resolve scripting questions in a scratch project.

Throwaway code. Nothing in src/ may import this file.
Usage: python make_media.py, then python spike.py [step ...] with Resolve open and no project loaded.
Then python check_renders.py. The scratch project is deleted at the end of every run.
"""

import json
import sys
import time
import traceback
from pathlib import Path

from make_media import MEDIA_DIR, OUT_DIR, RECORDINGS

MODULES_DIR = r"C:\ProgramData\Blackmagic Design\DaVinci Resolve\Support\Developer\Scripting\Modules"
sys.path.append(MODULES_DIR)
import DaVinciResolveScript as dvr  # noqa: E402

PROJECT_NAME = "ROUGHCUT_M0_SCRATCH"
PLACEHOLDER_NAME = "ROUGHCUT_M0_PLACEHOLDER"
EMPTY_PROJECT_NAME = "Untitled Project"
FPS = 60
RENDER_TIMEOUT_SECONDS = 60

results: dict[str, dict] = {}


def attempt(call, *args):
    """Return the call result, or the error text when Resolve raises."""
    try:
        return call(*args)
    except Exception as error:
        return f"RAISED {type(error).__name__}: {error}"


def describe(item) -> dict | None:
    if item is None:
        return None
    return {
        "name": item.GetName(),
        "track": item.GetTrackTypeAndIndex(),
        "timeline": [item.GetStart(), item.GetEnd()],
        "source": [item.GetSourceStartFrame(), item.GetSourceEndFrame()],
        "source_seconds": [item.GetSourceStartTime(), item.GetSourceEndTime()],
    }


def describe_all(items) -> list | str:
    return [describe(item) for item in items] if isinstance(items, list) else items


def track_items(timeline, kind: str) -> dict:
    return {i: describe_all(timeline.GetItemListInTrack(kind, i)) for i in range(1, timeline.GetTrackCount(kind) + 1)}


def span(clip, start: int, end: int, **extra) -> dict:
    return {"mediaPoolItem": clip, "startFrame": start, "endFrame": end, **extra}


class Spike:
    def __init__(self, resolve):
        self.resolve = resolve
        self.manager = resolve.GetProjectManager()
        self.project = self.manager.CreateProject(PROJECT_NAME)
        self.pool = self.project.GetMediaPool()
        self.clips = {}
        self.main = None

    def timeline_named(self, name: str):
        timelines = (self.project.GetTimelineByIndex(i) for i in range(1, self.project.GetTimelineCount() + 1))
        return next((timeline for timeline in timelines if timeline.GetName() == name), None)

    def new_timeline(self, name: str):
        timeline = self.pool.CreateEmptyTimeline(name)
        self.project.SetCurrentTimeline(timeline)
        return timeline

    def recording(self, number: int):
        return self.clips[RECORDINGS[number][0]]

    def frame_rate(self) -> dict:
        settings = {"timelineFrameRate": str(FPS), "timelineResolutionWidth": "1280", "timelineResolutionHeight": "720"}
        found = {"default_rate": self.project.GetSettings()["timelineFrameRate"], "set": attempt(self.project.SetSettings, settings)}
        found["read_back"] = self.project.GetSettings()["timelineFrameRate"]
        found["supports_5994"] = attempt(self.project.SetSettings, {"timelineFrameRate": "59.94"})
        found["read_back_5994"] = self.project.GetSettings()["timelineFrameRate"]
        self.project.SetSettings({"timelineFrameRate": str(FPS)})
        return found

    def import_media(self) -> dict:
        paths = sorted(str(path) for path in MEDIA_DIR.iterdir())
        for clip in self.pool.ImportMedia(paths):
            self.clips[clip.GetName()] = clip
        keys = ("FPS", "Frames", "Duration", "Start", "End", "Audio Ch", "Type")
        found = {name: {key: clip.GetClipProperty(key) for key in keys} for name, clip in self.clips.items()}
        found["audio_mapping"] = json.loads(self.recording(1).GetAudioMapping())
        root = self.pool.GetRootFolder()
        before = len(root.GetClipList())
        again = attempt(self.pool.ImportMedia, [paths[0]])
        found["second_import"] = {
            "returned": str(again), "clips_before": before, "clips_after": len(root.GetClipList()),
            "same_item": isinstance(again, list) and bool(again) and again[0].GetUniqueId() == self.recording(1).GetUniqueId(),
        }
        return found

    def append_linked(self) -> dict:
        """Two recordings in order, one call, no mediaType: where do the embedded tracks land?"""
        self.main = self.new_timeline("main")
        one, two = self.recording(1), self.recording(2)
        found = {"empty_audio_tracks": self.main.GetTrackCount("audio"), "start_frame": self.main.GetStartFrame()}
        spans = [span(one, 60, 180), span(one, 305, 421), span(two, 0, 90), span(two, 1100, 1200)]
        items = attempt(self.pool.AppendToTimeline, spans)
        found["returned"] = describe_all(items)
        found["video"] = track_items(self.main, "video")
        found["audio"] = track_items(self.main, "audio")
        if isinstance(items, list) and items:
            found["linked_to_first"] = describe_all(items[0].GetLinkedItems())
        found["rate_change_when_filled"] = attempt(self.main.SetSettings, {"useCustomSettings": "1", "timelineFrameRate": "30"})
        found["rate_after"] = self.main.GetSettings()["timelineFrameRate"]
        return found

    def append_errors(self) -> dict:
        timeline = self.new_timeline("errors")
        clip = self.recording(1)
        cases = {
            "zero_length_with_valid": [span(clip, 0, 30), span(clip, 50, 50)],
            "missing_end": [{"mediaPoolItem": clip, "startFrame": 100}],
            "past_end": [span(clip, 1150, 1400)],
            "reversed": [span(clip, 200, 100)],
        }
        found = {}
        for name, spans in cases.items():
            found[name] = {"returned": describe_all(attempt(self.pool.AppendToTimeline, spans))}
            found[name]["on_timeline"] = track_items(timeline, "video")
            leftovers = timeline.GetItemListInTrack("video", 1)
            if leftovers:
                timeline.DeleteClips(leftovers)
        return found

    def audio_routing(self) -> dict:
        """Fallback routes for picking one embedded track, checked by measured loudness."""
        timeline = self.new_timeline("routing")
        clip = self.recording(1)
        original = clip.GetAudioMapping()
        mode = next(name for name in timeline.GetNormalizeAudioModes() if "Peak" not in name)
        found = {"loudness_mode": mode}

        def loudness(items):
            return [attempt(item.AnalyzeAudioLevels, mode) for item in items]

        audio_only = self.pool.AppendToTimeline([span(clip, 0, 300, mediaType=2, trackIndex=1)])
        found["audio_only_append"] = describe_all(audio_only)
        by_track = {i: timeline.GetItemListInTrack("audio", i) for i in range(1, timeline.GetTrackCount("audio") + 1)}
        found["loudness_by_track"] = {i: loudness(items) for i, items in by_track.items()}
        item = by_track[1][0]
        found["item_mapping"] = item.GetSourceAudioChannelMapping()
        remap = {"track_mapping": {"1": {"channel_idx": [5, 6], "mute": False, "type": "stereo"}}}
        found["item_remap"] = attempt(item.SetSourceAudioChannelMapping, json.dumps(remap))
        found["item_mapping_after"] = item.GetSourceAudioChannelMapping()
        found["item_remap_loudness"] = loudness([item])

        found["clip_remap"] = attempt(clip.SetAudioMapping, json.dumps(remap))
        remapped = self.new_timeline("routing remapped")
        self.pool.AppendToTimeline([span(clip, 0, 300)])
        found["clip_remap_tracks"] = track_items(remapped, "audio")
        found["clip_remap_loudness"] = loudness(remapped.GetItemListInTrack("audio", 1))
        found["restored"] = attempt(clip.SetAudioMapping, original)
        found["main_after_restore"] = {i: len(items) for i, items in track_items(self.main, "audio").items()}
        return found

    def exclude_backup(self) -> dict:
        """Drop the backup mix: delete its items or disable the track."""
        timeline = self.new_timeline("backup")
        self.pool.AppendToTimeline([span(self.recording(1), 0, 120)])
        found = {"disable_track": attempt(timeline.SetTrackEnable, "audio", 1, False)}
        found["enabled_after"] = timeline.GetIsTrackEnabled("audio", 1)
        found["delete_items"] = attempt(timeline.DeleteClips, timeline.GetItemListInTrack("audio", 1))
        found["left_video"] = track_items(timeline, "video")
        found["left_audio"] = track_items(timeline, "audio")
        return found

    def mixed_rates(self) -> dict:
        """Frame units and durations when the source rate differs from the timeline."""
        found = {}
        for number, label in ((3, "30fps"), (4, "59.94fps"), (5, "variable")):
            timeline = self.new_timeline(f"rate {label}")
            for start, end in ((30, 90), (300, 580)):
                attempt(self.pool.AppendToTimeline, [span(self.recording(number), start, end)])
            found[label] = {"video": track_items(timeline, "video"), "audio_1": track_items(timeline, "audio").get(1)}
        return found

    def library_items(self) -> dict:
        """Sound effects at a position, overlap, stills, green screen, music track last."""
        timeline = self.new_timeline("library")
        self.pool.AppendToTimeline([span(self.recording(1), 0, 400)])
        origin = timeline.GetStartFrame()
        found = {}
        timeline.AddTrack("audio", "stereo")
        sfx_track = timeline.GetTrackCount("audio")
        short, long = self.clips["sfx_short.wav"], self.clips["sfx_long.wav"]
        place = self.pool.AppendToTimeline
        found["sfx_no_range"] = describe_all(attempt(place, [{"mediaPoolItem": short, "mediaType": 2, "trackIndex": sfx_track, "recordFrame": origin + 30}]))
        found["sfx_with_range"] = describe_all(attempt(place, [span(long, 0, 60, mediaType=2, trackIndex=sfx_track, recordFrame=origin + 120)]))
        found["sfx_overlap"] = describe_all(attempt(place, [span(long, 0, 60, mediaType=2, trackIndex=sfx_track, recordFrame=origin + 150)]))
        found["sfx_track_after_overlap"] = describe_all(timeline.GetItemListInTrack("audio", sfx_track))
        found["missing_track"] = describe_all(attempt(place, [span(short, 0, 20, mediaType=2, trackIndex=sfx_track + 3, recordFrame=origin)]))
        found["gap_past_end"] = describe_all(attempt(place, [span(short, 0, 20, mediaType=2, trackIndex=sfx_track, recordFrame=origin + 500)]))
        found["audio_tracks_after"] = timeline.GetTrackCount("audio")
        timeline.AddTrack("video")
        found["png"] = describe_all(attempt(place, [span(self.clips["overlay.png"], 0, 60, mediaType=1, trackIndex=2, recordFrame=origin + 200)]))
        found["green_screen"] = describe_all(attempt(place, [span(self.clips["green_screen.mp4"], 0, 30, mediaType=1, trackIndex=2, recordFrame=origin + 300)]))
        timeline.AddTrack("audio", "stereo")
        music = timeline.GetTrackCount("audio")
        found["audio"] = track_items(timeline, "audio")
        found["music_track"] = [music, attempt(timeline.SetTrackName, "audio", music, "Music"), timeline.GetTrackName("audio", music)]
        return found

    def markers(self) -> dict:
        timeline = self.new_timeline("markers")
        self.pool.AppendToTimeline([span(self.recording(1), 0, 120), span(self.recording(1), 200, 320)])
        origin = timeline.GetStartFrame()
        long_note = "Music suggestion: caf\u00e9 lo-fi \U0001f3b5 " + "x" * 1500
        found = {
            "at_zero": attempt(timeline.AddMarker, 0, "Blue", "zero", "note", 1, "plan:0"),
            "at_origin": attempt(timeline.AddMarker, origin, "Red", "origin", "note", 1, "plan:origin"),
            "at_150": attempt(timeline.AddMarker, 150, "Green", "second clip", long_note, 30, "plan:150"),
            "duplicate_frame": attempt(timeline.AddMarker, 150, "Red", "dup", "", 1, ""),
        }
        stored = timeline.GetMarkers()
        found["frames"] = sorted(stored)
        found["note_intact"] = stored.get(150, {}).get("note") == long_note
        first = timeline.GetItemListInTrack("video", 1)[0]
        found["item_marker"] = attempt(first.AddMarker, 10, "Blue", "on item", "", 1, "plan:item")
        found["ripple_delete"] = attempt(timeline.DeleteClips, [first], True)
        found["frames_after_ripple"] = sorted(timeline.GetMarkers())
        found["video_after_ripple"] = track_items(timeline, "video")
        return found

    def readback(self) -> dict:
        """What the diff will be able to see on a finished timeline."""
        timeline = self.new_timeline("readback")
        self.pool.AppendToTimeline([span(self.recording(1), i * 100, i * 100 + 60) for i in range(5)])
        items = timeline.GetItemListInTrack("video", 1)
        found = {"zoom": attempt(items[0].SetProperties, {"ZoomX": 1.5, "ZoomY": 1.5})}
        found["zoom_read"] = items[0].GetProperties().get("ZoomX")
        found["fades"] = [attempt(items[0].SetFades, {"FadeIn": 5, "FadeOut": 5}), items[0].GetFades()]
        found["speed"] = [attempt(items[1].SetSpeed, {"Percentage": 200.0, "RippleTimeline": True}), items[1].GetSpeed(), describe(items[1])]
        comp = attempt(items[2].AddFusionComp)
        found["fusion_count"] = items[2].GetFusionCompCount()
        if not isinstance(comp, str):
            transform = comp.AddTool("Transform")
            transform.Size = comp.BezierSpline({})
            transform.Size[0], transform.Size[30] = 1.0, 1.4
            found["fusion_keyframes"] = str(attempt(transform.Size.GetKeyFrames))
            splines = [tool for tool in comp.GetToolList().values() if tool.GetAttrs()["TOOLS_RegID"] == "BezierSpline"]
            found["fusion_splines"] = [str(spline.GetKeyFrames()) for spline in splines]
        found["compound"] = describe(timeline.CreateCompoundClip(items[3:5], {"name": "nested"}))
        nested = timeline.GetItemListInTrack("video", 1)[-1].GetCompoundClip()
        found["compound_inner"] = nested and track_items(nested, "video")
        copy = attempt(timeline.DuplicateTimeline, "readback copy")
        found["duplicate"] = copy if isinstance(copy, str) else [copy.GetName(), len(copy.GetItemListInTrack("video", 1))]
        found["current_after_duplicate"] = self.project.GetCurrentTimeline().GetName()
        return found

    def many_cuts(self) -> dict:
        """A long video has hundreds of cuts, so time one large append."""
        timeline = self.new_timeline("many cuts")
        spans = [span(self.recording(1 + i % 2), (i * 7) % 1100, (i * 7) % 1100 + 61) for i in range(400)]
        started = time.monotonic()
        attempt(self.pool.AppendToTimeline, spans)
        appended = time.monotonic()
        video = timeline.GetItemListInTrack("video", 1)
        read = [(item.GetStart(), item.GetSourceStartFrame(), item.GetSourceEndFrame()) for item in video]
        origin = timeline.GetStartFrame()
        exact = all(row == (origin + i * 61, s["startFrame"], s["endFrame"]) for i, (row, s) in enumerate(zip(read, spans)))
        return {
            "items": len(video), "append_seconds": round(appended - started, 2),
            "readback_seconds": round(time.monotonic() - appended, 2), "all_positions_exact": exact,
        }

    def exports(self) -> dict:
        self.project.SetCurrentTimeline(self.main)
        found = {"save": self.manager.SaveProject()}
        found["drp"] = attempt(self.manager.ExportProject, PROJECT_NAME, str(OUT_DIR / "backup.drp"), False)
        kinds = {"main.fcpxml": "EXPORT_FCPXML_1_10", "main.edl": "EXPORT_EDL", "main.otio": "EXPORT_OTIO"}
        for file_name, constant in kinds.items():
            path = OUT_DIR / file_name
            done = attempt(self.main.Export, str(path), getattr(self.resolve, constant), self.resolve.EXPORT_NONE)
            files = [path] if path.is_file() else [child for child in path.rglob("*") if child.is_file()]
            found[file_name] = [done, "folder" if path.is_dir() else "file", {f.name: f.stat().st_size for f in files}]
        return found

    def render(self) -> dict:
        """Render through quick export, since AddRenderJob is documented to crash."""
        found = {"presets": self.project.GetQuickExportRenderPresets()}
        preset = next(name for name in found["presets"] if name.startswith("H.264"))
        for timeline_name in ("main", "library", "rate 30fps", "rate 59.94fps", "rate variable"):
            timeline = self.timeline_named(timeline_name)
            if not timeline:
                continue
            self.project.SetCurrentTimeline(timeline)
            file_name = timeline_name.replace(" ", "_")
            settings = {"TargetDir": str(OUT_DIR / "renders"), "CustomName": file_name}
            status = attempt(self.project.RenderWithQuickExport, preset, settings)
            deadline = time.monotonic() + RENDER_TIMEOUT_SECONDS
            while isinstance(status, dict) and status.get("JobStatus") == "Rendering" and time.monotonic() < deadline:
                time.sleep(0.25)
                status = self.project.GetRenderWithQuickExportStatus()
            found[timeline_name] = {
                "status": status, "file": file_name, "origin": timeline.GetStartFrame(),
                "items": describe_all(timeline.GetItemListInTrack("video", 1)),
            }
        return found


def delete_scratch(manager, project) -> dict:
    """A project can only be deleted once it is closed and another one is current."""
    placeholder = manager.CreateProject(PLACEHOLDER_NAME)
    found = {"closed": manager.CloseProject(project)}
    if PROJECT_NAME in manager.GetProjectListInCurrentFolder():
        found["deleted"] = manager.DeleteProject(PROJECT_NAME)
    found["placeholder_closed"] = manager.CloseProject(placeholder)
    found["projects_left"] = manager.GetProjectListInCurrentFolder()
    return found


def main() -> None:
    resolve = dvr.scriptapp("Resolve")
    if not resolve:
        sys.exit("Resolve is not reachable. Open it and check Preferences > System > General > External scripting.")
    manager = resolve.GetProjectManager()
    current = manager.GetCurrentProject()
    if current and (current.GetName() != EMPTY_PROJECT_NAME or current.GetTimelineCount()):
        sys.exit(f"Close the open project first, it is not empty: {current.GetName()}")
    if PROJECT_NAME in manager.GetProjectListInCurrentFolder():
        sys.exit(f"{PROJECT_NAME} already exists, delete it first")

    results["environment"] = {"python": sys.version.split()[0], "resolve": resolve.GetVersionString()}
    spike = Spike(resolve)
    steps = (
        spike.frame_rate, spike.import_media, spike.append_linked, spike.append_errors, spike.audio_routing,
        spike.exclude_backup, spike.mixed_rates, spike.library_items, spike.markers, spike.readback,
        spike.many_cuts, spike.exports, spike.render,
    )
    # The first three build what the others rely on. Naming steps limits a rerun to those.
    chosen = sys.argv[1:]
    for step in steps[:3] + tuple(step for step in steps[3:] if not chosen or step.__name__ in chosen):
        started = time.monotonic()
        try:
            results[step.__name__] = step()
        except Exception:
            results[step.__name__] = {"step_failed": traceback.format_exc()}
        print(f"{step.__name__}: {time.monotonic() - started:.1f}s", flush=True)
    results["cleanup"] = attempt(delete_scratch, manager, spike.project)
    (OUT_DIR / "results.json").write_text(json.dumps(results, indent=1, default=str), encoding="utf-8")


if __name__ == "__main__":
    main()