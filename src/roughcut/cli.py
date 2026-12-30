"""Command line: roughcut <read|ingest|plan|build|cut|finish|diff|profile> projects/<video_id>.yaml, or roughcut <dashboard|library|dataset|train|evaluate>"""

import argparse
import sys
from contextlib import suppress
from functools import cache
from pathlib import Path

from roughcut.config import Config, Project, check_folders, load_config, load_project
from roughcut.diff.additions import report_lines
from roughcut.diff.classify import folder_kinds
from roughcut.diff.final_cut import make_final_cut
from roughcut.diff.report import compare
from roughcut.diff.voiceovers import find_takes
from roughcut.errors import ConfigError, OpenQuestion, PlanError, ProfileError, RecordingError, RoughcutError, TrainingError
from roughcut.evaluation.evaluate import evaluate_videos, table
from roughcut.ingest.chapters import chapter_text, make_chapters
from roughcut.ingest.index import index_recording
from roughcut.ingest.levels import mic_levels
from roughcut.ingest.loudness import find_silences
from roughcut.ingest.summaries import add_summaries
from roughcut.ingest.transcribe import Transcriber
from roughcut.media.edges import fit_box
from roughcut.media.music import measure_tune
from roughcut.media.probe import layout_warnings, probe_recording
from roughcut.media.recordings import find_recordings, list_recordings, list_videos
from roughcut.plan.music import Tune
from roughcut.plan.store import latest_version, plan_in_name, save_new_version
from roughcut.plan.subtitles import start_with_voice
from roughcut.plan.validate import validate_plan
from roughcut.plan.zooms import Highlight, View, detail_view, webcam_view
from roughcut.planners.local_planner import NAME as LOCAL
from roughcut.planners.local_planner import ask_about
from roughcut.planners.local_planner import make_plan as make_local_plan
from roughcut.planners.silence_baseline import NAME as SILENCE
from roughcut.profiler.combine import style_distance
from roughcut.profiler.policy import target_path, update_policy
from roughcut.resolve.bridge import connect
from roughcut.resolve.finish_timeline import edited_timeline, finish_timeline, marker_keys
from roughcut.resolve.read_timeline import read_timeline
from roughcut.schemas.base import Box
from roughcut.schemas.chunk_index import Chapter, ChunkIndex, RecordingIndex
from roughcut.schemas.edit_plan import EditPlan, Music, Subtitle, Zoom
from roughcut.schemas.evaluation import PlannerResult
from roughcut.schemas.final_cut import FinalCut, VoiceoverTake
from roughcut.schemas.recording import Recording
from roughcut.schemas.sound_library import SoundLibrary
from roughcut.style_guide import style_guide_version
from roughcut.training.dataset import write_dataset
from roughcut.video import Video, build_rough_cut, clock, scan_sounds, sound_folders, sound_list


def ingest(video: Video) -> None:
    project = video.project
    paths = find_recordings(project.raw_footage_dir, project.recording_order)
    for skipped in set(list_recordings(project.raw_footage_dir)) - set(paths):
        print(f"skipped, not in recording_order: {skipped.name}")
    recordings = [probe_recording(path, f"rec{number:02d}") for number, path in enumerate(paths, start=1)]
    for recording in recordings:
        print(f"{recording.id} {recording.path.name}: {clock(recording.duration)}, {recording.rate_name} fps")
    for warning in layout_warnings(recordings):
        print(f"warning: {warning}")

    settings = video.config
    transcriber = Transcriber(settings.transcription.model, settings.transcription.language)
    indexed = []
    for recording in recordings:
        print(f"listening to {recording.id}", flush=True)
        indexed.append(index_recording(recording, settings.dead_air, transcriber, video.workspace))
    del transcriber  # frees the graphics memory for the summaries
    ChunkIndex(video_id=project.video_id, recordings=indexed, chapters=_chapters(video, indexed)).save(video.index_path)
    print(f"index: {video.index_path}")


def _chapters(video: Video, indexed: list[RecordingIndex]) -> list[Chapter]:
    blocks = video.blocks(indexed)
    chapters = make_chapters(indexed, blocks)
    texts = [chapter_text(chapter, blocks[chapter.recording]) for chapter in chapters]
    try:
        known = video.load_index().chapters
    except PlanError:
        known = []  # the first run, or an index from an older version
    return add_summaries(chapters, texts, known, video.config.summarizer)


