"""Turn finished edits into training examples. They are always made new, so a change of the format needs no migration."""

import os
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from roughcut.errors import RoughcutError, TrainingError
from roughcut.planners.task import fitting_sounds, instructions, video_parts
from roughcut.schemas.chunk_index import ChunkIndex
from roughcut.schemas.final_cut import FinalCut
from roughcut.schemas.style_profile import VideoProfile
from roughcut.schemas.training import TrainingExample
from roughcut.style_guide import load_style_guide
from roughcut.training.labels import right_answer
from roughcut.video import Video


@dataclass(frozen=True)
class FinishedVideo:
    video: Video
    index: ChunkIndex
    final: FinalCut


def write_dataset(videos: Iterable[Video], path: Path) -> tuple[dict[str, int], list[str]]:
    """Returns the number of examples by video, and a line for each video that cannot be used."""
    finished, problems = finished_videos(videos)
    counts = {}
    partial = path.with_name(f"{path.name}.{os.getpid()}.partial")
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        with partial.open("w", encoding="utf-8") as file:
            for name, edit in finished.items():
                try:
                    examples = make_examples(edit)
                except RoughcutError as error:
                    problems.append(f"{name}: {error}")
                    continue
                counts[name] = len(examples)
                file.writelines(example.model_dump_json() + "\n" for example in examples)
        if not counts:
            raise nothing_finished(problems)
        os.replace(partial, path)
    finally:
        partial.unlink(missing_ok=True)
    return counts, problems


def finished_videos(videos: Iterable[Video]) -> tuple[dict[str, FinishedVideo], list[str]]:
    """Every finished edit once, and why others are left out. Footage in two videos would be trained on and tested with."""
    finished, problems, seen = {}, [], {}
    for video in videos:
        name = video.project.video_id
        if name in finished:
            problems.append(f"{name}: more than one settings file has this video_id, only the first one counts")
            continue
        try:
            index, final = _load_labels(video)
        except RoughcutError as error:
            problems.append(f"{name}: {error}")
            continue
        files = {(item.recording.file_size, item.recording.modified_ns) for item in index.recordings}
        copies = {seen[file] for file in files if file in seen}
        if copies:
            problems.append(f"{name}: has the same recordings as {', '.join(sorted(copies))}, so it is left out")
            continue
        seen |= dict.fromkeys(files, name)
        finished[name] = FinishedVideo(video, index, final)
    return finished, problems


def nothing_finished(problems: list[str]) -> TrainingError:
    return TrainingError("no video has a finished edit yet that can be used, run the diff command after an edit\n  " + "\n  ".join(problems))


def make_examples(finished: FinishedVideo) -> list[TrainingExample]:
    video, index, final = finished.video, finished.index, finished.final
    draft = video.draft(index)
    guide = load_style_guide(video.config.workspace_dir)
    library = fitting_sounds(video.sound_library("sfx").sounds)
    profile = video.workspace / "finished_profile.json"
    # The style this edit really has. When planning, the aim for the next video takes its place.
    style = VideoProfile.load(profile).metrics if profile.exists() else None
    shared = {
        "video_id": index.video_id, "recorded_ns": recorded_ns(index), "style_guide_version": guide.version if guide else None,
        "system": instructions(guide.text if guide else None, library),
    }
    return [
        TrainingExample(**shared, chapter=part.chapter, question=part.question, answer=right_answer(part, draft, final, library).model_dump_json())
        for part in video_parts(index, draft, video.footage(index), style)
    ]


def _load_labels(video: Video) -> tuple[ChunkIndex, FinalCut]:
    path = video.workspace / "final_cut.json"
    if not path.exists():
        raise TrainingError("has no finished edit yet")
    index, final = video.load_index(), FinalCut.load(path)
    if final.recordings != [item.recording for item in index.recordings]:
        raise TrainingError("its finished edit was read with other recordings, run the diff command again")
    return index, final


def recorded_ns(index: ChunkIndex) -> int:
    return max(item.recording.modified_ns or 0 for item in index.recordings)
