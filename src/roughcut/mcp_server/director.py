"""What the director can see and do. Plain text in and out, without any MCP code."""

import json
import threading
from collections.abc import Callable
from contextlib import suppress
from dataclasses import replace
from datetime import datetime
from pathlib import Path

from pydantic import TypeAdapter, ValidationError

from roughcut.config import load_config, load_project, check_folders
from roughcut.diff.additions import report_lines
from roughcut.errors import ConfigError, PlanError, RoughcutError
from roughcut.intervals import Interval, overlap
from roughcut.media.edges import fit_box
from roughcut.media.frames import COLUMNS, ROWS, Moment, Sheet, make_sheet, make_still
from roughcut.plan.blocks import Block, in_chapter, segments_version
from roughcut.plan.layout import TOUCHING, Layout
from roughcut.plan.music import music_problems, read_music
from roughcut.plan.patch import Footage, apply_edits, find_block, place_marker, place_range, read_edits, read_markers
from roughcut.plan.scripts import make_intro, place_voiceovers, read_voiceovers
from roughcut.plan.sounds import place_sfx, read_sfx
from roughcut.plan.speech import LONGEST_PAUSE_SECONDS, BrokenSpeech, Voice, broken_speech
from roughcut.plan.store import latest_version, save_new_version
from roughcut.plan.subtitles import read_subtitles, subtitle_problems
from roughcut.plan.validate import validate_plan
from roughcut.plan.zooms import detail_view, highlight_problems, read_zooms
from roughcut.planners.silence_baseline import MIN_CUT_SECONDS
from roughcut.profiler.policy import policy_path, target_path
from roughcut.schemas.base import Box
from roughcut.schemas.chunk_index import Chapter, ChunkIndex, RecordingIndex, Word
from roughcut.schemas.diff_report import Change, DiffReport
from roughcut.schemas.edit_plan import EditPlan, Planner
from roughcut.schemas.sound_library import LibrarySound
from roughcut.schemas.style_policy import StylePolicy
from roughcut.schemas.style_profile import CreatorProfile, Metrics, TargetProfile
from roughcut.style_guide import load_style_guide, save_style_guide, style_guide_version
from roughcut.video import Video, build_rough_cut, clock

PLANNER = "claude_director"
LONGEST_ANSWER = 14000  # characters, about 3500 tokens. Longer answers come in parts.
CHARACTERS_PER_TOKEN = 4  # a common estimate for English text
EXCERPT = 100  # characters of a chapter without a summary
MOST_NOTES, LONGEST_NOTE = 10, 300
MOST_PROBLEMS = 30
MOST_PARTS = 4  # sounds of one file whose length is shown
VOICEOVER_GAP, MOST_GAPS = 5.0, 5  # seconds, and how many cut gaps are named
FIT_SECONDS = 0.2  # of the recording in which the edges of a highlight are looked for
HARDLY_KEPT = 0.5  # seconds of a gap that are not worth a line
LEAST_APART = 1.0  # seconds between two frames
DIRECTED = ("edits", "markers", "sfx", "zooms", "music", "subtitles", "intro", "voiceovers", "notes")  # what a patch can change in a plan
KEPT, CUT = 0.9, 0.1  # share of a block that is kept, for blocks shown as fully kept or cut


