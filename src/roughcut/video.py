"""One video: its files, its footage and the way a plan becomes a timeline. Shared by the command line and the director."""

from collections.abc import Callable
from pathlib import Path

from roughcut.config import Config, Project
from roughcut.errors import PlanError, ResolveUnavailable
from roughcut.intervals import Interval, subtract
from roughcut.media.probe import probe_recording
from roughcut.plan.blocks import Block, make_blocks
from roughcut.plan.patch import Footage
from roughcut.plan.spans import plan_spans
from roughcut.plan.store import latest_version
from roughcut.plan.validate import validate_plan
from roughcut.planners.silence_baseline import MIN_CUT_SECONDS, keep_ranges
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.otio import write_otio
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex, Transcript, Word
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
        self.padding = config.dead_air.padding_ms / 1000

    def load_index(self) -> ChunkIndex:
        if not self.index_path.exists():
            raise PlanError(f"{self.index_path} does not exist, run the ingest command first")
        return ChunkIndex.load(self.index_path)

    def load_plan(self, path: Path, recordings: list[Recording]) -> EditPlan:
        """Refuse a plan that is invalid or was made for other files than the ones on disk now."""
        edit_plan = EditPlan.load(path)
        if edit_plan.video_id != self.project.video_id:
            raise PlanError(f"{path} belongs to the video {edit_plan.video_id}")
        if edit_plan.recordings != recordings:
            raise PlanError(f"{path} was made for other recordings, run the plan command again")
        problems = validate_plan(edit_plan, recordings)
        # The files can change after ingest, and the plan is only right for the ones it was made from.
        problems += [f"{item.path.name}: changed since ingest" for item in recordings if probe_recording(item.path, item.id) != item]
        if problems:
            raise PlanError(f"{path.name} cannot be used:\n  " + "\n  ".join(problems))
        return edit_plan

    def blocks(self, indexed: list[RecordingIndex], padding: float | None = None) -> dict[str, list[Block]]:
        """The blocks of each recording, with the exact word times that the index leaves out."""
        padding = self.padding if padding is None else padding
        return {
            item.recording.id: make_blocks(item.recording.id, item.recording.duration, self._words(item.recording), padding)
            for item in indexed
        }

    def footage(self, index: ChunkIndex, padding: float | None = None) -> Footage:
        """Plans keep the padding they were started with. Without one, the settings decide."""
        padding = self.padding if padding is None else padding
        blocks = self.blocks(index.recordings, padding)
        for item in index.recordings:
            spoken = [(block.id, block.text) for block in blocks[item.recording.id] if block.words]
            if spoken != [(segment.id, segment.text) for segment in item.segments]:
                raise PlanError(f"the transcript of {item.recording.path.name} does not fit the index, run the ingest command again")
        return Footage(
            blocks={block.id: block for part in blocks.values() for block in part},
            chapters={chapter.id: chapter for chapter in index.chapters},
            dead_air={item.recording.id: _dead_air(item, padding) for item in index.recordings},
            padding=padding,
        )

    def _words(self, recording: Recording) -> list[Word]:
        return Transcript.load(Transcript.path(self.workspace, recording)).words


def _dead_air(item: RecordingIndex, padding: float) -> list[Interval]:
    duration = item.recording.duration
    return subtract([(0.0, duration)], keep_ranges(item.mic_silences, item.game_events, duration, padding, MIN_CUT_SECONDS))


def build_rough_cut(video: Video, plan_path: Path | None, connect: Callable) -> str:
    """Build the newest or the given plan, and say what was made."""
    path = plan_path or latest_version(video.plans)
    recordings = [item.recording for item in video.load_index().recordings]
    edit_plan = video.load_plan(path, recordings)

    spans = plan_spans(edit_plan, recordings)
    name = f"{edit_plan.video_id} {path.stem}"
    try:
        resolve = connect()
    except ResolveUnavailable as error:
        fallback = video.workspace / f"{path.stem}.otio"
        write_otio(fallback, name, spans, edit_plan.markers)
        return (
            f"{error}\nwrote {fallback} instead\n"
            f"import it with File > Import > Timeline, into a project set to {spans[0].recording.rate_name} fps"
        )
    built = build_timeline(
        resolve, video.project.resolve_project_name, name, spans, video.workspace / "backups", edit_plan.markers,
    )
    markers = f" and {len(edit_plan.markers)} markers" if edit_plan.markers else ""
    return f"built the timeline {built} with {len(spans)} cuts{markers}"


def clock(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{rest:02d}"
