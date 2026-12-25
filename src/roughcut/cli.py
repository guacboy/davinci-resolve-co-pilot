"""Command line: roughcut <ingest|plan|build|cut|diff|profile> projects/<video_id>.yaml"""

import argparse
import sys
from pathlib import Path

from roughcut.config import Config, Project, check_folders, load_config, load_project
from roughcut.diff.classify import folder_kinds
from roughcut.diff.final_cut import make_final_cut
from roughcut.diff.report import compare
from roughcut.errors import PlanError, ProfileError, ResolveUnavailable, RoughcutError
from roughcut.ingest.index import index_recording
from roughcut.ingest.transcribe import Transcriber
from roughcut.media.probe import layout_warnings, probe_recording
from roughcut.media.recordings import find_recordings, list_recordings, list_videos
from roughcut.plan.spans import plan_spans
from roughcut.plan.store import latest_version, plan_in_name, save_new_version
from roughcut.plan.validate import validate_plan
from roughcut.planners.silence_baseline import make_plan
from roughcut.profiler.combine import style_distance
from roughcut.resolve.bridge import connect
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.otio import write_otio
from roughcut.resolve.read_timeline import read_timeline
from roughcut.schemas.chunk_index import ChunkIndex
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.recording import Recording


class Video:
    """One video and the files the commands exchange for it."""

    def __init__(self, config: Config, project: Project):
        self.config = config
        self.project = project
        self.workspace = config.workspace_dir / project.video_id
        self.index_path = self.workspace / "chunk_index.json"
        self.plans = self.workspace / "plans"

    def load_index(self) -> ChunkIndex:
        if not self.index_path.exists():
            raise PlanError(f"{self.index_path} does not exist, run the ingest command first")
        return ChunkIndex.load(self.index_path)


def ingest(video: Video) -> None:
    project = video.project
    paths = find_recordings(project.raw_footage_dir, project.recording_order)
    for skipped in set(list_recordings(project.raw_footage_dir)) - set(paths):
        print(f"skipped, not in recording_order: {skipped.name}")
    recordings = [probe_recording(path, f"rec{number:02d}") for number, path in enumerate(paths, start=1)]
    for recording in recordings:
        print(f"{recording.id} {recording.path.name}: {_clock(recording.duration)}, {recording.rate_name} fps")
    for warning in layout_warnings(recordings):
        print(f"warning: {warning}")

    settings = video.config
    transcriber = Transcriber(settings.transcription.model, settings.transcription.language)
    indexed = []
    for recording in recordings:
        print(f"listening to {recording.id}", flush=True)
        indexed.append(index_recording(recording, settings.dead_air, transcriber, video.workspace))
    ChunkIndex(video_id=project.video_id, recordings=indexed).save(video.index_path)
    print(f"index: {video.index_path}")


def plan(video: Video) -> None:
    index = video.load_index()
    edit_plan = make_plan(index, video.config.dead_air.padding_ms / 1000)
    path = save_new_version(edit_plan, video.plans)
    kept = sum(keep.end - keep.start for keep in edit_plan.keep)
    total = sum(item.recording.duration for item in index.recordings)
    print(f"plan: {path}")
    print(f"keeps {_clock(kept)} of {_clock(total)} in {len(edit_plan.keep)} cuts")


def build(video: Video, plan_path: Path | None = None) -> None:
    path = plan_path or latest_version(video.plans)
    recordings = [item.recording for item in video.load_index().recordings]
    edit_plan = _load_plan(video, path, recordings)

    spans = plan_spans(edit_plan, recordings)
    name = f"{edit_plan.video_id} {path.stem}"
    try:
        resolve = connect()
    except ResolveUnavailable as error:
        fallback = video.workspace / f"{path.stem}.otio"
        write_otio(fallback, name, spans)
        print(f"{error}\nwrote {fallback} instead")
        print(f"import it with File > Import > Timeline, into a project set to {spans[0].recording.rate_name} fps")
        return
    built = build_timeline(resolve, video.project.resolve_project_name, name, spans, video.workspace / "backups")
    print(f"built the timeline {built} with {len(spans)} cuts")


def diff(video: Video, plan_path: Path | None = None) -> None:
    index = video.load_index()
    recordings = [item.recording for item in index.recordings]
    timeline = read_timeline(connect(), video.project.resolve_project_name)
    path = plan_path or plan_in_name(timeline.name, video.plans)
    if not path:
        path = latest_version(video.plans)
        print(f"warning: the name {timeline.name} holds no plan, so the edit is compared with the newest one, {path.name}")
    edit_plan = _load_plan(video, path, recordings)
    final = make_final_cut(timeline, video.project.video_id, recordings, folder_kinds(video.config, video.project))
    report = compare(edit_plan, path.name, final, index)
    final_path, report_path = video.workspace / "final_cut.json", video.workspace / "diff_report.json"
    final.save(final_path)
    report.save(report_path)

    for name in sorted({clip.name for clip in final.clips if clip.kind == "unknown"}):
        print(f"warning: {name} is not in any configured folder")
    for name in sorted({clip.name for clip in final.clips if clip.kind == "unreadable"}):
        print(f"warning: {name} cannot be read, so footage inside it is missing from the labels")
    for item in recordings:
        if not any(kept.recording == item.id for kept in final.kept):
            print(f"warning: nothing of {item.path.name} is in the finished timeline")
    print(f"timeline: {final.timeline}, {_clock(report.kept_seconds)} of footage in {len(final.shown)} cuts")
    print(f"compared with {path.name}: {report.precision:.0%} of the plan stayed, {report.recall:.0%} of the edit was planned")
    print(f"labels: {final_path}")
    print(f"report: {report_path}")