class Director:
    """Every method is one tool. The state is only in files, so a new chat can go on where the last one stopped."""

    def __init__(self, config_path: Path, connect: Callable):
        self.config_path = config_path
        self.connect = connect
        self.lock = threading.Lock()  # tools can be called at the same moment, and plan versions must stay in order

    def call(self, tool: str, video_id: str, **arguments) -> str | Sheet:
        """Run a tool and log how much went in and out."""
        with self.lock:
            video = self._video(video_id)
            return self._logged(_log_path(video.workspace), tool, video, **arguments)

    def call_shared(self, tool: str, **arguments) -> str:
        """Run a tool that does not belong to one video."""
        with self.lock:
            workspace = load_config(self.config_path).workspace_dir
            return self._logged(_log_path(workspace), tool, workspace, **arguments)

    def _logged(self, log: Path, tool: str, place: Video | Path, **arguments) -> str | Sheet:
        try:
            answer = getattr(self, f"_{tool}")(place, **arguments)
        except RoughcutError as error:
            _log(log, tool, arguments, str(error))
            raise
        _log(log, tool, arguments, answer)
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
        if any(getattr(plan, name) for name in DIRECTED):
            header.insert(1, (
                f"{len(plan.edits)} blocks edited, {len(plan.markers)} markers, {len(plan.sfx)} sound effects, {len(plan.zooms)} zooms, {len(plan.music)} pieces of music, {len(plan.subtitles)} subtitles, "
                f"{len(plan.voiceovers)} voiceovers, {'an' if plan.intro else 'no'} intro. Notes: {' / '.join(plan.notes) or 'none'}"
            ))
        if plan.intro:
            header.insert(2, f"intro: {' '.join(plan.intro.text.split())}")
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
        rows, hidden = [], []
        for block in footage.blocks.values():
            if not in_chapter(block, chapter):
                continue
            if block.is_gap and block.id not in edited and _overlap(block, kept) < max(HARDLY_KEPT, CUT * (block.end - block.start)):
                hidden.append(block)
                continue
            added = [f"{{sfx {sound.file}}}" for sound in plan.sfx if sound.id == block.id] + _zooms_at(block, plan) + _music_at(block, plan) + _subtitles_at(block, plan) + _voiceovers_at(block, plan)
            rows.append((block.id, " ".join([_block_row(block, item, kept, block.id in marked), *added])))
        header = [
            f"{chapter.id}, plan version {version}. IDs below start with {chapter.recording}_ (write {chapter.recording}_seg_0001)",
            "ID, start, seconds, flags (V loud voice, G loud game, S scene change, M has a marker, CUT, PART = only that much is kept), words",
        ]
        if hidden:
            header.append(f"{len(hidden)} silent gaps ({clock(sum(block.end - block.start for block in hidden))}) are already cut and not listed")
            longest = sorted((block for block in hidden if block.end - block.start >= VOICEOVER_GAP), key=lambda block: block.start - block.end)[:MOST_GAPS]
            if longest:
                names = (f"{block.id.removeprefix(f'{block.recording}_')} {clock(block.start)} {block.end - block.start:.0f} s" for block in longest)
                header.append(f"the longest, to keep if a voiceover needs footage: {', '.join(names)}")
        return _in_parts(header, rows, start_at)

    def _get_frames(self, video: Video, id: str, to: str | None = None) -> Sheet:
        index = video.load_index()
        version, plan, footage = _current_plan(video, index)
        blocks, start, end = _range(id, to, footage)
        recording_id = blocks[0].recording
        kept = _inside(_kept_ranges(plan)[recording_id], start, end)
        shown = kept or [(start, end)]
        seconds = sum(right - left for left, right in shown)
        count = min(max(int(seconds / LEAST_APART), 1), COLUMNS * ROWS)
        times = [_moment(shown, seconds * (number + 0.5) / count) for number in range(count)]
        path = next(item.recording.path for item in index.recordings if item.recording.id == recording_id)
        moments = [Moment(path, at, f"{clock(at)} {_name_at(blocks, at)}") for at in times]
        what = f"what plan version {version} keeps of it" if kept else "all of it is cut"
        return make_sheet(moments, (
            f"{id}{f' to {to}' if to else ''}, {what}: {count} frames, one every {seconds / count:.1f} s, from left to right and top to bottom. "
            f"Below each: time in {recording_id} and block ID (starts with {recording_id}_)"
        ))

    def _get_still(self, video: Video, id: str, seconds: float = 0.0, box: list[float] | None = None, highlight: bool = False) -> Sheet:
        index = video.load_index()
        version, plan, footage = _current_plan(video, index)
        try:
            block = find_block(id, footage)
            box = TypeAdapter(Box).validate_python(box) if box is not None else None
        except ValidationError as error:
            raise PlanError(f"box: {error.errors()[0]['msg']}") from error
        except ValueError as error:
            raise PlanError(str(error)) from error
        at = block.anchor + seconds
        if not 0 <= seconds or at >= block.end:
            raise PlanError(f"seconds goes past the end of the block, which is {block.end - block.anchor:.1f} s long")
        recording = next(item.recording for item in index.recordings if item.recording.id == block.recording)
        shown, what = None, "The rulers count in percent of the picture, for the box of a detail zoom or a highlight"
        if box and highlight:
            left, top, right, bottom = (edge / 100 for edge in fit_box(recording, at, min(at + FIT_SECONDS, recording.duration), box)[0][1])
            shown, what = (left, top, right - left, bottom - top), "What a highlight brings to the middle, with the box moved to the edges that were found"
        elif box:
            shown, what = detail_view(box).shown, "What the viewer sees with this box"
        is_cut = Layout(plan.keep).position(block.recording, at) is None
        cut = f". Plan version {version} cuts this moment" if is_cut else ""
        return make_still(recording.path, at, f"{id} after {seconds:.1f} s, {clock(at)} in {block.recording}{cut}. {what}", shown)

    def _read_cut(self, video: Video, start_at: str | None = None) -> str:
        index = video.load_index()
        version, plan, footage = _current_plan(video, index)
        ranges, layout = _kept_ranges(plan), Layout(plan.keep)
        playing = plan.model_copy(update={"voiceovers": [item for item in plan.voiceovers if layout.position(item.recording, item.at) is not None]})
        voices = video.voices(index)
        broken = broken_speech(plan.keep, footage.blocks, voices)
        silences = {name: _left_silent(voice, ranges[name], footage.padding) for name, voice in voices.items()}
        removed = {edit.id: edit.silences for edit in plan.edits}
        left = [seconds for parts in silences.values() for _, seconds in parts]
        rows, skipped, before, waiting = [], 0, None, []
        for block in footage.blocks.values():
            kept = ranges[block.recording]
            # A voiceover can begin at a block that is cut and play over a later one, so it waits for the next line.
            waiting += _voiceovers_at(block, playing)
            words = [word for word in block.words if _is_heard(word, kept, removed.get(block.id, []))]
            position = layout.first_moment(block.recording, *block.span)
            if position is None or not (words or block.is_gap and round(_overlap(block, kept), 6) > LONGEST_PAUSE_SECONDS):
                skipped += not block.is_gap
                continue
            unseen = silences.get(block.recording, [])
            quiet = [part for part in unseen if block.start <= part[0] < block.end]
            silences[block.recording] = [part for part in unseen if part not in quiet]  # neighbors share the pause between them
            jump = f"[{skipped} sentences cut] " if skipped else ""
            if before not in (None, block.recording):
                jump = f"[next recording, {skipped} sentences cut] "
            text = _spoken(block, words, quiet, broken) if words else f"(no speech, {_overlap(block, kept):.1f} s)"
            if len(words) < len(block.words):
                text += " (trimmed)"
            text = " ".join([text, *waiting])
            rows.append((block.id, f"{jump}{clock(layout.position(block.recording, position))} {block.id} {text}"))
            skipped, before, waiting = 0, block.recording, []
        if skipped or waiting:
            rows.append(("end", " ".join([f"[{skipped} sentences cut]", *waiting])))
        header = [
            f"plan version {version}: {_result(plan, video)}. Position in the finished video, block ID, words",
            "Read it as a viewer who knows nothing else. Does each line make sense after the one before it, and is it clear what",
            "'it', 'this one' or 'that' means? Where it is not, bring back the line that explains it, or cut the line too.",
        ]
        if left:
            header.append(
                f"{len(left)} silences over {LONGEST_PAUSE_SECONDS} s are left, {sum(left):.1f} s together. Remove each one (trim with silence, or cut the gap) "
                "unless the picture or the joke needs it"
            )
        if broken:
            header.append(f"{len(broken)} cuts are in the middle of speech, shown as {{voice goes on}}. Move them to a pause")
        if len(voices) < len(ranges):
            header[0] += ". The sound of some recordings cannot be read, so their silences and cut off words are not shown"
        if plan.intro:
            header.append(f"intro: {' '.join(plan.intro.text.split())}")
        return _in_parts(header, rows, start_at)

    def _get_sfx_library(self, video: Video, search: str = "", start_at: str | None = None) -> str:
        return self._sounds(video, "sfx", "sound effects", search, start_at)

    def _get_music_library(self, video: Video, search: str = "", start_at: str | None = None) -> str:
        return self._sounds(video, "music", "pieces of music", search, start_at)

    def _sounds(self, video: Video, kind: str, what: str, search: str, start_at: str | None) -> str:
        sounds = video.sound_library(kind).sounds
        wanted = search.lower().split()
        found = [sound for sound in sounds if all(word in f"{sound.name} {sound.description}".lower() for word in wanted)]
        rows = [(sound.name, " | ".join(filter(None, (sound.name, _lengths(sound), sound.description)))) for sound in found]
        header = [f"{len(found)} of {len(sounds)} {what}: file | seconds | tag (with ? it is only guessed from the sound)"]
        return _in_parts(header, rows, start_at)

    def _patch_plan(
        self, video: Video, version: int, model: str, edits: list = (), markers: list = (), remove_markers: list[str] = (),
        sfx: list = (), remove_sfx: list[str] = (), zooms: list = (), remove_zooms: list[str] = (),
        music: list = (), remove_music: list[str] = (), subtitles: list = (), remove_subtitles: list[str] = (),
        voiceovers: list = (), remove_voiceovers: list[str] = (),
        intro: object = None, notes: list[str] | None = None,
    ) -> str:
        if not model.strip():
            raise PlanError("model is empty, give the name of the model you are running as")
        index = video.load_index()
        current, plan, footage = _current_plan(video, index)
        if version != current:
            raise PlanError(f"version {version} is not the newest plan, that is version {current}. Look at what changed before you patch it")
        voices = video.voices(index)
        footage = replace(footage, silences={name: voice.silences for name, voice in voices.items()})
        merged, problems = read_edits(edits, footage, plan.edits)
        wanted, marker_problems = read_markers(markers, footage)
        # Read before anything is saved, so a missing folder cannot hide a finished patch.
        library = {sound.name: sound.playable for sound in video.sound_library("sfx").sounds} if sfx or plan.sfx else {}
        wanted_sfx, sfx_problems = read_sfx(sfx, footage, library)
        wanted_zooms, zoom_problems = read_zooms(zooms, footage)
        pieces = _music_lengths(video) if music or plan.music else {}
        wanted_music, found_problems = read_music(music, footage, pieces)
        wanted_subtitles, unreadable = read_subtitles(subtitles, footage)
        wanted_voiceovers, voiceover_problems = read_voiceovers(voiceovers, footage)
        new_intro, intro_problems = (plan.intro, []) if intro is None else (None, []) if intro == {} else make_intro(intro, footage)
        problems += marker_problems + sfx_problems + zoom_problems + found_problems + unreadable + voiceover_problems + intro_problems + _note_problems(notes)
        chosen = [merged[name] for name in footage.blocks if merged.get(name)]
        current_path = latest_version(video.plans)
        draft_name = plan.draft or current_path.name
        keep = apply_edits(EditPlan.load(video.plans / draft_name).keep, chosen, footage)

        placed = {(marker.id, marker.kind): marker for marker in plan.markers if marker.id not in remove_markers}
        placed |= {(request.id, request.kind): place_marker(request.id, request.kind, request.note, keep, footage) for request in wanted}
        sounds = {(sound.id, sound.file, sound.part, sound.after, sound.seconds): sound for sound in [*(old for old in plan.sfx if old.id not in remove_sfx), *wanted_sfx]}
        zoomed = {zoom.key: zoom for zoom in [*(old for old in plan.zooms if old.id not in remove_zooms), *wanted_zooms]}
        playing = {item.key: item for item in [*(old for old in plan.music if old.id not in remove_music), *wanted_music]}
        written = {item.key: item for item in [*(old for old in plan.subtitles if old.id not in remove_subtitles), *wanted_subtitles]}
        scripts = {item.id: item for item in plan.voiceovers if item.id not in remove_voiceovers} | {item.id: item for item in wanted_voiceovers}
        for kind, names, present in (
            ("marker", remove_markers, plan.markers), ("sound effect", remove_sfx, plan.sfx),
            ("zoom", remove_zooms, plan.zooms), ("music", remove_music, plan.music), ("subtitle", remove_subtitles, plan.subtitles),
            ("voiceover", remove_voiceovers, plan.voiceovers),
        ):
            problems += [f"{name[:40]}: has no {kind} to remove" for name in names if name not in {item.id for item in present}]
        layout = Layout(keep)
        # The same moment can be described in two ways, and two copies would only be louder.
        placed_sfx = [place_sfx(sound, layout, footage) for sound in sounds.values()]
        changed = plan.model_copy(update={
            "planner": Planner(name=PLANNER, model=model.strip()), "keep": keep, "edits": chosen,
            "markers": [place_marker(item.id, item.kind, item.note, keep, footage, item.file) for item in placed.values()],
            "sfx": list({(sound.id, sound.file, sound.part, sound.at): sound for sound in placed_sfx}.values()),
            "zooms": [place_range(zoom, layout) for zoom in sorted(zoomed.values(), key=lambda zoom: (zoom.recording, zoom.start))],
            "music": [place_range(item, layout) for item in sorted(playing.values(), key=lambda item: (item.recording, item.start))],
            "subtitles": [place_range(item, layout) for item in sorted(written.values(), key=lambda item: (item.recording, item.start))],
            "voiceovers": place_voiceovers(scripts.values(), layout, footage),
            "intro": plan.intro if intro_problems else new_intro,
            "style_guide_version": style_guide_version(video.config.workspace_dir),
            "notes": plan.notes if notes is None or _note_problems(notes) else notes,
            "padding": footage.padding, "draft": draft_name, "parent": current_path.name,
            "segments_version": segments_version(footage.blocks.values()),
        })
        lines = []
        if all(getattr(changed, name) == getattr(plan, name) for name in DIRECTED):
            lines.append(f"nothing changed, version {current} is still the newest")
        else:
            save_new_version(changed, video.plans, current + 1)
            lines.append(f"saved version {current + 1}: {_result(changed, video)}")
            if changed.keep != plan.keep:
                lines.append("the cut changed: check it with read_cut before you build it")
            problems += validate_plan(changed, changed.recordings, library)
            problems += music_problems(changed.music, layout, pieces) + subtitle_problems(changed.subtitles, changed.keep) + highlight_problems(changed.zooms, changed.sfx)
            problems += [item.problem for item in broken_speech(changed.keep, footage.blocks, voices)]
        if plan.planner.name == PLANNER and plan.planner.model != changed.planner.model:
            lines.append(f"warning: version {current} was made by {plan.planner.model}, plans of two models cannot be compared fairly")
        if problems:
            lines += ["fix only these:", *problems[:MOST_PROBLEMS]]
            if len(problems) > MOST_PROBLEMS:
                lines.append(f"and {len(problems) - MOST_PROBLEMS} more")
        return "\n".join(lines)

    def _validate_plan(self, video: Video) -> str:
        index = video.load_index()
        version, plan, footage = _current_plan(video, index)
        video.load_plan(latest_version(video.plans), [item.recording for item in index.recordings])
        answer = f"version {version} is valid: {_result(plan, video)}, {len(plan.markers)} markers, {len(plan.sfx)} sound effects, {len(plan.zooms)} zooms, {len(plan.music)} pieces of music, {len(plan.subtitles)} subtitles"
        broken = broken_speech(plan.keep, footage.blocks, video.voices(index))
        doubtful = (music_problems(plan.music, Layout(plan.keep), _music_lengths(video)) if plan.music else []) + subtitle_problems(plan.subtitles, plan.keep) + highlight_problems(plan.zooms, plan.sfx)
        return "\n".join([answer, *doubtful[:MOST_PROBLEMS], *(["but the user will hear these cuts:"] if broken else []), *(item.problem for item in broken[:MOST_PROBLEMS])])

    def _build_timeline(self, video: Video) -> str:
        _current_plan(video, video.load_index())
        return f"{build_rough_cut(video, None, self.connect)}\nexchanged for this video so far: about {_tokens_so_far(video)} tokens"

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
            *report_lines(report),
            f"cut by the user: {report.removed_count} parts, the longest ones:", *map(_change_row, report.removed),
            f"brought back by the user: {report.restored_count} parts, the longest ones:", *map(_change_row, report.restored),
        ]
        return "\n".join(lines)[:LONGEST_ANSWER]


    def _get_style_guide_version(self, workspace: Path) -> str:
        guide = load_style_guide(workspace)
        return guide.describe() if guide else "there is no copy of the style guide yet"

    def _sync_style_guide(self, workspace: Path, text: str) -> str:
        return save_style_guide(workspace, text)


