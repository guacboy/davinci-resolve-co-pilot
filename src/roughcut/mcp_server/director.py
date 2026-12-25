"""What the director can see and do. Plain text in and out, without any MCP code."""

import json
import threading
from collections.abc import Callable, Iterable
from contextlib import suppress
from datetime import datetime
from pathlib import Path

from roughcut.config import load_config, load_project, check_folders
from roughcut.errors import ConfigError, PlanError, RoughcutError
from roughcut.intervals import Interval, subtract
from roughcut.plan.blocks import Block, in_chapter, segments_version
from roughcut.plan.patch import Footage, apply_edits, place_marker, read_edits, read_markers
from roughcut.plan.store import latest_version, save_new_version
from roughcut.plan.validate import validate_plan
from roughcut.planners.silence_baseline import make_plan
from roughcut.profiler.policy import policy_path, target_path
from roughcut.schemas.chunk_index import Chapter, ChunkIndex, RecordingIndex
from roughcut.schemas.diff_report import Change, DiffReport
from roughcut.schemas.edit_plan import EditPlan, Planner
from roughcut.schemas.style_policy import StylePolicy
from roughcut.schemas.style_profile import CreatorProfile, Metrics, TargetProfile
from roughcut.video import Video, build_rough_cut, clock

PLANNER = "claude_director"
LONGEST_ANSWER = 14000  # characters, about 3500 tokens. Longer answers come in parts.
CHARACTERS_PER_TOKEN = 4  # a common estimate for English text
EXCERPT = 100  # characters of a chapter without a summary
MOST_NOTES, LONGEST_NOTE = 10, 300
MOST_PROBLEMS = 30
HARDLY_KEPT = 0.5  # seconds of a gap that are not worth a line
KEPT, CUT = 0.9, 0.1  # share of a block that is kept, for blocks shown as fully kept or cut