def plan(video: Video, planner: str = SILENCE) -> None:
    index = video.load_index()
    edit_plan = video.draft(index)
    if planner == LOCAL:
        footage = video.footage(index)
        model, answers = ask_about(video, index, edit_plan, footage)
    path = save_new_version(edit_plan, video.plans)
    if planner == LOCAL:
        edit_plan = make_local_plan(edit_plan, path.name, model, answers, footage)
        problems = validate_plan(edit_plan, edit_plan.recordings, video.sfx_parts(edit_plan))
        for problem in problems:
            print(f"warning: {problem}")
        path = save_new_version(edit_plan, video.plans)
        print(f"{len(edit_plan.edits)} blocks cut, {len(edit_plan.sfx)} sound effects, {len(edit_plan.voiceovers)} places for a voiceover")
    kept = sum(keep.end - keep.start for keep in edit_plan.keep)
    total = sum(item.recording.duration for item in index.recordings)
    print(f"plan: {path}")
    print(f"keeps {clock(kept)} of {clock(total)} in {len(edit_plan.keep)} cuts")


def build(video: Video, plan_path: Path | None = None) -> None:
    print(build_rough_cut(video, plan_path, connect))


def _plan_of(video: Video, timeline_name: str, recordings: list[Recording], plan_path: Path | None) -> tuple[Path, EditPlan]:
    """The plan a timeline was built from."""
    path = plan_path or plan_in_name(timeline_name, video.plans)
    if not path:
        path = latest_version(video.plans)
        print(f"warning: the name {timeline_name} holds no plan, so the newest one is used, {path.name}")
    return path, video.load_plan(path, recordings, needs_sounds=False)


def finish(video: Video, plan_path: Path | None = None) -> None:
    """Carry out the zooms, the music and the subtitles of the plan on a copy of the timeline that is open."""
    recordings = [item.recording for item in video.load_index().recordings]
    resolve = connect()
    timeline = edited_timeline(resolve, video.project.resolve_project_name)
    path, edit_plan = _plan_of(video, timeline.GetName(), recordings, plan_path)
    planned = {"zooms": edit_plan.zooms, "pieces of music": edit_plan.music, "subtitles": edit_plan.subtitles}
    if not any(planned.values()):
        raise PlanError(f"{path.name} has no zooms, music or subtitles with exact instructions, so there is nothing to carry out")
    markers = marker_keys(timeline)
    left = {what: [note for note in notes if note.key in markers] for what, notes in planned.items()}
    for what, notes in planned.items():
        if len(left[what]) < len(notes):
            print(f"{len(notes) - len(left[what])} {what} are left out, because their markers are gone")
    if not any(left.values()):
        return
    wanted, music, subtitles = left.values()
    webcam = video.project.webcam
    if not webcam and any(zoom.box is None for zoom in wanted):
        raise OpenQuestion(_webcam_question(video, recordings))
    views = [(zoom, _view(zoom, webcam, recordings)) for zoom in wanted]
    finished = finish_timeline(
        resolve, video.project.resolve_project_name, timeline, [(zoom, view) for zoom, view in views if view],
        recordings, video.workspace / "backups", music, _tunes(video, music), _heard(video, subtitles, recordings),
    )
    if finished.timeline:
        print(f"made the timeline {finished.timeline} with {finished.zooms} zooms, {finished.music} pieces of music and {finished.subtitles} subtitles. {timeline.GetName()} is unchanged")
    else:
        print("nothing could be added, so there is no new timeline")
    if finished.partial:
        print("only partly carried out:")
    for note, reason in finished.partial:
        print(f"  {_note_line(note)}: {'a part of it was left out, ' if isinstance(note, Zoom) else ''}{reason}")
    skipped = finished.skipped + [(zoom, "the webcam already has that size") for zoom, view in views if not view]
    if skipped:
        print("not carried out, the markers are still there:")
    for note, reason in sorted(skipped, key=lambda entry: (entry[0].recording, entry[0].start)):
        print(f"  {_note_line(note)}: {reason}")