def _current_plan(video: Video, index: ChunkIndex) -> tuple[int, EditPlan, Footage]:
    """The newest plan, or a fresh draft of the silence baseline when there is none yet."""
    try:
        path = latest_version(video.plans)
    except PlanError:
        path = save_new_version(video.draft(index), video.plans)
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


def _range(id: str, to: str | None, footage: Footage) -> tuple[list[Block], float, float]:
    """The blocks of a chapter or between two blocks, and where that part starts and ends."""
    names = list(footage.blocks)
    try:
        if id in footage.chapters:
            if to:
                raise PlanError("a chapter cannot be combined with to")
            chapter = footage.chapters[id]
            inside = [block for block in footage.blocks.values() if block.recording == chapter.recording and block.end > chapter.start and block.start < chapter.end]
            return inside, chapter.start, chapter.end
        first = find_block(id, footage)
        last = find_block(to, footage) if to else first
    except ValueError as error:
        raise PlanError(str(error)) from error
    chosen = names[names.index(first.id):names.index(last.id) + 1]
    if first.recording != last.recording or not chosen:
        raise PlanError(f"{last.id} does not come after {first.id} in the same recording")
    return [footage.blocks[name] for name in chosen], first.start, last.end


def _moment(ranges: list[Interval], seconds: float) -> float:
    """The time in the recording after so many seconds of these ranges."""
    for start, end in ranges:
        if seconds < end - start:
            return start + seconds
        seconds -= end - start
    return ranges[-1][1]