class Director:
    """Every method is one tool. The state is only in files, so a new chat can go on where the last one stopped."""

    def __init__(self, config_path: Path, connect: Callable):
        self.config_path = config_path
        self.connect = connect
        self.lock = threading.Lock()  # tools can be called at the same moment, and plan versions must stay in order

    def call(self, tool: str, video_id: str, **arguments) -> str:
        """Run a tool and log how much text went in and out."""
        with self.lock:
            video = self._video(video_id)
            try:
                answer = getattr(self, f"_{tool}")(video, **arguments)
            except RoughcutError as error:
                _log(video, tool, arguments, str(error))
                raise
            _log(video, tool, arguments, answer)
            return answer

    def _video(self, video_id: str) -> Video:
        """Settings are read on every call, so a new video needs no restart."""
        config = load_config(self.config_path)
        found, known, broken = [], [], []
        for path in sorted((self.config_path.absolute().parent / "projects").glob("*.yaml")):
            try:
                project = load_project(path)
            except ConfigError as error:
                broken.append(str(error))
                continue
            known.append(project.video_id)
            if project.video_id == video_id:
                found.append(project)
        if len(found) > 1:
            raise ConfigError(f"{len(found)} files in the projects folder use the video_id {video_id}, each video needs its own")
        if found:
            check_folders(config, found[0])
            return Video(config, found[0])
        problems = "".join(f"\n{problem}" for problem in broken)
        raise ConfigError(f"no video {video_id[:80]!r}. Known videos: {', '.join(known) or 'none'}{problems}")

    def _get_chunk_index(self, video: Video, start_at: str | None = None) -> str:
        index = video.load_index()
        if not index.chapters:
            raise PlanError("the index has no chapters, run the ingest command again")
        version, plan, footage = _current_plan(video, index)
        kept = _kept_ranges(plan)
        rows = [(chapter.id, _chapter_row(chapter, index, footage, kept)) for chapter in index.chapters]
        lengths = ", ".join(f"{item.recording.id} {clock(item.recording.duration)}" for item in index.recordings)
        header = [
            f"{index.video_id}, plan version {version} by {plan.planner.name}: {_result(plan, video)}",
            f"recordings: {lengths}",
            "chapter, recording, range, kept time, loud moments of voice and game, summary",
        ]
        if plan.edits:
            header.insert(1, f"{len(plan.edits)} blocks edited, {len(plan.markers)} markers. Notes: {' / '.join(plan.notes) or 'none'}")
        return _in_parts(header, rows, start_at)

    def _get_chunk(self, video: Video, chapter_id: str, start_at: str | None = None) -> str:
        index = video.load_index()
        chapter = next((chapter for chapter in index.chapters if chapter.id == chapter_id), None)
        if not chapter:
            raise PlanError(f"{chapter_id[:40]} does not exist, chapters go from {index.chapters[0].id} to {index.chapters[-1].id}" if index.chapters else "the index has no chapters, run the ingest command again")
        version, plan, footage = _current_plan(video, index)
        kept = _kept_ranges(plan)[chapter.recording]
        item = next(item for item in index.recordings if item.recording.id == chapter.recording)
        edited = {edit.id for edit in plan.edits}
        marked = {marker.id for marker in plan.markers}
        rows, hidden, hidden_seconds = [], 0, 0.0
        for block in footage.blocks.values():
            if not in_chapter(block, chapter):
                continue
            if block.is_gap and block.id not in edited and _overlap(block, kept) < max(HARDLY_KEPT, CUT * (block.end - block.start)):
                hidden, hidden_seconds = hidden + 1, hidden_seconds + block.end - block.start
                continue
            rows.append((block.id, _block_row(block, item, kept, block.id in marked)))
        header = [
            f"{chapter.id}, plan version {version}. IDs below start with {chapter.recording}_ (write {chapter.recording}_seg_0001)",
            "ID, start, seconds, flags (V loud voice, G loud game, S scene change, M has a marker, CUT, PART = only that much is kept), words",
        ]
        if hidden:
            header.append(f"{hidden} silent gaps ({clock(hidden_seconds)}) are already cut and not listed")
        return _in_parts(header, rows, start_at)

    def _patch_plan(
        self, video: Video, version: int, model: str, edits: list[dict], markers: list[dict],
        remove_markers: list[str], notes: list[str] | None,
    ) -> str:
        if not model.strip():
            raise PlanError("model is empty, give the name of the model you are running as")
        index = video.load_index()
        current, plan, footage = _current_plan(video, index)
        if version != current:
            raise PlanError(f"version {version} is not the newest plan, that is version {current}. Look at what changed before you patch it")
        requested, problems = read_edits(edits, footage)
        wanted, marker_problems = read_markers(markers, footage)
        problems += marker_problems + _note_problems(notes)
        merged = {edit.id: edit for edit in plan.edits} | requested
        chosen = [merged[name] for name in footage.blocks if merged.get(name)]
        current_path = latest_version(video.plans)
        draft_name = plan.draft or current_path.name
        keep = apply_edits(EditPlan.load(video.plans / draft_name).keep, chosen, footage)

        placed = {(marker.id, marker.kind): marker.note for marker in plan.markers if marker.id not in remove_markers}
        placed |= {(request.id, request.kind): request.note for request in wanted}
        problems += [f"{name[:40]}: has no marker to remove" for name in remove_markers if name not in {marker.id for marker in plan.markers}]
        changed = plan.model_copy(update={
            "planner": Planner(name=PLANNER, model=model.strip()), "keep": keep, "edits": chosen,
            "markers": [place_marker(name, kind, note, keep, footage) for (name, kind), note in placed.items()],
            "notes": plan.notes if notes is None or _note_problems(notes) else notes,
            "padding": footage.padding, "draft": draft_name, "parent": current_path.name,
            "segments_version": segments_version(footage.blocks.values()),
        })
        lines = []
        if (changed.edits, changed.markers, changed.notes) == (plan.edits, plan.markers, plan.notes):
            lines.append(f"nothing changed, version {current} is still the newest")
        else:
            save_new_version(changed, video.plans, current + 1)
            lines.append(f"saved version {current + 1}: {_result(changed, video)}")
            problems += validate_plan(changed, changed.recordings)
        if plan.planner.name == PLANNER and plan.planner.model != changed.planner.model:
            lines.append(f"warning: version {current} was made by {plan.planner.model}, plans of two models cannot be compared fairly")
        if problems:
            lines += ["fix only these:", *problems[:MOST_PROBLEMS]]
            if len(problems) > MOST_PROBLEMS:
                lines.append(f"and {len(problems) - MOST_PROBLEMS} more")
        return "\n".join(lines)

    def _validate_plan(self, video: Video) -> str:
        index = video.load_index()
        version, plan, _ = _current_plan(video, index)
        video.load_plan(latest_version(video.plans), [item.recording for item in index.recordings])
        return f"version {version} is valid: {_result(plan, video)}, {len(plan.markers)} markers"

    def _build_timeline(self, video: Video) -> str:
        _current_plan(video, video.load_index())
        return f"{build_rough_cut(video, None, self.connect)}\ntext exchanged for this video so far: about {_tokens_so_far(video)} tokens"

    def _get_style_policy(self, video: Video) -> str:
        path = policy_path(video.config.workspace_dir)
        if not path.exists():
            return "There are no measured targets yet (they come from the command roughcut profile). Follow the style guide alone."
        policy = StylePolicy.load(path)
        columns = [("aim", policy.aim)]
        if policy.current:
            columns = [(f"now (newest {policy.current_videos} videos)", policy.current), *columns, ("target", policy.target)]
            header = "Aim for the aim column in this video. It is one step from the user's current style towards the target."
        else:
            header = "The user has no finished videos to measure yet, so the aim is the target itself. Treat it as a direction, not a quota."
        return _table(header, columns)

    def _get_reference_profile(self, video: Video) -> str:
        path = target_path(video.config.workspace_dir)
        if not path.exists():
            return "No reference videos are measured yet (command: roughcut profile)."
        target = TargetProfile.load(path)
        columns = []
        for creator in target.creators:
            profile = CreatorProfile.load(path.parent / creator.creator / "reference_profile.json")
            columns.append((f"{creator.creator} ({len(profile.videos)} videos, weight {creator.weight:g})", profile.metrics))
        if len(columns) > 1:
            columns.append(("target", target.metrics))
        return _table("Measured from finished videos of creators the user likes.", columns)

    def _get_last_diff_report(self, video: Video) -> str:
        reports = sorted(video.config.workspace_dir.glob("*/diff_report.json"), key=lambda path: path.stat().st_mtime)
        if not reports:
            return "No finished edit has been compared with its plan yet."
        report = DiffReport.load(reports[-1])
        lines = [
            f"{report.video_id}, {report.plan} by {report.planner} {report.planner_model or ''}".rstrip(),
            f"planned {clock(report.planned_seconds)}, the user kept {clock(report.kept_seconds)}",
            f"{report.precision:.0%} of the plan stayed, {report.recall:.0%} of the finished edit was planned",
            f"added by the user: {', '.join(f'{count} {kind}' for kind, count in report.added.items()) or 'nothing'}",
            f"cut by the user: {report.removed_count} parts, the longest ones:", *map(_change_row, report.removed),
            f"brought back by the user: {report.restored_count} parts, the longest ones:", *map(_change_row, report.restored),
        ]
        return "\n".join(lines)[:LONGEST_ANSWER]