def _note_line(note: Zoom | Music | Subtitle) -> str:
    what = note.file if isinstance(note, Music) else f"{note.size} zoom" if isinstance(note, Zoom) else f'subtitle "{note.lines[0].text}"'
    return f"{what} on {note.id} ({note.recording} {clock(note.start)})"


def _view(zoom: Zoom, webcam: Box | None, recordings: list[Recording]) -> View | Highlight | None:
    if zoom.size == "detail":
        return detail_view(zoom.box)
    if zoom.size == "highlight":
        print(f"looking for the edges of the highlight on {zoom.id}", flush=True)
        recording = next(item for item in recordings if item.id == zoom.recording)
        return Highlight(fit_box(recording, zoom.start, zoom.end, zoom.box))
    return webcam_view(webcam, zoom.size)


def _heard(video: Video, subtitles: list[Subtitle], recordings: list[Recording]) -> list[Subtitle]:
    """The subtitles, starting when the voice does."""
    spoken = {item.recording for item in subtitles}
    silences = {}
    for recording in recordings:
        if recording.id in spoken:
            with suppress(RecordingError):  # without a mic that can be read, the words decide
                silences[recording.id] = find_silences(mic_levels(recording, video.workspace), video.config.dead_air.mic_silence_db)
    return [start_with_voice(item, silences.get(item.recording, [])) for item in subtitles]


def _tunes(video: Video, music: list[Music]) -> dict[str, Tune]:
    """The files that are there and can be heard."""
    folder, files = video.config.library.music_dir, {item.file for item in music}
    return {file: tune for file in files if (folder / file).is_file() and (tune := measure_tune(folder / file))}


def _webcam_question(video: Video, recordings: list[Recording]) -> str:
    box, picture = None, video.workspace / "webcam.jpg"
    # OpenCV is slow to load, and other commands work without it.
    with suppress(ImportError):
        from roughcut.media.webcam import draw_webcam, find_webcam

        print("looking for the webcam", flush=True)
        box = find_webcam(recordings)
    if not box or not draw_webcam(recordings, box, picture):
        return (
            "One question before the zooms can be added: where is your webcam? The webcam was not found in the recordings.\n"
            "Add a line like this to the settings file of the video (the .yaml file in your command), then run finish again. The numbers are the left, top, right and bottom edge in percent of the picture:\n"
            "webcam: [75, 75, 100, 100]"
        )
    return (
        "One question before the zooms can be added: is this your webcam?\n"
        f"Look at the yellow box in {picture}\n"
        "If it fits, add this line to the settings file of the video (the .yaml file in your command) and run finish again. You only do this once per video:\n"
        f"webcam: {box}\n"
        "If it does not fit, change the numbers first. They are the left, top, right and bottom edge in percent of the picture."
    )


def diff(video: Video, plan_path: Path | None = None) -> None:
    index = video.load_index()
    recordings = [item.recording for item in index.recordings]
    timeline = read_timeline(connect(), video.project.resolve_project_name)
    print(f"reading the open timeline: {timeline.name}", flush=True)
    path, edit_plan = _plan_of(video, timeline.name, recordings, plan_path)
    final = make_final_cut(timeline, video.project.video_id, recordings, folder_kinds(video.config, video.project))
    voiceovers = _voiceovers(video, final)
    guide = style_guide_version(video.config.workspace_dir)
    final = final.model_copy(update={"voiceovers": voiceovers, "style_guide_version": guide})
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
    print(f"timeline: {final.timeline}, {clock(report.kept_seconds)} of footage in {len(final.shown)} cuts")
    if not (report.removed_count or report.restored_count or report.repeated_count or report.reordered):
        print("warning: the footage is cut exactly like the plan. If this is not your final edit, open that one in Resolve and run diff again")
    print(f"compared with {path.name}: {report.precision:.0%} of the plan stayed, {report.recall:.0%} of the edit was planned")
    for line in report_lines(report):
        print(line)
    print(f"labels: {final_path}")
    print(f"report: {report_path}")


def _voiceovers(video: Video, final: FinalCut) -> list[VoiceoverTake]:
    folder = video.project.voiceover_dir
    if not folder or not any(clip.kind == "voiceover" for clip in final.clips):
        return []
    print("listening to the voiceovers", flush=True)
    transcriber = Transcriber(video.config.transcription.model, video.config.transcription.language)
    return find_takes(final.clips, folder, video.workspace / "transcripts" / "voiceovers", transcriber)


