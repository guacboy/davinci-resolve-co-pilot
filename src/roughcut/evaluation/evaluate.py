"""Compare plans of all planners with the user's finished edits."""

from collections.abc import Iterable
from statistics import mean

from roughcut.diff.additions import compare_sounds, seconds_away, used_sounds
from roughcut.diff.report import compare
from roughcut.errors import PlanError
from roughcut.plan.store import all_versions
from roughcut.plan.validate import validate_plan
from roughcut.schemas.chunk_index import ChunkIndex
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.evaluation import Agreement, Evaluation, PlannerResult, VideoResult
from roughcut.schemas.final_cut import FinalCut
from roughcut.training.dataset import FinishedVideo, finished_videos, nothing_finished, recorded_ns
from roughcut.training.split import held_out, trained_videos
from roughcut.video import Video

SOUND_SECONDS = 1.0  # a sound effect this close to one in the finished edit counts as right
VOICEOVER_SECONDS = 5.0
SECONDS_PER_EDIT = 10.0  # an assumption about how long one cut, move or sound takes the user, not a measurement


def evaluate_videos(videos: list[Video]) -> tuple[Evaluation, list[str]]:
    """Every video with a finished edit. The table only counts the held out ones."""
    finished, problems = finished_videos(videos)
    if not finished:
        raise nothing_finished(problems)
    unseen = held_out({name: recorded_ns(edit.index) for name, edit in finished.items()})
    trained = trained_videos(videos[0].config.workspace_dir / "training")
    problems += [f"{name}: a model was trained on it, so it is not counted in the table" for name in sorted(unseen & trained)]
    unseen -= trained
    results = []
    for name, edit in finished.items():
        found, notes = _evaluate_video(edit, name in unseen)
        results += found
        problems += [f"{name}: {note}" for note in notes]
    summary = summarize(results)
    return Evaluation(videos=results, summary=summary), problems + unfair(summary)


def _evaluate_video(finished: FinishedVideo, is_held_out: bool) -> tuple[list[VideoResult], list[str]]:
    """The newest valid plan of every planner and model, and how often each of them made an invalid one."""
    index, final = finished.index, finished.final
    newest: dict[tuple[str, str | None], EditPlan] = {}
    names, tried, failed, problems = {}, {}, {}, []
    for path in all_versions(finished.video.plans):
        try:
            plan = EditPlan.load(path)
        except PlanError as error:
            problems.append(str(error))
            continue
        if plan.recordings != final.recordings:
            problems.append(f"{path.name} was made for other recordings and is not compared")
            continue
        key = (plan.planner.name, plan.planner.model)
        tried[key] = tried.get(key, 0) + 1
        # Sounds that were deleted from the library since then are no mistake of the planner.
        if validate_plan(plan, plan.recordings, {sound.file for sound in plan.sfx}):
            failed[key] = failed.get(key, 0) + 1
        else:
            newest[key], names[key] = plan, path.name
    results = [
        _compare(plan, names[key], final, index, is_held_out, failed.get(key, 0) / tried[key]) for key, plan in newest.items()
    ]
    for name, model in (key for key in failed if key not in newest):
        problems.append(f"no plan of {name}{f' with {model}' if model else ''} is valid")
        nothing = Agreement(precision=None, recall=None, f1=None)
        results.append(VideoResult(
            video_id=final.video_id, plan=None, planner=name, model=model, is_held_out=is_held_out, keep=nothing, cut=nothing, sfx=nothing,
            voiceovers=nothing, scripts_rewritten=None, manual_edits=None, failure_rate=1.0, minutes_saved=None,
        ))
    return results, problems