def _current_plan(video: Video, index: ChunkIndex) -> tuple[int, EditPlan, Footage]:
    """The newest plan, or a fresh draft of the silence baseline when there is none yet."""
    try:
        path = latest_version(video.plans)
    except PlanError:
        path = save_new_version(make_plan(index, video.padding), video.plans)
    plan = EditPlan.load(path)
    if plan.video_id != index.video_id or plan.recordings != [item.recording for item in index.recordings]:
        raise PlanError("the newest plan was made for other recordings, run the plan command for a new draft")
    footage = video.footage(index, plan.padding)
    if plan.segments_version and plan.segments_version != segments_version(footage.blocks.values()):
        raise PlanError("the recordings were transcribed again since the newest plan, run the plan command for a new draft")
    return int(path.stem.rpartition("_v")[2]), plan, footage


def _kept_ranges(plan: EditPlan) -> dict[str, list[Interval]]:
    kept: dict[str, list[Interval]] = {recording.id: [] for recording in plan.recordings}
    for keep in plan.keep:
        kept[keep.recording].append((keep.start, keep.end))
    return kept


def _seconds(ranges: Iterable[Interval]) -> float:
    return sum(end - start for start, end in ranges)


def _inside(ranges: list[Interval], start: float, end: float) -> list[Interval]:
    return [(max(left, start), min(right, end)) for left, right in ranges if left < end and right > start]


def _span(block: Block) -> Interval:
    """The block without the short pauses around it."""
    return (block.start, block.end) if block.is_gap else (block.words[0].start, max(word.end for word in block.words))


def _overlap(block: Block, kept: list[Interval]) -> float:
    return _seconds(_inside(kept, *_span(block)))


def _result(plan: EditPlan, video: Video) -> str:
    seconds = sum(keep.end - keep.start for keep in plan.keep)
    if not seconds:
        return "keeps nothing"
    text = f"keeps {clock(seconds)} in {len(plan.keep)} pieces, {(len(plan.keep) - 1) * 60 / seconds:.1f} cuts per minute"
    try:
        aim = StylePolicy.load(policy_path(video.config.workspace_dir)).aim
    except PlanError:
        return text  # missing or damaged, and the plan is already saved. get_style_policy names the problem.
    return f"{text} (aim {aim.cuts_per_minute:.1f})"