def library(config: Config) -> None:
    """List the sound effects and the music, and suggest tags when the packages for it are installed."""
    try:
        from roughcut.ingest.sound_tags import Listener, add_suggestions
    except ImportError as error:
        add_suggestions = None
        print(f"no tags are suggested, because {error.name} is missing. README.md says how to install it")
    else:
        load = cache(Listener)  # one model for both lists
    for kind, name in (("sfx", "sound effects"), ("music", "music files")):
        problems = scan_sounds(config, kind)[1]
        path = sound_list(config, kind)
        if add_suggestions:
            try:
                problems += add_suggestions(path, sound_folders(config)[kind], kind, load)
            except OSError as error:  # without internet, the first download fails
                problems.append(f"no tags are suggested: {' '.join(str(error).split())}")
                add_suggestions = None  # the other list has the same problem
        for problem in problems:
            print(f"warning: {problem}")
        sounds = SoundLibrary.load(path).sounds
        tagged, suggested = sum(bool(sound.tag) for sound in sounds), sum(sound.tag is None and bool(sound.suggestion) for sound in sounds)
        print(f"{len(sounds)} {name}, {tagged} with your tag, {suggested} with a suggested one: {path}")


def _all_videos(config: Config, config_path: Path) -> list[Video]:
    videos = []
    for path in sorted((config_path.absolute().parent / "projects").glob("*.yaml")):
        try:
            project = load_project(path)
            check_folders(config, project)
        except ConfigError as error:
            print(f"warning: {error}")
            continue
        videos.append(Video(config, project))
    return videos


def dataset(config: Config, videos: list[Video]) -> None:
    """Write the training examples of all finished edits."""
    path = config.workspace_dir / "training" / "dataset.jsonl"
    counts, problems = write_dataset(videos, path)
    for problem in problems:
        print(f"skipped {problem}")
    print(f"{sum(counts.values())} examples from {len(counts)} videos: {path}")


def train(config: Config, videos: list[Video]) -> None:
    """Teach the local planner how the finished videos were edited."""
    if not config.trainer:
        raise TrainingError("config.yaml has no trainer, see config.example.yaml")
    try:
        from roughcut.training.run import train_planner
    except ImportError as error:
        raise TrainingError(f"{error.name} is missing. README.md says how to install what training needs") from error
    adapter, problems = train_planner(config.trainer, videos, config.workspace_dir / "training")
    for problem in problems:
        print(f"skipped {problem}")
    print(f"trained: {adapter}\nto use it, write this path into local_planner.adapter in config.yaml. "
          f"local_planner.model has to be made from {config.trainer.model.name}")


def _track(config: Config, summary: list[PlannerResult]) -> None:
    """Keep the numbers of every evaluation, so progress can be seen over time."""
    try:
        from roughcut.training.tracking import log, tracked
    except ImportError as error:
        print(f"this evaluation is not added to the history, because {error.name} is missing. README.md says how to install it")
        return
    for line in summary:
        numbers = line.model_dump(exclude={"planner", "model", "videos"})
        parameters = {"planner": line.planner, "model": line.model or "none", "videos": ", ".join(line.videos)}
        try:
            with tracked(config.workspace_dir / "training", "evaluation", line.planner, parameters):
                log(numbers)
        except TrainingError as error:
            print(f"warning: this evaluation is not added to the history: {error}")
            return