def _compare(plan: EditPlan, name: str, final: FinalCut, index: ChunkIndex, is_held_out: bool, failure_rate: float) -> VideoResult:
    report = compare(plan, name, final, index)
    raw = sum(recording.duration for recording in final.recordings)
    both = report.precision * report.planned_seconds
    cut_by_both = raw - report.planned_seconds - report.kept_seconds + both

    changes = compare_sounds(plan.sfx, final.clips)
    right = sum(change.change in ("kept", "moved") and abs(change.moved_by) <= SOUND_SECONDS for change in changes)
    used = sum(change.change != "removed" for change in changes)
    changed_sounds = sum(change.change != "kept" for change in changes)

    away = sorted(
        (seconds_away(take, item, final.clips), i, j) for i, item in enumerate(plan.voiceovers) for j, take in enumerate(final.voiceovers)
    )
    planned, spoken = set(), set()
    for seconds, i, j in away:
        if seconds <= VOICEOVER_SECONDS and i not in planned and j not in spoken:
            planned.add(i)
            spoken.add(j)
    changed_scripts = len(plan.voiceovers) + len(final.voiceovers) - 2 * len(planned)

    edits = report.removed_count + report.restored_count + changed_sounds + changed_scripts
    from_nothing = len(final.shown) + len(used_sounds(final.clips)) + len(final.voiceovers)
    rewritten = [script.rewritten for script in report.scripts if script.rewritten is not None]
    return VideoResult(
        video_id=final.video_id, plan=name, planner=plan.planner.name, model=plan.planner.model, is_held_out=is_held_out,
        keep=Agreement.from_amounts(both, report.planned_seconds, report.kept_seconds),
        cut=Agreement.from_amounts(cut_by_both, raw - report.planned_seconds, raw - report.kept_seconds),
        sfx=Agreement.from_amounts(right, len(plan.sfx), used), voiceovers=Agreement.from_amounts(len(planned), len(plan.voiceovers), len(final.voiceovers)),
        scripts_rewritten=mean(rewritten) if rewritten else None, manual_edits=edits, failure_rate=failure_rate,
        minutes_saved=round((from_nothing - edits) * SECONDS_PER_EDIT / 60, 1),
    )


def summarize(results: Iterable[VideoResult]) -> list[PlannerResult]:
    """One line per planner and model, over the videos that were held out."""
    groups: dict[tuple[str, str | None], list[VideoResult]] = {}
    for result in results:
        if result.is_held_out:
            groups.setdefault((result.planner, result.model), []).append(result)

    def average(values: Iterable[float | None]) -> float | None:
        known = [value for value in values if value is not None]
        return round(mean(known), 4) if known else None

    return [
        PlannerResult(
            planner=planner, model=model, videos=sorted(result.video_id for result in group),
            keep_f1=average(result.keep.f1 for result in group), cut_f1=average(result.cut.f1 for result in group),
            sfx_f1=average(result.sfx.f1 for result in group), voiceover_f1=average(result.voiceovers.f1 for result in group),
            scripts_rewritten=average(result.scripts_rewritten for result in group), manual_edits=average(result.manual_edits for result in group),
            failure_rate=average(result.failure_rate for result in group), minutes_saved=average(result.minutes_saved for result in group),
        )
        for (planner, model), group in groups.items()
    ]


def unfair(summary: list[PlannerResult]) -> list[str]:
    """Why lines of the table cannot be compared with each other."""
    warnings = []
    if len({tuple(line.videos) for line in summary}) > 1:
        warnings.append("the planners were not run on the same videos, so their lines cannot be compared directly")
    for planner in sorted({line.planner for line in summary}):
        models = [line.model or "unknown" for line in summary if line.planner == planner]
        if len(models) > 1:
            warnings.append(f"{planner} used more than one model ({', '.join(models)}), compare only plans of the same one")
    return warnings


def table(summary: list[PlannerResult]) -> str:
    """Markdown for the README. A dash means there was nothing to measure."""
    columns = {
        "keep F1": lambda line: line.keep_f1, "cut F1": lambda line: line.cut_f1, "sfx F1": lambda line: line.sfx_f1,
        "voiceover F1": lambda line: line.voiceover_f1, "scripts rewritten": lambda line: line.scripts_rewritten,
        "manual edits": lambda line: line.manual_edits, "invalid plans": lambda line: line.failure_rate, "minutes saved": lambda line: line.minutes_saved,
    }
    rows = [["planner", "model", "videos", *columns]]
    rows.append(["---"] * len(rows[0]))
    for line in summary:
        values = (read(line) for read in columns.values())
        rows.append([line.planner, line.model or "-", str(len(line.videos)), *("-" if value is None else f"{value:.2f}" for value in values)])
    return "\n".join(f"| {' | '.join(row)} |" for row in rows)