def _chapter_row(chapter: Chapter, index: ChunkIndex, footage: Footage, kept: dict[str, list[Interval]]) -> str:
    item = next(item for item in index.recordings if item.recording.id == chapter.recording)
    voice, game = (len(_inside(events, chapter.start, chapter.end)) for events in (item.voice_peaks, item.game_events))
    summary = chapter.summary
    if not summary:
        words = " ".join(block.text for block in footage.blocks.values() if block.words and in_chapter(block, chapter))
        summary = f'"{words[:EXCERPT]}..."' if words else "no speech"
    keeps = clock(_seconds(_inside(kept[chapter.recording], chapter.start, chapter.end)))
    return f"{chapter.id} {chapter.recording} {clock(chapter.start)}-{clock(chapter.end)} kept {keeps} V{voice} G{game} {summary}"


def _block_row(block: Block, item: RecordingIndex, kept: list[Interval], is_marked: bool) -> str:
    start, end = _span(block)
    stays = _overlap(block, kept)
    share = stays / (end - start) if end > start else 1.0
    flags = "".join((
        "V" * bool(_inside(item.voice_peaks, start, end)),
        "G" * bool(_inside(item.game_events, start, end)),
        "S" * any(start <= change < end for change in item.scene_changes),
        "M" * is_marked,
    ))
    state = "CUT" if share <= CUT else f"PART {stays:.1f}s" if share < KEPT else ""
    words = "(no speech)" if block.is_gap else block.text
    parts = (block.id.removeprefix(f"{block.recording}_"), clock(start), f"{end - start:.1f}", flags, state, words)
    return " ".join(part for part in parts if part)


def _in_parts(header: list[str], rows: list[tuple[str, str]], start_at: str | None) -> str:
    """The header and as many rows as fit, with the ID to continue from."""
    names = [name for name, _ in rows]
    if start_at is not None and start_at not in names:
        raise PlanError(f"start_at: {start_at[:40]} is not in this list")
    lines, length = list(header), sum(len(line) + 1 for line in header)
    for name, row in rows[names.index(start_at) if start_at else 0:]:
        if length + len(row) > LONGEST_ANSWER and len(lines) > len(header):
            lines.append(f"more: call this again with start_at {name}")
            break
        lines.append(row)
        length += len(row) + 1
    return "\n".join(lines)


def _note_problems(notes: list[str] | None) -> list[str]:
    if notes and (len(notes) > MOST_NOTES or any(len(note) > LONGEST_NOTE for note in notes)):
        return [f"notes: at most {MOST_NOTES} notes of {LONGEST_NOTE} characters, so none were saved"]
    return []


def _table(header: str, columns: list[tuple[str, Metrics]]) -> str:
    lines = [header, f"metric: {', '.join(name for name, _ in columns)}"]
    for name in Metrics.model_fields:
        values = [getattr(metrics, name) for _, metrics in columns]
        if any(value is not None for value in values):
            shown = (" ".join(f"{part:.1f}" for part in value) if isinstance(value, list) else "-" if value is None else f"{value:.2f}" for value in values)
            lines.append(f"{name}: {', '.join(shown)}")
    return "\n".join(lines)


def _change_row(change: Change) -> str:
    return f"  {change.recording} {clock(change.start)} {change.end - change.start:.1f}s {change.text}"


def _log_path(video: Video) -> Path:
    return video.workspace / "director_log.jsonl"


def _log(video: Video, tool: str, arguments: dict, answer: str) -> None:
    received, sent = len(json.dumps(arguments, ensure_ascii=False)), len(answer)
    entry = {
        "schema_version": 1, "time": datetime.now().isoformat(timespec="seconds"), "tool": tool,
        "characters_in": received, "characters_out": sent, "tokens": (received + sent) // CHARACTERS_PER_TOKEN,
    }
    # The tool has already done its work here, so a log that cannot be written must not look like a failure.
    with suppress(OSError):
        video.workspace.mkdir(parents=True, exist_ok=True)
        with _log_path(video).open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry) + "\n")


def _tokens_so_far(video: Video) -> int:
    """Lines that an interrupted run left damaged are not counted."""
    total = 0
    with suppress(OSError):
        for line in _log_path(video).read_text(encoding="utf-8", errors="replace").splitlines():
            with suppress(ValueError, LookupError, TypeError):
                total += int(json.loads(line)["tokens"])
    return total
