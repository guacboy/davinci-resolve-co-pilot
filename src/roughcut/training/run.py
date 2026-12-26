"""Train the local planner on the finished edits, and convert the result for llama-server."""

import subprocess
import sys
from collections.abc import Iterable
from datetime import datetime
from pathlib import Path

from roughcut.config import Trainer
from roughcut.errors import TrainingError
from roughcut.schemas.training import TrainedVideos, TrainingExample
from roughcut.training import qlora
from roughcut.training.dataset import write_dataset
from roughcut.training.split import TRAINED_VIDEOS, held_out
from roughcut.training.tracking import log, tracked
from roughcut.video import Video


def train_planner(settings: Trainer, videos: Iterable[Video], folder: Path) -> tuple[Path, list[str]]:
    """Returns the adapter for config.yaml, and what was left out."""
    if not (settings.model / "config.json").is_file():
        raise TrainingError(f"trainer.model has no config.json: {settings.model}")
    if not settings.converter.is_file():
        raise TrainingError(f"trainer.converter does not exist: {settings.converter}")
    problems = write_dataset(videos, folder / "dataset.jsonl")[1]
    lessons, unseen = _split(folder / "dataset.jsonl")
    name = f"{settings.model.name} {datetime.now():%Y-%m-%d %H-%M-%S}"
    result = folder / "runs" / name
    adapter = folder / "adapters" / f"{name}.gguf"
    guides = sorted({example.style_guide_version or "none" for example in lessons})
    learned = sorted({example.video_id for example in lessons})
    parameters = qlora.SETTINGS | {
        "base_model": settings.model.name, "examples": len(lessons), "held_out_examples": len(unseen), "style_guide_version": ", ".join(guides),
        "videos": len(learned), "held_out_videos": len({example.video_id for example in unseen}),
    }
    print(f"training on {len(lessons)} examples from {parameters['videos']} videos, {parameters['held_out_videos']} held out", flush=True)
    with tracked(folder, "training", name, parameters):
        problems += qlora.train(lessons, unseen, settings.model, result, log)
        TrainedVideos(videos=learned).save(result / TRAINED_VIDEOS)
        _convert(settings, result, adapter)
    return adapter, problems


def _split(path: Path) -> tuple[list[TrainingExample], list[TrainingExample]]:
    with path.open(encoding="utf-8") as file:
        examples = [TrainingExample.model_validate_json(line) for line in file]
    newest = held_out({example.video_id: example.recorded_ns for example in examples})
    lessons = [example for example in examples if example.video_id not in newest]
    if not lessons:
        raise TrainingError("training needs at least two finished videos, because the newest one is held out to test the result")
    return lessons, [example for example in examples if example.video_id in newest]


def _convert(settings: Trainer, trained: Path, adapter: Path) -> None:
    adapter.parent.mkdir(parents=True, exist_ok=True)
    partial = adapter.with_suffix(".partial")
    command = [
        sys.executable, str(settings.converter), str(trained), "--base", str(settings.model), "--outfile", str(partial), "--outtype", "f16",
    ]
    result = subprocess.run(command, capture_output=True, encoding="utf-8", errors="replace")
    if result.returncode or not partial.is_file():
        partial.unlink(missing_ok=True)
        last = "\n  ".join(result.stderr.strip().splitlines()[-3:])
        raise TrainingError(f"the trained model is saved in {trained}, but it could not be converted:\n  {last}")
    partial.replace(adapter)