def _voiceovers_at(block: Block, plan: EditPlan) -> list[str]:
    return [f"{{voiceover {voiceover.place}: {voiceover.text}}}" for voiceover in plan.voiceovers if voiceover.id == block.id]


def _zooms_at(block: Block, plan: EditPlan) -> list[str]:
    return [f"{{{zoom.size} zoom {f'to {zoom.to}' if zoom.to else f'{zoom.end - zoom.start:.1f} s'}}}" for zoom in plan.zooms if zoom.id == block.id]


def _music_at(block: Block, plan: EditPlan) -> list[str]:
    return [f"{{music {item.file} to {item.to}}}" for item in plan.music if item.id == block.id]


def _subtitles_at(block: Block, plan: EditPlan) -> list[str]:
    return [f"{{subtitle {' / '.join(line.text for line in item.lines)}}}" for item in plan.subtitles if item.id == block.id]


def _music_lengths(video: Video) -> dict[str, float]:
    return {sound.name: sound.duration for sound in video.sound_library("music").sounds}


def _is_heard(word: Word, kept: list[Interval], removed: list[Interval]) -> bool:
    """A word that was recognized too long can have its middle in a silence that was removed, and is still heard."""
    middle = (word.start + word.end) / 2
    if any(start <= middle < end for start, end in kept):
        return True
    return any(start <= middle < end for start, end in removed) and overlap(kept, word.start, word.end) > TOUCHING


