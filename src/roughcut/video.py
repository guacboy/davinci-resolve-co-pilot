"""One video: its files, its footage and the way a plan becomes a timeline. Shared by the command line and the director."""

from collections.abc import Callable
from contextlib import suppress
from pathlib import Path

from roughcut.config import Config, Project
from roughcut.errors import PlanError, RecordingError, ResolveUnavailable
from roughcut.ingest.levels import mic_levels
from roughcut.ingest.library import scan_library
from roughcut.intervals import Interval, subtract
from roughcut.media.probe import probe_recording
from roughcut.plan.blocks import Block, make_blocks
from roughcut.plan.patch import Footage
from roughcut.plan.scripts import scripts_page
from roughcut.plan.sounds import place_sounds
from roughcut.plan.speech import Voice
from roughcut.plan.spans import Span, plan_pins, plan_spans
from roughcut.plan.store import latest_version
from roughcut.plan.validate import validate_plan
from roughcut.planners.silence_baseline import draft_ranges, make_plan
from roughcut.resolve.build_timeline import build_timeline
from roughcut.resolve.otio import write_otio
from roughcut.schemas.chunk_index import ChunkIndex, RecordingIndex, Transcript, Word
from roughcut.schemas.edit_plan import EditPlan
from roughcut.schemas.recording import Recording
from roughcut.schemas.sound_library import SoundLibrary
from roughcut.style_guide import style_guide_version


class Video:
    """One video and the files the commands exchange for it."""

    def __init__(self, config: Config, project: Project):
        self.config = config
        self.project = project
        self.workspace = config.workspace_dir / project.video_id
        self.index_path = self.workspace / "chunk_index.json"
        self.plans = self.workspace / "plans"
        self.padding = config.dead_air.padding_ms / 1000

    def sound_library(self, kind: str) -> SoundLibrary:
        """All sound effects (sfx) or music, with files that were added since the last call."""
        return scan_sounds(self.config, kind)[0]

    def sfx_parts(self, edit_plan: EditPlan) -> dict[str, list[Interval]]:
        """The separate sounds of each sound effect by name. Plans without any do not need the folder."""
        return {sound.name: sound.playable for sound in self.sound_library("sfx").sounds} if edit_plan.sfx else {}

    def voices(self, index: ChunkIndex) -> dict[str, Voice]:
        """The mic of each recording that can be read."""
        voices = {}
        for item in index.recordings:
            with suppress(RecordingError):
                voices[item.recording.id] = Voice(mic_levels(item.recording, self.workspace), self.config.dead_air.mic_silence_db)
        return voices

    def load_index(self) -> ChunkIndex:
        if not self.index_path.exists():
            raise PlanError(f"{self.index_path} does not exist, run the ingest command first")
        return ChunkIndex.load(self.index_path)

    def draft(self, index: ChunkIndex) -> EditPlan:
        """The plan of the silence baseline, which directors start from."""
        return make_plan(index, self.padding).model_copy(update={"style_guide_version": style_guide_version(self.config.workspace_dir)})

    def load_plan(self, path: Path, recordings: list[Recording], needs_sounds: bool = True) -> EditPlan:
        """Refuse a plan that is invalid or was made for other files than the ones on disk now.

        A finished edit no longer needs the sound effects of its plan.
        """
        edit_plan = EditPlan.load(path)
        if edit_plan.video_id != self.project.video_id:
            raise PlanError(f"{path} belongs to the video {edit_plan.video_id}")
        if edit_plan.recordings != recordings:
            raise PlanError(f"{path} was made for other recordings, run the plan command again")
        library = self.sfx_parts(edit_plan) if needs_sounds else {sound.file for sound in edit_plan.sfx}
        problems = validate_plan(edit_plan, recordings, library)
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
        return Transcript.load(Transcript.path(self.workspace, recording)).best_words


def _dead_air(item: RecordingIndex, padding: float) -> list[Interval]:
    return subtract([(0.0, item.recording.duration)], draft_ranges(item, padding))


def scan_sounds(config: Config, kind: str) -> tuple[SoundLibrary, list[str]]:
    """Update sfx_library.json or music_library.json. Also returns the files that cannot be used."""
    folders = sound_folders(config)
    return scan_library(folders[kind], sound_list(config, kind), folders.values(), has_parts=kind == "sfx")


def sound_folders(config: Config) -> dict[str, Path]:
    return {name.removesuffix("_dir"): folder for name, folder in config.library}


def sound_list(config: Config, kind: str) -> Path:
    return config.workspace_dir / "library" / f"{kind}_library.json"


def build_rough_cut(video: Video, plan_path: Path | None, connect: Callable) -> str:
    """Build the newest or the given plan, and say what was made."""
    path = plan_path or latest_version(video.plans)
    recordings = [item.recording for item in video.load_index().recordings]
    edit_plan = video.load_plan(path, recordings)

    spans = plan_spans(edit_plan, recordings)
    name = f"{edit_plan.video_id} {path.stem}"
    pins = plan_pins(edit_plan)
    sounds = place_sounds(edit_plan.sfx, spans, video.sfx_parts(edit_plan), video.config.library.sfx_dir)
    scripts = _write_scripts(video, edit_plan, path.name, spans)
    try:
        resolve = connect()
    except ResolveUnavailable as error:
        fallback = video.workspace / f"{path.stem}.otio"
        write_otio(fallback, name, spans, pins, sounds)
        return (
            f"{error}\nwrote {fallback} instead\n"
            f"import it with File > Import > Timeline, into a project set to {spans[0].recording.rate_name} fps{scripts}"
        )
    built = build_timeline(
        resolve, video.project.resolve_project_name, name, spans, video.workspace / "backups", pins, sounds,
    )
    *others, last = [f"{len(items)} {name}{'s' if len(items) > 1 else ''}" for items, name in ((spans, "cut"), (sounds, "sound effect"), (pins, "marker")) if items]
    return f"built the timeline {built} with {' and '.join([', '.join(others), last] if others else [last])}{scripts}"


def _write_scripts(video: Video, edit_plan: EditPlan, plan_name: str, spans: list[Span]) -> str:
    """Also replaces the scripts of an earlier plan when this one has none."""
    path = video.workspace / "voiceover_scripts.md"
    has_scripts = bool(edit_plan.intro or edit_plan.voiceovers)
    if has_scripts or path.exists():
        try:
            path.write_text(scripts_page(edit_plan, plan_name, spans), encoding="utf-8")
        except OSError as error:
            return f"\nwarning: the scripts are only in the markers, because {path} cannot be written ({error.strerror})"
    return f"\nscripts to record: {path}" if has_scripts else ""


def clock(seconds: float) -> str:
    minutes, rest = divmod(round(seconds), 60)
    return f"{minutes // 60}:{minutes % 60:02d}:{rest:02d}"
