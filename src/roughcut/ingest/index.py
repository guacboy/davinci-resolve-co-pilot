"""Build the chunk index of a video from its recordings."""

import tempfile
from bisect import bisect_left, bisect_right
from collections.abc import Callable
from pathlib import Path

import numpy as np

from roughcut.config import DeadAir
from roughcut.errors import PlanError
from roughcut.ingest.levels import save_levels
from roughcut.ingest.loudness import WINDOW_SECONDS, find_events, find_silences, measure_levels
from roughcut.ingest.scenes import find_scene_changes
from roughcut.ingest.segments import make_segments
from roughcut.ingest.transcribe import Transcriber
from roughcut.intervals import Interval, subtract
from roughcut.media.audio import decode_tracks
from roughcut.schemas.chunk_index import RecordingIndex, Transcript, Word
from roughcut.schemas.recording import Recording

SHORTEST_WORD_SECONDS = 0.2  # Whisper gives some words no length at all
PAUSE_IN_WORD_SECONDS = 0.3  # shorter quiet moments in the middle of a word belong to it
QUIETER_IN_WORD_DB = 18.0  # below mic_silence_db. Softly spoken parts of a word are louder than this
SHORTEST_SOUND_SECONDS = 0.05  # with less sound than this, a word is too quiet to say where it is
BREATH_DB = 8.0  # below mic_silence_db. Breaths and noise next to a word are quieter than this
LONGEST_SOFT_SECONDS = 0.1  # of such quiet sound at each end of a word, enough for a soft consonant
LONGEST_MISSED_SECONDS = 0.5  # of sound next to a word that speech recognition left out of it


def index_recording(recording: Recording, settings: DeadAir, transcriber: Transcriber, workspace: Path) -> RecordingIndex:
    workspace.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(dir=workspace) as folder:
        mic, game = decode_tracks(recording, Path(folder))
    mic_levels = measure_levels(mic, recording.duration)
    save_levels(mic_levels, recording, workspace)
    game_events = find_events(measure_levels(game, recording.duration), settings.game_event_db)
    quiet = find_silences(mic_levels, settings.mic_silence_db)
    stamp = recording.file_size, recording.modified_ns
    path = Transcript.path(workspace, recording)
    recognized = cached_words(stamp, lambda: transcriber.words(mic, quiet), transcriber, path)
    words = _without_pauses(recognized, find_silences(mic_levels, settings.mic_silence_db - QUIETER_IN_WORD_DB))
    very_quiet = find_silences(mic_levels, settings.mic_silence_db - BREATH_DB)
    words = _without_breaths(words, very_quiet, quiet)
    words = _with_missed_sound(words, quiet, mic_levels)
    transcript = Transcript.load(path)
    if transcript.best_words != words:  # the later steps read the word times from this file
        transcript.model_copy(update={"exact_words": words}).save(path)
    return RecordingIndex(
        recording=recording,
        mic_silences=_without_speech(quiet, words, settings.min_silence_seconds),
        voice_peaks=find_events(mic_levels, settings.game_event_db, settings.mic_silence_db),
        game_events=game_events,
        segments=make_segments(words, recording.id),
        scene_changes=find_scene_changes(recording),
    )


def _without_pauses(words: list[Word], quiet: list[Interval]) -> list[Word]:
    """Shorten words to where they can be heard, because Whisper starts many too early and stretches some over a pause.

    A word that is quiet as a whole stays as it is.
    """
    ends = [end for _, end in quiet]
    exact = []
    for word in words:
        pauses = []
        for start, end in quiet[bisect_right(ends, word.start):]:
            if start >= word.end:
                break
            pauses.append((max(start, word.start), min(end, word.end)))
        pauses = [
            (start, end) for start, end in pauses
            if start == word.start or end == word.end or _lasts(start, end, PAUSE_IN_WORD_SECONDS)
        ]
        heard = subtract([(word.start, word.end)], pauses) if pauses else []
        start, end = max(heard, key=lambda part: part[1] - part[0], default=(0.0, 0.0))
        is_clear = _lasts(start, end, SHORTEST_SOUND_SECONDS)
        exact.append(word.model_copy(update={"start": round(start, 3), "end": round(end, 3)}) if is_clear else word)
    return exact