def _left_silent(voice: Voice, kept: list[Interval], padding: float) -> list[tuple[float, float]]:
    """The middle and the length of every long silence that the plan keeps, when a trim could remove enough of it."""
    longest = max(LONGEST_PAUSE_SECONDS, MIN_CUT_SECONDS + 2 * padding)
    parts = (part for start, end in voice.silences for part in _inside(kept, start, end))
    return [((start + end) / 2, end - start) for start, end in parts if round(end - start, 6) > longest]


def _spoken(block: Block, words: list[Word], silences: list[tuple[float, float]], broken: list[BrokenSpeech]) -> str:
    """The words of a line, with the silences between them and the cuts that interrupt the voice."""
    parts = [((word.start + word.end) / 2, word.text) for word in words]
    parts += [(middle, f"{{{seconds:.1f} s silent}}") for middle, seconds in silences]
    edges = {item.is_end for item in broken if item.id == block.id}
    return " ".join([*(["{voice goes on}"] if False in edges else []), *(text for _, text in sorted(parts)), *(["{voice goes on}"] if True in edges else [])])


def _lengths(sound: LibrarySound) -> str:
    lengths = [f"{end - start:.1f}" for start, end in sound.playable]
    if len(lengths) == 1:
        return lengths[0]
    more = ", ..." if len(lengths) > MOST_PARTS else ""
    return f"{len(lengths)} parts: {', '.join(lengths[:MOST_PARTS])}{more}"