def evaluate(config: Config, videos: list[Video]) -> None:
    """Compare all plans with the finished edits."""
    folder = config.workspace_dir / "evaluation"
    evaluation, problems = evaluate_videos(videos)
    for problem in problems:
        print(f"warning: {problem}")
    evaluation.save(folder / "results.json")
    results = table(evaluation.summary)
    (folder / "results.md").write_text(results + "\n", encoding="utf-8")
    print(f"{results}\nresults: {folder}")
    _track(config, evaluation.summary)
    count = len({result.video_id for result in evaluation.videos if result.is_held_out})
    if count < FEW_VIDEOS:
        print(f"held out videos: {count}. That is too few to judge a planner")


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
    target.save(target_path(config.workspace_dir))
    print(f"target: {target_path(config.workspace_dir)}")
    if not project:
        print(f"aims for the next video: {update_policy(config.workspace_dir, target)}")
        _print_metrics([(name, None, value) for name, value in target.metrics if name != "pacing" and value is not None])
        return

    workspace = config.workspace_dir / project.video_id
    own = profile_video(finished, workspace / "finished_profile.json", transcriber, separator)
    comparison = style_distance(project.video_id, own.metrics, target)
    comparison.save(workspace / "style_comparison.json")
    print(f"aims for the next video: {update_policy(config.workspace_dir, target)}")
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


def read(video: Video) -> None:
    """Prepare the footage for the director. A plan that still fits stays the newest one."""
    ingest(video)
    try:
        version = video.current_plan(video.load_index())[0]
    except PlanError as error:
        print(f"making a new draft: {error}")
        plan(video)
    else:
        print(f"ready, the newest plan is version {version}")


def cut(video: Video) -> None:
    ingest(video)
    plan(video)
    build(video)


COMMANDS = {"read": read, "ingest": ingest, "plan": plan, "build": build, "cut": cut, "finish": finish, "diff": diff}
WITH_PLAN = ("build", "finish", "diff")
FOR_ALL_VIDEOS = {"dataset": dataset, "train": train, "evaluate": evaluate}
FEW_VIDEOS = 3
PROFILE, LIBRARY, DASHBOARD = "profile", "library", "dashboard"
WITHOUT_VIDEO = (PROFILE, LIBRARY, DASHBOARD, *FOR_ALL_VIDEOS)


def main(arguments: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="roughcut", description="Turn OBS recordings into a rough cut in Resolve.")
    parser.add_argument("command", choices=[*COMMANDS, *WITHOUT_VIDEO], help="dashboard opens a window to set up your videos, read runs ingest and makes a draft when there is no plan that fits, cut runs ingest, plan and build, finish adds the zooms, the music and the subtitles to a copy of your edited timeline, diff reads the finished edit, profile measures reference videos, library lists your sounds, dataset collects training examples, train teaches the local model, evaluate compares plans with finished edits")
    parser.add_argument("project", type=Path, nargs="?", help="settings file of the video, projects/<video_id>.yaml (optional for profile, unused for dashboard, library, dataset, train and evaluate)")
    parser.add_argument("--config", type=Path, default=Path("config.yaml"), help="shared settings (default: config.yaml)")
    parser.add_argument("--plan", type=Path, help="build this plan, carry out its zooms, music and subtitles, or compare the edit with it")
    parser.add_argument("--planner", choices=[SILENCE, LOCAL], default=SILENCE, help="for plan: remove only silence, or let the local model decide")
    options = parser.parse_args(arguments)
    if options.planner != SILENCE and options.command != "plan":
        parser.error("--planner only works with plan")
    if options.plan and options.command not in WITH_PLAN:
        parser.error("--plan only works with build, finish and diff")
    if not options.project and options.command not in WITHOUT_VIDEO:
        parser.error(f"{options.command} needs the settings file of a video")
    for stream in (sys.stdout, sys.stderr):
        stream.reconfigure(errors="replace")  # file names can hold characters the console cannot show
    try:
        if options.command == DASHBOARD:  # also works before config.yaml exists
            from roughcut.dashboard.__main__ import run_dashboard

            run_dashboard(options.config)
            return 0
        config = load_config(options.config)
        project = load_project(options.project) if options.project else None
        if project:
            check_folders(config, project)
        if options.command == LIBRARY:
            library(config)
            return 0
        if options.command in FOR_ALL_VIDEOS:
            FOR_ALL_VIDEOS[options.command](config, _all_videos(config, options.config))
            return 0
        if options.command == PROFILE:
            profile(config, project)
            return 0
        video = Video(config, project)
        if options.command == "plan":
            plan(video, options.planner)
        elif options.plan:
            COMMANDS[options.command](video, options.plan)
        else:
            COMMANDS[options.command](video)
    except OpenQuestion as question:
        print(question)
        return 1
    except RoughcutError as error:
        print(f"error: {error}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