def profile(config: Config, project: Project | None) -> None:
    """Measure the reference creators. With a project, also its finished video."""
    # These packages are optional and slow to load, so other commands work without them.
    try:
        from roughcut.profiler.measure import EXTENSIONS, make_target, profile_creator, profile_video
        from roughcut.profiler.separation import Separator
    except ImportError as error:
        raise ProfileError(f"{error.name} is missing, install the profiler packages as described in README.md") from error

    if not config.references:
        raise ProfileError("config.yaml lists no references, see config.example.yaml")
    finished = _finished_video(project, EXTENSIONS) if project else None
    folder = config.workspace_dir / "references"
    transcriber, separator = Transcriber(config.transcription.model, config.transcription.language), Separator()
    found, seen = [], {}
    for reference in config.references:
        measured = profile_creator(reference, folder / reference.creator, transcriber, separator, seen)
        if measured:
            found.append((measured, reference.weight))
            print(f"{reference.creator}: {len(measured.videos)} videos measured")
        else:
            print(f"warning: no usable video of {reference.creator}")
    if not found:
        raise ProfileError("no reference video could be measured")
    target = make_target(found)
    target.save(folder / "target_profile.json")
    print(f"target: {folder / 'target_profile.json'}")
    if not project:
        _print_metrics([(name, None, value) for name, value in target.metrics if name != "pacing" and value is not None])
        return

    workspace = config.workspace_dir / project.video_id
    own = profile_video(finished, workspace / "finished_profile.json", transcriber, separator)
    comparison = style_distance(project.video_id, own.metrics, target)
    comparison.save(workspace / "style_comparison.json")
    _print_metrics([(metric.name, metric.own, metric.target) for metric in comparison.metrics])
    print(f"style distance: {comparison.distance:.2f} (0 is the same style as the target, 1 is as far as possible)")


def _finished_video(project: Project, extensions: set[str]) -> Path:
    if not project.final_video_dir or not project.final_video_dir.is_dir():
        raise ProfileError("final_video_dir is not set or does not exist, so there is no finished video to compare")
    videos = list_videos(project.final_video_dir, extensions)
    if len(videos) != 1:
        raise ProfileError(f"{project.final_video_dir} needs exactly one finished video, found {len(videos)}")
    return videos[0]


def _print_metrics(rows: list[tuple[str, float | None, float]]) -> None:
    for name, own, target in rows:
        yours = "" if own is None else f"yours {own:<9g}"
        print(f"  {name.replace('_', ' '):<30}{yours}target {target:g}")


def _load_plan(video: Video, path: Path, recordings: list[Recording]) -> EditPlan:
    """Refuse a plan that is invalid or was made for other files than the ones on disk now."""
    edit_plan = EditPlan.load(path)
    if edit_plan.video_id != video.project.video_id:
        raise PlanError(f"{path} belongs to the video {edit_plan.video_id}")
    if edit_plan.recordings != recordings:
        raise PlanError(f"{path} was made for other recordings, run the plan command again")
    problems = validate_plan(edit_plan, recordings)
    # The files can change after ingest, and the plan is only right for the ones it was made from.
    problems += [f"{item.path.name}: changed since ingest" for item in recordings if probe_recording(item.path, item.id) != item]
    if problems:
        raise PlanError(f"{path} cannot be used:\n  " + "\n  ".join(problems))
    return edit_plan


def cut(video: Video) -> None:
    ingest(video)
    plan(video)
    build(video)


COMMANDS = {"ingest": ingest, "plan": plan, "build": build, "cut": cut, "diff": diff}
PROFILE = "profile"  # the only command that also works without a video


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="roughcut", description="Turn OBS recordings into a rough cut in Resolve.")
    parser.add_argument("command", choices=[*COMMANDS, PROFILE], help="cut runs ingest, plan and build, diff reads the finished edit, profile measures reference videos")
    parser.add_argument("project", type=Path, nargs="?", help="settings file of the video, projects/<video_id>.yaml (optional for profile)")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"), help="shared settings (default: config.yaml)")
    parser.add_argument("--plan", type=Path, help="build this plan, or compare the edit with it")
    options = parser.parse_args(arguments)
    if options.plan and options.command not in ("build", "diff"):
        parser.error("--plan only works with build and diff")
    if not options.project and options.command != PROFILE:
        parser.error(f"{options.command} needs the settings file of a video")
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # file names can hold characters the console cannot show
    try:
        config = load_config(options.config)
        project = load_project(options.project) if options.project else None
        if project:
            check_folders(config, project)
        if options.command == PROFILE:
            profile(config, project)
            return 0
        video = Video(config, project)
        if options.plan:
            COMMANDS[options.command](video, options.plan)
        else:
            COMMANDS[options.command](video)
    except RoughcutError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


def _clock(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{rest:02d}"


if __name__ == "__main__":
    sys.exit(main())