def _without_breaths(words: list[Word], very_quiet: list[Interval], quiet: list[Interval]) -> list[Word]:
    """Shorten the quiet sound before and after a word. A word that is quiet as a whole stays as it is."""
    ends, quiet_ends = [end for _, end in very_quiet], [end for _, end in quiet]
    short = []
    for word in words:
        start, end = word.start, word.end
        around = bisect_left(quiet_ends, word.end)
        if around < len(quiet) and quiet[around][0] <= word.start:
            short.append(word)
            continue
        for left, right in very_quiet[bisect_right(ends, word.start):]:
            if left >= word.end:
                break
            if left <= word.start:
                start = max(start, right - LONGEST_SOFT_SECONDS)
            if right >= word.end:
                end = min(end, left + LONGEST_SOFT_SECONDS)
        is_heard = _lasts(start, end, SHORTEST_SOUND_SECONDS) and start < word.end and end > word.start
        short.append(word.model_copy(update={"start": round(start, 3), "end": round(end, 3)}) if is_heard else word)
    return short


def _with_missed_sound(words: list[Word], quiet: list[Interval], levels: np.ndarray) -> list[Word]:
    """Lengthen words over the sound that touches them, because Whisper starts some too late and ends some too early.

    Sound between two words without a pause is divided where it is quietest.
    """
    order = sorted(range(len(words)), key=lambda number: words[number].start)
    starts, ends = [word.start for word in words], [word.end for word in words]
    quiet_ends = [end for _, end in quiet]
    last, before = None, 0.0  # the word that ends last so far, and its end
    for number in [*order, None]:
        after = len(levels) * WINDOW_SECONDS if number is None else words[number].start
        if after > before:
            first = bisect_right(quiet_ends, before)
            pauses = [pause for pause in quiet[first:bisect_right(quiet_ends, after) + 1] if pause[0] < after]
            if pauses:
                sound_end, sound_start = max(pauses[0][0], before), min(pauses[-1][1], after)
            elif last is None or number is None:  # no other word shares this sound
                sound_end, sound_start = after, before
            else:
                sound_end = sound_start = _quietest(levels, before, after)
            if last is not None:
                ends[last] = round(min(sound_end, before + LONGEST_MISSED_SECONDS), 3)
            if number is not None:
                starts[number] = round(max(sound_start, after - LONGEST_MISSED_SECONDS), 3)
        if number is not None and (last is None or words[number].end >= before):
            last, before = number, words[number].end
    return [word.model_copy(update={"start": start, "end": end}) for word, start, end in zip(words, starts, ends)]


def _quietest(levels: np.ndarray, start: float, end: float) -> float:
    first = round(start / WINDOW_SECONDS)
    part = levels[first:round(end / WINDOW_SECONDS)]
    return min(max((first + int(part.argmin()) + 0.5) * WINDOW_SECONDS, start), end) if len(part) else start


def _without_speech(quiet: list[Interval], words: list[Word], min_seconds: float) -> list[Interval]:
    """A word that is quieter than the threshold still counts as speech."""
    silences = subtract(quiet, [_word_range(word) for word in words])
    return [(start, end) for start, end in silences if _lasts(start, end, min_seconds)]


def _lasts(start: float, end: float, seconds: float) -> bool:
    return round(end - start, 6) >= seconds  # rounding hides float noise, which depends on the position


def _word_range(word: Word) -> Interval:
    middle, half = (word.start + word.end) / 2, SHORTEST_WORD_SECONDS / 2
    return min(word.start, middle - half), max(word.end, middle + half)


def cached_words(stamp: tuple[int, int], listen: Callable[[], list[Word]], transcriber: Transcriber, path: Path) -> list[Word]:
    """Speech recognition is the slow step, so its result is reused until the file (size and time) or the model changes."""
    current = {
        "file_size": stamp[0], "modified_ns": stamp[1],
        "model": transcriber.model_name, "language": transcriber.language,
    }
    if path.exists():
        try:
            cached = Transcript.load(path)
        except PlanError:
            cached = None  # damaged or from an older version
        if cached and cached.model_dump(include=set(current)) == current:
            return cached.words
    transcript = Transcript(**current, words=listen())
    transcript.save(path)
    return transcript.words