def _name_at(blocks: list[Block], at: float) -> str:
    block = next((block for block in blocks if at < block.end), blocks[-1])
    return block.id.removeprefix(f"{block.recording}_")


def _inside(ranges: list[Interval], start: float, end: float) -> list[Interval]:
    return [(max(left, start), min(right, end)) for left, right in ranges if left < end and right > start]


def _overlap(block: Block, kept: list[Interval]) -> float:
    return overlap(kept, *block.span)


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
    keeps = clock(overlap(kept[chapter.recording], chapter.start, chapter.end))
    return f"{chapter.id} {chapter.recording} {clock(chapter.start)}-{clock(chapter.end)} kept {keeps} V{voice} G{game} {summary}"


def _block_row(block: Block, item: RecordingIndex, kept: list[Interval], is_marked: bool) -> str:
    start, end = block.span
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


def _log_path(folder: Path) -> Path:
    return folder / "director_log.jsonl"


def _log(path: Path, tool: str, arguments: dict, answer: str | Sheet) -> None:
    text, picture = (answer.text, answer.tokens) if isinstance(answer, Sheet) else (answer, 0)
    received, sent = len(json.dumps(arguments, ensure_ascii=False)), len(text)
    entry = {
        "schema_version": 1, "time": datetime.now().isoformat(timespec="seconds"), "tool": tool,
        "characters_in": received, "characters_out": sent, "tokens": (received + sent) // CHARACTERS_PER_TOKEN + picture,
    }
    # The tool has already done its work here, so a log that cannot be written must not look like a failure.
    with suppress(OSError):
        path.parent.mkdir(parents=True, exist_ok=True)
        with path.open("a", encoding="utf-8") as file:
            file.write(json.dumps(entry) + "\n")


def _tokens_so_far(video: Video) -> int:
    """Lines that an interrupted run left damaged are not counted."""
    total = 0
    with suppress(OSError):
        for line in _log_path(video.workspace).read_text(encoding="utf-8", errors="replace").splitlines():
            with suppress(ValueError, LookupError, TypeError):
                total += int(json.loads(line)["tokens"])
    return total
