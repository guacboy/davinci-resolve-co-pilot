"""Build the chunk index of a video from its recordings."""

import tempfile
from pathlib import Path

import numpy as np

from roughcut.config import DeadAir
from roughcut.errors import PlanError
from roughcut.ingest.loudness import find_events, find_silences, measure_levels
from roughcut.ingest.scenes import find_scene_changes
from roughcut.ingest.segments import make_segments
from roughcut.ingest.transcribe import Transcriber
from roughcut.intervals import Interval, subtract
from roughcut.media.audio import decode_tracks
from roughcut.schemas.chunk_index import RecordingIndex, Transcript, Word
from roughcut.schemas.recording import Recording

SHORTEST_WORD_SECONDS = 0.2  # Whisper gives some words no length at all


def index_recording(recording: Recording, settings: DeadAir, transcriber: Transcriber, workspace: Path) -> RecordingIndex:
    workspace.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=workspace) as folder:
        mic, game = decode_tracks(recording, Path(folder))
    mic_levels = measure_levels(mic, recording.duration)
    game_events = find_events(measure_levels(game, recording.duration), settings.game_event_db)
    quiet = find_silences(mic_levels, settings.mic_silence_db)
    words = _cached_words(recording, mic, quiet, transcriber, Transcript.path(workspace, recording))
    return RecordingIndex(
        recording=recording,
        mic_silences=_without_speech(quiet, words, settings.min_silence_seconds),
        voice_peaks=find_events(mic_levels, settings.game_event_db, settings.mic_silence_db),
        game_events=game_events,
        segments=make_segments(words, recording.id),
        scene_changes=find_scene_changes(recording),
    )


def _without_speech(quiet: list[Interval], words: list[Word], min_seconds: float) -> list[Interval]:
    """A word that is quieter than the threshold still counts as speech."""
    silences = subtract(quiet, [_word_range(word) for word in words])
    return [(start, end) for start, end in silences if end - start >= min_seconds]


def _word_range(word: Word) -> Interval:
    middle, half = (word.start + word.end) / 2, SHORTEST_WORD_SECONDS / 2
    return min(word.start, middle - half), max(word.end, middle + half)


def _cached_words(
    recording: Recording, mic: np.ndarray, quiet: list[Interval], transcriber: Transcriber, path: Path,
) -> list[Word]:
    """Speech recognition is the slow step, so its result is reused until the file or the model changes."""
    current = {
        "file_size": recording.file_size, "modified_ns": recording.modified_ns,
        "model": transcriber.model_name, "language": transcriber.language,
    }
    if path.exists():
        try:
            cached = Transcript.load(path)
        except PlanError:
            cached = None  # damaged or from an older version
        if cached and cached.model_dump(include=set(current)) == current:
            return cached.words
    transcript = Transcript(**current, words=transcriber.words(mic, quiet))
    transcript.save(path)
    return transcript.words
